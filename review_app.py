"""Serve the batch manifests, retinal images and local physician reviews."""

import csv
import hashlib
import io
from html import escape
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from functools import lru_cache, partial
from pathlib import Path

from PIL import Image
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from annotator_access import IMAGE_COOKIE, AnnotatorAccess, signing_key
from patient_catalog import merge_catalog
from review_answers import (
    eye_complete, has_edits, has_only_normal_tags, is_no_abnormality, iter_scoped_reviews, scoped_review,
    stored_review, targets,
)
from research_results import (
    HISTORICAL_ANNOTATOR, default_sources, display_disease_tags, displayed_candidate_indices, export_results,
    research_results,
)


PROJECT = Path(__file__).resolve().parent
EYES = ("OD", "OS")
SLOT_MODALITIES = {"top": ("CFP", "SLO"), "bottom": ("OCT", "OCTA")}
NOTE_SEPARATORS = r"[，,；;、]"
# Keep the original storage keys for diseases renamed in the English vocabulary.
LEGACY_DISEASE_KEYS = {
    "diabetic retinopathy stable after laser": "dr_stable_after_laser",
    "diabetic retinopathy unstable after laser": "dr_unstable_after_laser",
    "other macular abnormality": "other_macula_abnormality",
    "silicone oil filled eyes": "silicone_filled_eyes",
    "tigroid fundus": "tigroid",
}


def reference_note(note):
    if "激光术后" not in note:
        return note
    # Keep punctuation within the remaining text, e.g. “PM?”.
    note = re.sub(r"激光术后\s*" + NOTE_SEPARATORS + r"\s*", "", note)
    return re.sub(r"\s*" + NOTE_SEPARATORS + r"?\s*激光术后", "", note).strip()


def display_disease(batch, text):
    if batch == "BZK260824":
        return re.sub(r"(?<![A-Za-z0-9_-])CNV(?![A-Za-z0-9_-])", "PM-CNV", text)
    return text


def valid_label_list(labels):
    return (isinstance(labels, list)
            and all(isinstance(label, str) and label.strip() for label in labels)
            and len(set(labels)) == len(labels))


def read_disease_vocabulary(path):
    vocabulary = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source)
        if next(reader, None) != ["英文简称", "英文全称"]:
            raise ValueError("病种词表需包含英文简称、英文全称两列")
        for row in reader:
            if len(row) != 2 or not all(field.strip() for field in row):
                raise ValueError(f"病种词表第 {reader.line_num} 行缺少简称或全称")
            abbreviation, full_name = (field.strip() for field in row)
            normalized_name = full_name.casefold()
            key = LEGACY_DISEASE_KEYS.get(normalized_name, normalized_name.replace(" ", "_"))
            if key in vocabulary:
                raise ValueError(f"病种词表第 {reader.line_num} 行的病种键重复")
            label = full_name if abbreviation.casefold() == normalized_name else f"{abbreviation}（{full_name}）"
            vocabulary[key] = {"key": key, "abbreviation": abbreviation, "full_name": full_name, "label": label}
    if not vocabulary:
        raise ValueError("病种词表为空")
    return vocabulary


