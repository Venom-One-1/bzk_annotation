"""Read-only research results and Excel export, one row per eligible eye."""

import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from starlette.exceptions import HTTPException
from starlette.responses import Response


HISTORICAL_ANNOTATOR = "历史未署名"
STATUSES = {"new": "未标注", "draft": "标注中", "done": "已标注"}
CHOICES = {"indeterminate", "normal", "positive", "negative", "other", "disease_only", "unanswered", "excluded"}
INVALID_XML_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
MODALITIES = {"CFP": "彩照（CFP）", "SLO": "SLO", "OCT": "独立 OCT", "OCTA": "OCTA 结构 B 扫描"}
COLUMNS = {
    "number": "任务序号", "patient_id": "本批患者编号", "disease": "目标疾病", "eye": "眼别",
    "conclusion": "医生结论", "status": "任务审核状态", "participation": "审核参与情况",
    "top_source": "上排默认影像来源", "bottom_source": "下排默认影像来源",
    "top_quality": "上排默认图质量", "bottom_quality": "下排默认图质量",
    "top_all_quality": "彩照 / SLO 各图质量", "bottom_all_quality": "独立 OCT 各图质量",
    "top_path": "上排默认影像路径", "bottom_path": "下排默认影像路径",
    "top_date": "上排默认拍摄日期", "bottom_date": "下排默认拍摄日期",
    "bottom_frame": "下排默认原始帧号", "task_id": "任务标识",
    "extra_diseases": "额外病种标签", "annotator": "标注者",
    "final_group": "最终组别", "final_patient_id": "最终患者编号",
}
IMAGE_COLUMNS = {
    "annotator": "标注者", "number": "任务序号", "task_id": "任务标识", "patient_id": "本批患者编号",
    "eye": "眼别", "modality": "模态", "ordinal": "候选序号", "is_default": "是否默认",
    "path": "影像路径", "frame": "原始帧号", "quality": "图像质量",
    "final_group": "最终组别", "final_patient_id": "最终患者编号",
}


def displayed_candidate_indices(name, slot):
    if name == "top":
        return range(len(slot["candidates"]))
    return [i for i, candidate in enumerate(slot["candidates"]) if candidate["modality"] == "OCT"]


def default_sources(eye, slots):
    result = {"images": []}
    for name in ("top", "bottom"):
        slot = slots[name]
        default = slot["default_index"]
        candidates = eye[name]["candidates"]
        indices = displayed_candidate_indices(name, slot)
        for number, i in enumerate(indices, start=1):
            item = candidates[i]
            result["images"].append({
                "position": name, "default": i == default, "ordinal": f"{number}/{len(indices)}",
                "original_url": slot["candidates"][i]["original_url"],
                "modality": MODALITIES[item["modality"]], "path": item["path"], "frame": item.get("frame_index"),
            })
        image = candidates[default]
        result[f"{name}_source"] = MODALITIES[image["modality"]]
        result[f"{name}_path"] = image["path"]
        result[f"{name}_date"] = image["capture_date"] or ""
        if name == "bottom":
            result["bottom_frame"] = image["frame_index"]
    return result


def has_disease_name(answer):
    return any(re.search(r"[^\s\ufeff]", tag) for tag in answer.get("disease_tags", ()))


def is_no_abnormality(tag):
    # Older clients stored the vocabulary key or the doctor's literal text.
    return re.sub(r"[\s_\ufeff]+", " ", tag.casefold()).strip() in {"no abnormality", "未见异常"}


def has_only_normal_tags(answer):
    tags = [tag for tag in answer["disease_tags"] if re.search(r"[^\s\ufeff]", tag)]
    return answer["choice"] is None and bool(tags) and all(is_no_abnormality(tag) for tag in tags)


