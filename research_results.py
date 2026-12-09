"""Read-only research results and Excel export, one row per eligible eye."""

import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from starlette.exceptions import HTTPException
from starlette.responses import Response


HISTORICAL_ANNOTATOR = "历史未署名"
STATUSES = {"new": "未标注", "draft": "标注中", "done": "已标注"}
CHOICES = {"normal", "positive", "negative", "other", "disease_only", "unanswered", "excluded"}
INVALID_XML_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
MODALITIES = {"CFP": "彩照（CFP）", "SLO": "SLO", "OCT": "独立 OCT", "OCTA": "OCTA 结构 B 扫描"}
COLUMNS = {
    "number": "任务序号", "patient_id": "本批患者编号", "disease": "目标疾病", "eye": "眼别",
    "conclusion": "医生结论", "status": "任务审核状态", "participation": "审核参与情况",
    "top_source": "上排默认影像来源", "bottom_source": "下排默认影像来源",
    "top_path": "上排默认影像路径", "bottom_path": "下排默认影像路径",
    "top_date": "上排默认拍摄日期", "bottom_date": "下排默认拍摄日期",
    "bottom_frame": "下排默认原始帧号", "task_id": "任务标识",
    "disease_tag_1": "病种标签1", "disease_tag_2": "病种标签2", "disease_tag_3": "病种标签3",
    "annotator": "标注者",
}


def default_sources(eye, slots):
    result = {}
    for name in ("top", "bottom"):
        image = eye[name]["candidates"][slots[name]["default_index"]]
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
            conclusion = {"normal": "未见异常", "positive": disease + "阳性", "negative": disease + "阴性",
                          "other": "其他", "disease_only": "仅填写病种"}.get(choice, "")
            archived_other = answer.get("legacy_other", {})
            display_tags = display_disease_tags(state.disease_vocabulary, tags)
            rows.append({
                "annotator": annotator, "task_id": task["id"], "number": task["number"], "patient_id": task["patient_id"],
                "disease": disease, "eye": eye, **reference, "conclusion": conclusion,
                "other_note": answer.get("note", "") if choice == "other" else archived_other.get("note", ""),
                **{f"disease_tag_{i}": value for i, value in enumerate(display_tags, start=1)},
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


def export_results(request):
    result = filtered_results(request)
    expected = request.query_params.get("snapshot")
    if expected is not None and result["snapshot"] != expected:
        raise HTTPException(409, "筛选结果已更新，请刷新研究结果后重新导出")
    rows = result["rows"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "逐眼审核结果"
    sheet.append(list(COLUMNS.values()))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row_no, row in enumerate(rows, start=2):
        for col_no, key in enumerate(COLUMNS, start=1):
            value = row[key]
            cell = sheet.cell(row_no, col_no)
            if isinstance(value, str):
                # Excel limits cell text to 32,767 characters. Never truncate a review.
                if len(value) > 32767:
                    raise HTTPException(422, f"{row['patient_id']} {row['eye']} 的{COLUMNS[key]}超出 Excel 单元格长度")
                if INVALID_XML_TEXT.search(value):
                    raise HTTPException(422, f"{row['patient_id']} {row['eye']} 的{COLUMNS[key]}含 Excel 不支持的字符")
                cell.value = value
                cell.data_type = "s"  # Including strings beginning with '='.
            else:
                cell.value = value
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for i, (key, name) in enumerate(COLUMNS.items(), start=1):
        width = max(14, len(name) * 2 + 2)
        if key.endswith("_path"):
            width = 54
        elif key == "task_id":
            width = 30
        sheet.column_dimensions[get_column_letter(i)].width = width
    data = io.BytesIO()
    workbook.save(data)
    return Response(data.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="eye-reviews.xlsx"', "Cache-Control": "no-store"})