def read_catalog(directory):
    if (directory / "roster.json").is_file():
        return read_complete_catalog(directory)
    manifest = json.loads((directory / "tasks.json").read_bytes())
    image_bytes = (directory / "eye_images.json").read_bytes()
    if hashlib.sha256(image_bytes).hexdigest() != manifest["image_manifest_sha256"]:
        raise ValueError("任务清单与影像清单的 SHA-256 不匹配")
    images = json.loads(image_bytes)
    if (manifest["schema_version"], images["schema_version"]) != (1, 1) or images["batch"] != manifest["batch"]:
        raise ValueError("清单版本或批次不匹配")
    root = Path(images["image_root"]).resolve(strict=True)
    rows = {}
    for row in images["eyes"]:
        key = row["task_id"], row["eye"]
        if row["eye"] not in EYES or key in rows:
            raise ValueError(f"逐眼影像清单眼别或关联键无效 {key}")
        rows[key] = row

    catalog, excluded_tasks, files = {}, {}, {}
    for number, task in enumerate(manifest["tasks"], start=1):
        task_id, patient = task["task_id"], task["patient_id"]
        if task_id in catalog or task_id in excluded_tasks or set(task["eyes"]) != set(EYES):
            raise ValueError(f"任务重复或来源眼记录不全 {task_id}")
        eyes = {}
        research_eyes = {}
        for eye in EYES:
            reference = task["eyes"][eye]
            row = rows.pop((task_id, eye), None)
            if row is None or row["patient_id"] != patient or reference["visible"] != row["visible"]:
                raise ValueError(f"任务与影像眼记录不一致 {task_id} {eye}")
            if reference["merged_metadata"]["eye"] != eye:
                raise ValueError(f"来源眼与参考信息眼别不一致 {task_id} {eye}")
            slots = {
                name: prepare_slot(row, name, root, files)
                for name in SLOT_MODALITIES
            }
            recommended = reference.get("recommended_labels", [])
            if row["visible"] and not valid_label_list(recommended):
                raise ValueError(f"逐眼推荐标签无效 {task_id} {eye}")
            # Scope follows the acquisition modality, including non-default candidates.
            bottom = slots["bottom"]
            oct_index = next((i for i, candidate in enumerate(bottom["candidates"])
                              if candidate["modality"] == "OCT"), None)
            if not slots["top"]["candidates"] or oct_index is None:
                continue
            if bottom["candidates"][bottom["default_index"]]["modality"] != "OCT":
                bottom["default_index"] = oct_index
            label = display_disease(manifest["batch"], reference["qijie_label"])
            research_eyes[eye] = {"label": label, **default_sources(row, slots)}
            eyes[eye] = {
                "recommended_labels": recommended,
                "label": label,
                "note": reference_note(reference["qijie_note"]),
                **slots,
            }
        if not eyes:
            excluded_tasks[task_id] = patient
            continue
        final_ids = {(ref["merged_metadata"]["dataset"], ref["merged_metadata"]["patient_id"])
                     for ref in task["eyes"].values()}
        if len(final_ids) != 1:
            raise ValueError(f"最终患者编号不一致 {task_id}")
        group, final_id = final_ids.pop()
        catalog[task_id] = {"final_group": group, "final_patient_id": final_id,
                            "id": task_id, "number": number, "patient_id": patient,
                            "disease": display_disease(manifest["batch"], task["target_disease"]),
                            "eyes": eyes, "research_eyes": research_eyes}
    if rows:
        raise ValueError("逐眼影像清单存在没有对应任务的眼记录")
    eligible_eyes = {(task["patient_id"], eye) for task in catalog.values() for eye in task["eyes"]}
    files = {key: record for key, record in files.items() if record[1][:2] in eligible_eyes}
    return catalog, files, excluded_tasks


def read_complete_catalog(directory):
    roster = json.loads((directory / "roster.json").read_bytes())
    root = Path(roster["image_root"]).resolve(strict=True)
    rows = {(r["group"], r["patient"], r["eye"]): r for r in roster["eyes"]}
    if len(rows) != len(roster["eyes"]) or any(group != "眼底组" or eye not in EYES for group, _, eye in rows):
        raise ValueError("完整范围名单存在重复或错误眼别")

    catalog, files, excluded = read_catalog(directory.parent / "BZK260824")
    exception = "BZK260824:patient_239:DR"
    if (catalog[exception]["final_group"], catalog[exception]["final_patient_id"], set(catalog[exception]["eyes"])) != (
        "青光眼组", "patient_154", set(EYES)
    ):
        raise ValueError("patient_239 与审阅通过的保留病例不符")
    covered = set()
    for task in catalog.values():
        for eye in task["eyes"]:
            identity = (task["final_group"], task["final_patient_id"], eye)
            if identity not in rows and task["id"] != exception:
                raise ValueError(f"旧任务超出审阅范围 {task['id']} {eye}")
            covered.add((*identity, task["disease"]))

    # Add separate tasks for uncovered eyes/targets so a finished review never
    # silently gains an unanswered eye or changes its original target disease.
    next_number = max(t["number"] for t in catalog.values()) + 1
    for identity in sorted(rows):
        row = rows[identity]
        group, patient, eye = identity
        missing = [label for label in row["labels"] if (*identity, label) not in covered]
        if not missing:
            continue
        patient_label = f"{group}/{patient}"
        image_row = {"patient_id": patient_label, "eye": eye, "visible": True, "source_aliases": row["source_aliases"]}
        slots = {}
        for name in SLOT_MODALITIES:
            if not row[name] or (name == "bottom" and any(c["modality"] != "OCT" for c in row[name])):
                raise ValueError(f"名单内缺少独立双模态影像 {identity}")
            image_row[name] = {"status": "available", "missing_reason": None, "default_index": 0, "candidates": row[name]}
            slots[name] = prepare_slot(image_row, name, root, files)
        reference = default_sources(image_row, slots)
        for label in missing:
            task_id = f"完整范围:{group}:{patient}:{label}"
            if task_id not in catalog:
                catalog[task_id] = {"id": task_id, "number": next_number, "patient_id": patient_label,
                                    "final_group": group, "final_patient_id": patient, "disease": label,
                                    "eyes": {}, "research_eyes": {}}
                next_number += 1
            task = catalog[task_id]
            task["eyes"][eye] = {"label": "", "note": "", "recommended_labels": [], **slots}
            task["research_eyes"][eye] = {"label": "", **reference}
    return merge_catalog(catalog, files, excluded, rows, root, prepare_slot)