def scoped_review(task, stored_status, stored_answers):
    """Project stored answers and progress onto the eyes that are still eligible."""
    answers = {
        eye: {"choice": None, "note": "", "doctor_note": "", "selected_labels": [],
              "disease_tags": ["", "", ""], **stored_answers.get(eye, {})}
        for eye in task["eyes"]
    }
    for answer in answers.values():
        if not answer.get("unresolved_normal_tag") and has_only_normal_tags(answer):
            # A solitary older finding has the same meaning as the explicit button.
            # Keep mixed findings intact for the doctor to resolve.
            answer.update(choice="normal", disease_tags=["", "", ""])
    if stored_answers.keys() - answers.keys() and not any(
        a["choice"] or has_disease_name(a) or a["note"].strip() or a["doctor_note"].strip() or a["selected_labels"]
        or any(a.get("image_quality", {}).values())
        for a in answers.values()
    ):
        return "new", answers
    return stored_status, answers


def read_scoped_reviews(db, catalog, annotator):
    rows = db.execute("SELECT task_id, status, answers FROM reviews WHERE annotator = ?", (annotator,))
    return {task_id: scoped_review(catalog[task_id], status, json.loads(answers))
            for task_id, status, answers in rows if task_id in catalog}


def display_disease_tags(vocabulary, tags):
    names = []
    for tag in tags:
        if tag in vocabulary:
            names.append(vocabulary[tag]["full_name"])
        else:
            names.append("No Abnormality" if tag == "no_abnormality" else tag)
    return names


def image_quality_results(reference, quality):
    result = {**reference, "images": []}
    ratings = {"top": [], "bottom": []}
    for image in reference["images"]:
        marked = quality.get(image["original_url"])
        rating = {None: "未记录", True: "差", False: "过关"}[marked]
        slot = image["position"]
        ratings[slot].append(f"{image['ordinal']} {rating}")
        result["images"].append({
            "modality": image["modality"], "path": image["path"], "frame": image["frame"],
            "ordinal": image["ordinal"], "is_default": "是" if image["default"] else "否", "quality": rating,
        })
        if image["default"]:
            result[slot + "_quality"] = rating
    for slot, labels in ratings.items():
        result[slot + "_all_quality"] = "，".join(labels)
    return result