def prepare_slot(row, name, root, files):
    slot = row[name]
    candidates = slot["candidates"]
    default = slot["default_index"]
    expected = "hidden" if not row["visible"] else "available" if candidates else "missing"
    if (slot["status"] != expected or bool(slot["missing_reason"]) != (expected == "missing")
            or (candidates and (type(default) is not int or not 0 <= default < len(candidates)))
            or (not candidates and default is not None) or (candidates and not row["visible"])):
        raise ValueError(f"无效的展示位 {row['patient_id']} {row['eye']} {name}")
    prepared = []
    for candidate in candidates:
        modality = candidate["modality"]
        rel = Path(candidate["path"])
        if "source_aliases" in row:
            valid_source = (len(rel.parts) >= 6 and rel.parts[1] in ("3_UseableData", "1_InitialCleanedData")
                            and [rel.parts[0], *rel.parts[2:4]] in row["source_aliases"] and rel.parts[4] == modality)
        else:
            valid_source = len(rel.parts) >= 4 and rel.parts[1:3] == (row["patient_id"], modality)
        if modality not in SLOT_MODALITIES[name] or rel.is_absolute() or ".." in rel.parts or not valid_source:
            raise ValueError(f"无效的影像来源 {rel}")
        other_eye = "左眼" if row["eye"] == "OD" else "右眼"
        path = (root / rel).resolve(strict=True)
        if other_eye in str(rel) or not path.is_relative_to(root) or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"源文件路径或眼别不匹配 {rel}")
        identity = row["patient_id"], row["eye"], modality
        image_id = hashlib.sha256(rel.as_posix().encode()).hexdigest()
        if image_id in files and files[image_id] != (path, identity):
            raise ValueError(f"同一张图指向多个患者、眼别或模态 {rel}")
        files[image_id] = path, identity
        original = f"/api/images/{image_id}"
        prepared.append({
            "url": original + "/preview" if name == "top" else original,
            "original_url": original, "modality": modality,
            "capture_date": candidate["capture_date"], "frame_index": candidate.get("frame_index"),
            "scan_type": candidate["scan_type"], "original_frame_count": candidate.get("original_frame_count"),
        })
    return {"missing": slot["missing_reason"], "default_index": default, "candidates": prepared}


def init_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        # Inspect and migrate under the same lock if multiple workers start at once.
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
        if "annotator" in columns:
            return
        if columns:
            db.execute("ALTER TABLE reviews RENAME TO reviews_before_annotators")
        db.execute("""CREATE TABLE reviews (
            annotator TEXT NOT NULL, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
            status TEXT NOT NULL, answers TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (annotator, task_id)
        )""")
        if columns:
            db.execute("""INSERT INTO reviews (annotator, task_id, revision, status, answers, updated_at)
                          SELECT ?, task_id, revision, status, answers, updated_at FROM reviews_before_annotators""",
                       (HISTORICAL_ANNOTATOR,))
            db.execute("DROP TABLE reviews_before_annotators")


def task_by_id(request):
    task_id = request.path_params["task_id"]
    task = request.app.state.catalog.get(task_id)
    if task is None:
        if task_id in request.app.state.excluded_tasks:
            raise HTTPException(410, "该病例已移出本批标注范围")
        raise HTTPException(404, "未找到任务")
    return task


def task_metadata(task):
    info = {k: task[k] for k in ("id", "number", "patient_id", "disease", "final_group", "final_patient_id")}
    info["diseases"] = targets(task)
    if "sources" in task:
        info["source_task_ids"] = [s["id"] for s in task["sources"]]
        info["source_patient_ids"] = [s["patient_id"] for s in task["sources"]]
    return info


def tasks(request):
    state = request.app.state
    with closing(sqlite3.connect(state.db_path)) as db:
        reviews = {key: {"status": status, "updated_at": updated_at}
                   for key, status, _, updated_at in iter_scoped_reviews(db, state.catalog, request.scope["annotator"])}
    summaries = [
        {**task_metadata(task), **reviews.get(task["id"], {"status": "new", "updated_at": None})}
        for task in state.catalog.values()
    ]
    vocabulary = state.disease_vocabulary
    payload = {"tasks": summaries, "disease_vocabulary": list(vocabulary), "disease_suggestions": list(vocabulary.values())}
    patient = request.query_params.get("patient")
    if patient is not None:
        payload["requested_patient_excluded"] = (
            patient in state.excluded_tasks.values() and not any(task["patient_id"] == patient for task in summaries)
        )
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


def read_review(db, task, annotator):
    stored_status, revision, stored_answers, updated_at = stored_review(db, task, annotator)
    status, answers = scoped_review(task, stored_status, stored_answers)
    return status, revision, answers, updated_at if status != "new" else None


def task_detail(request):
    task = task_by_id(request)
    with closing(sqlite3.connect(request.app.state.db_path)) as db:
        status, revision, answers, updated_at = read_review(db, task, request.scope["annotator"])
    view = {**task_metadata(task), "eyes": task["eyes"]}
    view["review_warnings"] = [f"{eye} {msg}" for eye, a in answers.items()
                               for msg in a.pop("merge_warnings", [])]
    view["display_tags"] = {
        eye: display_disease_tags(request.app.state.disease_vocabulary, answer["disease_tags"])
        for eye, answer in answers.items()
    }
    return JSONResponse({**view, "status": status, "revision": revision, "answers": answers, "updated_at": updated_at},
                        headers={"Cache-Control": "no-store"})