def filtered_results(request):
    query = request.query_params
    disease_filter = query.get("disease", "")
    status_filter = query.get("status", "")
    choice_filter = query.get("choice", "")
    if status_filter and status_filter not in STATUSES:
        raise HTTPException(422, "未知的任务审核状态")
    if choice_filter and choice_filter not in CHOICES:
        raise HTTPException(422, "未知的逐眼结论")

    state = request.app.state
    annotator = request.scope["annotator"]
    # One SELECT gives all task statuses and answers from the same SQLite snapshot.
    uri = state.db_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        reviews = read_scoped_reviews(db, state.catalog, annotator)
    diseases = sorted({task["disease"] for task in state.catalog.values()})
    rows = []
    for task in state.catalog.values():
        disease = task["disease"]
        status, answers = reviews.get(task["id"], ("new", {}))
        if (disease_filter and disease != disease_filter) or (status_filter and status != status_filter):
            continue
        for eye, reference in task["research_eyes"].items():
            answer = answers.get(eye, {})
            tags = answer.get("disease_tags", ["", "", ""])
            choice = answer.get("choice")
            if not choice:
                choice = "disease_only" if has_disease_name(answer) else "unanswered"
            if choice_filter and choice_filter != choice:
                continue
            conclusion = {"indeterminate": "无法判断", "normal": "未见异常", "positive": disease + "阳性", "negative": disease + "阴性",
                          "other": "其他", "disease_only": "仅填写病种"}.get(choice, "")
            archived_other = answer.get("legacy_other", {})
            display_tags = display_disease_tags(state.disease_vocabulary, [tag for tag in tags if tag.strip()])
            rows.append({
                "annotator": annotator, "task_id": task["id"], "number": task["number"], "patient_id": task["patient_id"],
                "final_group": task["final_group"], "final_patient_id": task["final_patient_id"],
                "disease": disease, "eye": eye, "conclusion": conclusion,
                **image_quality_results(reference, answer.get("image_quality", {})),
                "other_note": answer.get("note", "") if choice == "other" else archived_other.get("note", ""),
                "disease_tags": display_tags,
                "doctor_note": answer.get("doctor_note", ""), "status": STATUSES[status],
                "participation": "参与审核",
            })
    serialized = json.dumps([annotator, rows], sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    snapshot = hashlib.sha256(serialized.encode("ascii")).hexdigest()
    return {"rows": rows, "diseases": diseases, "snapshot": snapshot}


def research_results(request):
    # JSON escaping can represent legacy text even when Excel cannot encode it.
    payload = json.dumps(filtered_results(request), ensure_ascii=True, separators=(",", ":"))
    return Response(payload, media_type="application/json", headers={"Cache-Control": "no-store"})


def write_sheet(sheet, columns, rows):
    sheet.append(list(columns.values()))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row_no, row in enumerate(rows, start=2):
        for col_no, key in enumerate(columns, start=1):
            value = row[key]
            cell = sheet.cell(row_no, col_no)
            if isinstance(value, str):
                # Excel limits cell text to 32,767 characters. Never truncate a review.
                if len(value) > 32767:
                    raise HTTPException(422, f"{row['patient_id']} {row['eye']} 的{columns[key]}超出 Excel 单元格长度")
                if INVALID_XML_TEXT.search(value):
                    raise HTTPException(422, f"{row['patient_id']} {row['eye']} 的{columns[key]}含 Excel 不支持的字符")
                cell.value = value
                cell.data_type = "s"  # Including strings beginning with '='.
                if key.endswith("_all_quality"):
                    cell.alignment = Alignment(wrap_text=True)
            else:
                cell.value = value
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for i, (key, name) in enumerate(columns.items(), start=1):
        width = max(14, len(name) * 2 + 2)
        if key.endswith("_path") or key in ("path", "extra_diseases"):
            width = 54
        elif key in ("task_id", "patient_id") or key.endswith("_all_quality"):
            width = 30
        sheet.column_dimensions[get_column_letter(i)].width = width


def task_list_fields(catalog):
    """Match the sidebar's numbering and disease labels before applying any export filters."""
    patients = {key: task["patient_id"].rsplit("/", 1)[-1] for key, task in catalog.items()}
    diseases = {}
    for key, task in catalog.items():
        diseases.setdefault(patients[key], set()).add(task["disease"])

    def order(key):
        parts = re.split(r"([0-9]+)", patients[key])
        return [int(part) if part.isdecimal() else part for part in parts], catalog[key]["number"]

    fields = {}
    for number, key in enumerate(sorted(catalog, key=order), 1):
        patient = patients[key]
        if len(diseases[patient]) > 1:
            patient += " · " + catalog[key]["disease"]
        fields[key] = {"number": number, "patient_id": patient}
    return fields


def export_results(request):
    result = filtered_results(request)
    expected = request.query_params.get("snapshot")
    if expected is not None and result["snapshot"] != expected:
        raise HTTPException(409, "筛选结果已更新，请刷新研究结果后重新导出")
    fields = task_list_fields(request.app.state.catalog)
    rows = [{**row, **fields[row["task_id"]]} for row in result["rows"]]
    rows.sort(key=lambda row: row["number"])
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "逐眼审核结果"
    write_sheet(sheet, COLUMNS, ({**row, "extra_diseases": ",".join(row["disease_tags"])} for row in rows))
    image_rows = ({**row, **image} for row in rows for image in row["images"])
    write_sheet(workbook.create_sheet("图像质量明细"), IMAGE_COLUMNS, image_rows)
    data = io.BytesIO()
    workbook.save(data)
    return Response(data.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="eye-reviews.xlsx"', "Cache-Control": "no-store"})