def validate_review(body, task):
    if not isinstance(body, dict) or type(body.get("complete")) is not bool:
        raise HTTPException(422, "审核请求缺少有效的完成标记")
    if type(body.get("revision")) is not int or body["revision"] < 0:
        raise HTTPException(422, "审核请求缺少有效的版本号")
    answers = body.get("answers")
    if not isinstance(answers, dict) or set(answers) != set(task["eyes"]):
        raise HTTPException(422, "请为且仅为当前展示眼提交记录")
    for eye, answer in answers.items():
        if not isinstance(answer, dict) or "choice" not in answer:
            raise HTTPException(422, f"{eye} 的标注格式不正确")
        choice = answer["choice"]
        multi = len(targets(task)) > 1
        if multi:
            choices = answer.get("choices")
            if ("disease_tags" not in answer or not isinstance(choices, dict)
                    or choices.keys() - set(targets(task))
                    or any(v not in ("positive", "negative") for v in choices.values())
                    or choice not in (None, "normal", "indeterminate") or (choice and choices)):
                raise HTTPException(422, f"{eye} 请按目标病分别判断，整眼结论与逐病判断互斥")
        legacy_fields = {"choice", "note", "doctor_note", "selected_labels"}
        if "disease_tags" in answer:
            # Clients may echo read-only legacy fields from task_detail.
            allowed_fields = legacy_fields | {"disease_tags", "image_quality", "legacy_other", "unresolved_normal_tag"}
            if multi:
                allowed_fields.add("choices")
            if answer.keys() - allowed_fields:
                raise HTTPException(422, f"{eye} 的标注格式不正确")
            if choice not in (None, "indeterminate", "normal", "positive", "negative"):
                raise HTTPException(422, f"{eye} 的选择无效")
            tags = answer["disease_tags"]
            if (not isinstance(tags, list)
                    or any(not isinstance(tag, str) or re.search(r"[\r\n\v\f\x85\u2028\u2029]", tag)
                           for tag in tags)):
                raise HTTPException(422, f"{eye} 的病种标签需以单行文本列表提交")
            if choice in ("normal", "indeterminate") and any(tags):
                raise HTTPException(422, f"{eye} 的未见异常或无法判断与病种标签互斥")
            if "image_quality" in answer:
                quality = answer["image_quality"]
                sources = {
                    slot["candidates"][i]["original_url"]
                    for name in SLOT_MODALITIES
                    if (slot := task["eyes"][eye].get(name))
                    for i in displayed_candidate_indices(name, slot)
                }
                if (not isinstance(quality, dict) or quality.keys() - sources
                        or any(type(poor) is not bool for poor in quality.values())):
                    raise HTTPException(422, f"{eye} 的图像质量需按本眼展示的图像提交布尔值")
            continue
        # An open tab can still have an unsent draft from the previous interface.
        if answer.keys() - legacy_fields or not isinstance(answer.get("note"), str):
            raise HTTPException(422, f"{eye} 的标注格式不正确")
        if not isinstance(answer.get("doctor_note", ""), str):
            raise HTTPException(422, f"{eye} 的医生备注必须是文本")
        if not valid_label_list(answer.get("selected_labels", [])):
            raise HTTPException(422, f"{eye} 的已选标签必须是不重复的非空文本列表")
        if choice not in (None, "positive", "negative", "other") or (choice != "other" and answer["note"]):
            raise HTTPException(422, f"{eye} 的选择或说明无效")


def write_review(path, task, body, annotator):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        stored_status, revision, stored_answers, updated_at = stored_review(db, task, annotator)
        status, old_answers = scoped_review(task, stored_status, stored_answers)
        if revision != body["revision"]:
            raise HTTPException(409, "标注已在其他页面更新，请重新载入任务")
        answers = {}
        for eye, incoming in body["answers"].items():
            previous = old_answers[eye]
            # Older tabs can fetch a fresh revision while still using a three-slot editor.
            if "image_quality" not in incoming and (
                (previous["choice"] == "indeterminate" and incoming["choice"] != "indeterminate")
                or (len(previous["disease_tags"]) > 3 and len(incoming.get("disease_tags", ())) == 3)
            ):
                raise HTTPException(409, "标注界面已更新，请刷新后继续")
            if "disease_tags" in incoming:
                answer = {**previous, "choice": incoming["choice"], "disease_tags": incoming["disease_tags"]}
                if "choices" in previous:
                    answer["choices"] = incoming["choices"]
                if "image_quality" in incoming:
                    # A modern editor echoes old empty slots as [] and unrecorded quality as {}.
                    # Preserve the original payload when only the fellow eye was edited.
                    if (eye in stored_answers and previous["choice"] == incoming["choice"]
                            and [tag for tag in previous["disease_tags"] if tag.strip()] == incoming["disease_tags"]):
                        answer["disease_tags"] = previous["disease_tags"]
                    if incoming["image_quality"] or eye not in stored_answers:
                        answer["image_quality"] = {**previous.get("image_quality", {}), **incoming["image_quality"]}
            else:
                # Preserve slots omitted by older clients. The revision check above
                # also protects against a pending legacy tab overwriting newer edits.
                answer = {**previous, **incoming}
                if "legacy_other" in previous and incoming["choice"] == "other":
                    raise HTTPException(409, "标注界面已更新，请刷新后继续")
                allowed = set(task["eyes"][eye].get("recommended_labels", [])) | set(previous["selected_labels"])
                if not allowed.issuperset(answer["selected_labels"]):
                    raise HTTPException(422, f"{eye} 的已选标签包含该眼没有的推荐标签")
            if previous["choice"] == "other" and incoming["choice"] != "other":
                answer["legacy_other"] = {"choice": "other", "note": previous["note"]}
                answer["note"] = ""
            answer.pop("unresolved_normal_tag", None)
            normal_tags = [tag for tag in answer["disease_tags"] if is_no_abnormality(tag)]
            if normal_tags:
                # An old mixed finding may survive a draft save (even on the other eye).
                # Only allow existing instances and require explicit resolution before review.
                previous_tags = previous["disease_tags"]
                if body["complete"] or any(normal_tags.count(tag) > previous_tags.count(tag) for tag in normal_tags):
                    raise HTTPException(422, f"{eye} 请使用“未见异常”按钮，或删除旧的未见异常标签")
                if has_only_normal_tags(answer):
                    # Removing the last conflicting disease isn't a click on the normal button.
                    answer["unresolved_normal_tag"] = True
            if body["complete"]:
                answer.pop("merge_warnings", None)
            if body["complete"] and not eye_complete(task, answer):
                if len(targets(task)) > 1:
                    raise HTTPException(422, f"请为 {eye} 逐一判断所有目标病，或选择无法判断、未见异常")
                raise HTTPException(422, f"请为 {eye} 选择无法判断、未见异常、阳性或阴性，或确认至少一个其他病种")
            answers[eye] = answer
        if body["complete"]:
            next_status = "done"
        elif answers == old_answers:
            next_status = status
        elif any(map(has_edits, answers.values())):
            next_status = "draft"
        elif any("disease_tags" not in body["answers"][eye] and (a["doctor_note"].strip() or a["selected_labels"])
                 for eye, a in answers.items()):
            next_status = "draft"
        else:
            next_status = "new"
        if status != next_status or answers != old_answers:
            revision += 1
            # Preserve the exact raw payload of excluded or untouched historical eyes.
            for eye, answer in answers.items():
                if eye in stored_answers and answer == old_answers[eye]:
                    continue
                # Keep the original grades when a duplicate photo is removed
                # or a representative OCT frame is replaced.
                raw = stored_answers.get(eye, {})
                original = raw.get("image_quality", {})
                archive = raw.get("archived_image_quality", {})
                if original.keys() - old_answers[eye].get("image_quality", {}).keys():
                    archive = {**original, **archive}
                if archive:
                    answer["archived_image_quality"] = archive
                stored_answers[eye] = answer
            updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
            db.execute("""INSERT INTO reviews(annotator, task_id, revision, status, answers, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(annotator, task_id) DO UPDATE SET revision=excluded.revision, status=excluded.status,
                    answers=excluded.answers, updated_at=excluded.updated_at""",
                (annotator, task["id"], revision, next_status, json.dumps(stored_answers, ensure_ascii=False), updated_at))
        return {"status": next_status, "revision": revision, "updated_at": updated_at if next_status != "new" else None}


async def save_review(request):
    task = task_by_id(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "请求包含无效 JSON")
    validate_review(body, task)
    saved = await run_in_threadpool(write_review, request.app.state.db_path, task, body, request.scope["annotator"])
    return JSONResponse(saved, headers={"Cache-Control": "no-store"})


@lru_cache(maxsize=32)
def preview_jpeg(path, modified_ns, size):
    # JPEG draft reduction avoids allocating full-size SLO bitmaps for the reading grid.
    with Image.open(path) as img:
        img.draft("RGB", (1280, 1280))
        img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=90)
        return out.getvalue()


def serve_image(request, preview=False):
    record = request.app.state.files.get(request.path_params["image_id"])
    if record is None:
        raise HTTPException(404, "未找到影像")
    path, (_, _, modality) = record
    try:
        stat = path.stat()
        if preview and modality in SLOT_MODALITIES["top"]:
            return Response(preview_jpeg(path, stat.st_mtime_ns, stat.st_size), media_type="image/jpeg")
    except FileNotFoundError:
        raise HTTPException(404, "源影像文件不存在")
    return FileResponse(path, stat_result=stat)


def preview_image(request):
    return serve_image(request, preview=True)


def reader_page(request):
    filename = "research.html" if request.url.path == "/research" else "index.html"
    path = PROJECT / "web" / filename
    doctor = request.scope.get("campus_doctor")
    if doctor is None:
        return FileResponse(path)
    page = path.read_text(encoding="utf-8").replace(
        'data-campus-doctor=""', f'data-campus-doctor="{escape(doctor, quote=True)}"', 1)
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


async def error_json(request, exc):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)


def load_initial_drafts(source, catalog, expected_sha256=None):
    """Project the immutable, quality-confirmed backup onto the active patient tasks."""
    if expected_sha256 and hashlib.sha256(source.read_bytes()).hexdigest() != expected_sha256:
        raise ValueError("初始标注备份与指定的复核版不符")
    drafts = []
    uri = source.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for key, status, answers, _ in iter_scoped_reviews(db, catalog, "xirong"):
            task = catalog[key]
            if status != "done":
                raise ValueError(f"初始标注尚未审核完成 {key}")
            validate_review({"answers": answers, "revision": 0, "complete": True}, task)
            for eye, answer in answers.items():
                if not eye_complete(task, answer) or any(map(is_no_abnormality, answer["disease_tags"])):
                    raise ValueError(f"初始标注不满足逐眼审核条件 {key} {eye}")
                images = {im["original_url"] for im in task["research_eyes"][eye]["images"]}
                if images != set(answer.get("image_quality", {})):
                    raise ValueError(f"初始标注的逐图质量不完整 {key} {eye}")
            drafts.append((key, json.dumps(answers, ensure_ascii=False)))
    if not drafts or len(drafts) != len(catalog):
        raise ValueError("初始标注未覆盖当前任务清单")
    return drafts


def initialize_reviews(path, drafts, annotator):
    # Check and insert under one lock, even for concurrent first visits. A cleared
    # review remains a row with status 'new' and must never be filled in again.
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM reviews WHERE annotator=? LIMIT 1", (annotator,)).fetchone():
            return
        # An empty time projects to None until this annotator actually edits or confirms.
        db.executemany("""INSERT INTO reviews (annotator, task_id, revision, status, answers, updated_at)
                          VALUES (?, ?, 0, 'draft', ?, '')""",
                       ((annotator, key, answers) for key, answers in drafts))


def configure_reviews(state):
    default = PROJECT / ".local" / "reviews.sqlite3"
    path = Path(os.environ.get("BZK_REVIEW_DB", default)).resolve()
    source = os.environ.get("BZK_INITIAL_REVIEWS")
    state.initialize_reviews = None
    state.image_cookie = IMAGE_COOKIE
    if source is not None:
        source = Path(source).resolve(strict=True)
        if (path == default.resolve() or path == source or
                (path.exists() and (path.samefile(source) or (default.exists() and path.samefile(default))))):
            raise ValueError("预填入口须用 BZK_REVIEW_DB 指定独立数据库")
        drafts = load_initial_drafts(source, state.catalog, os.environ.get("BZK_INITIAL_REVIEWS_SHA256"))
        state.initialize_reviews = partial(initialize_reviews, path, drafts)
        state.image_cookie = "bzk_image_access_initial"
    state.db_path = path
    init_db(path)
    state.annotator_key = signing_key(path)


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        directory = Path(os.environ.get("BZK_MANIFEST_DIR", PROJECT / "data" / "complete"))
        app.state.catalog, app.state.files, app.state.excluded_tasks = read_catalog(directory)
        app.state.disease_vocabulary = read_disease_vocabulary(PROJECT / "docs" / "concepts.linyan59.en.txt")
        configure_reviews(app.state)
        yield

    return Starlette(routes=[
        Route("/", reader_page),
        Route("/research", reader_page),
        Route("/api/research", research_results),
        Route("/api/research/export.xlsx", export_results),
        Route("/api/tasks", tasks),
        Route("/api/tasks/{task_id}", task_detail),
        Route("/api/tasks/{task_id}/review", save_review, methods=["PUT"]),
        Route("/api/images/{image_id}", serve_image, name="original"),
        Route("/api/images/{image_id}/preview", preview_image, name="preview"),
        Mount("/static", StaticFiles(directory=PROJECT / "web", check_dir=False), name="static"),
    ], middleware=[Middleware(AnnotatorAccess)], lifespan=lifespan, exception_handlers={HTTPException: error_json})


app = create_app()
