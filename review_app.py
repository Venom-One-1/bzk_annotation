"""Serve the batch manifests, retinal images and local physician reviews."""

import hashlib
import io
from html import escape
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager, closing
from functools import lru_cache
from pathlib import Path

from PIL import Image
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from research_results import default_sources, export_results, research_results


PROJECT = Path(__file__).resolve().parent
EYES = ("OD", "OS")
SLOT_MODALITIES = {"top": ("CFP", "SLO"), "bottom": ("OCT", "OCTA")}
NOTE_SEPARATORS = r"[，,；;、]"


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


def read_catalog(directory):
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

    catalog, files = {}, {}
    for number, task in enumerate(manifest["tasks"], start=1):
        task_id, patient = task["task_id"], task["patient_id"]
        if task_id in catalog or set(task["eyes"]) != set(EYES):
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
            label = display_disease(manifest["batch"], reference["qijie_label"])
            research_eyes[eye] = {"label": label, **default_sources(row)}
            if row["visible"]:
                eyes[eye] = {
                    "label": label,
                    "note": reference_note(reference["qijie_note"]),
                    **slots,
                }
        if not eyes:
            raise ValueError(f"任务没有可展示眼 {task_id}")
        catalog[task_id] = {"id": task_id, "number": number, "patient_id": patient,
                            "disease": display_disease(manifest["batch"], task["target_disease"]),
                            "eyes": eyes, "research_eyes": research_eyes}
    if rows:
        raise ValueError("逐眼影像清单存在没有对应任务的眼记录")
    return catalog, files


def prepare_slot(row, name, root, files):
    slot = row[name]
    candidates = slot["candidates"]
    default = slot["default_index"]
    expected = "hidden" if not row["visible"] else "available" if candidates else "missing"
    if (slot["status"] != expected or bool(slot["missing_reason"]) != (expected == "missing")
            or (candidates and (type(default) is not int or not 0 <= default < len(candidates)))
            or (not candidates and default is not None) or (candidates and not row["visible"])):
        raise ValueError(f"无效的展示位 {row['task_id']} {row['eye']} {name}")
    prepared = []
    for candidate in candidates:
        modality = candidate["modality"]
        rel = Path(candidate["path"])
        if (modality not in SLOT_MODALITIES[name] or rel.is_absolute() or ".." in rel.parts
                or len(rel.parts) < 4 or rel.parts[1:3] != (row["patient_id"], modality)):
            raise ValueError(f"无效的影像来源 {rel}")
        other_eye = "左眼" if row["eye"] == "OD" else "右眼"
        path = (root / rel).resolve(strict=True)
        if other_eye in str(rel) or not path.is_relative_to(root) or not path.is_file():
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
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS reviews (
            task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL,
            answers TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        db.commit()


def empty_answers(task):
    return {eye: {"choice": None, "note": "", "doctor_note": ""} for eye in task["eyes"]}


def task_by_id(request):
    task = request.app.state.catalog.get(request.path_params["task_id"])
    if task is None:
        raise HTTPException(404, "未找到任务")
    return task


def tasks(request):
    with closing(sqlite3.connect(request.app.state.db_path)) as db:
        statuses = dict(db.execute("SELECT task_id, status FROM reviews"))
    summaries = [
        {**{k: task[k] for k in ("id", "number", "patient_id", "disease")}, "status": statuses.get(task["id"], "new")}
        for task in request.app.state.catalog.values()
    ]
    return JSONResponse({"tasks": summaries}, headers={"Cache-Control": "no-store"})


def read_review(db, task):
    row = db.execute("SELECT status, revision, answers FROM reviews WHERE task_id=?", (task["id"],)).fetchone()
    if row is None:
        return "new", 0, empty_answers(task)
    answers = json.loads(row[2])
    for answer in answers.values():
        answer.setdefault("doctor_note", "")
    return row[0], row[1], answers


def task_detail(request):
    task = task_by_id(request)
    with closing(sqlite3.connect(request.app.state.db_path)) as db:
        status, revision, answers = read_review(db, task)
    view = {key: task[key] for key in ("id", "number", "patient_id", "disease", "eyes")}
    return JSONResponse({**view, "status": status, "revision": revision, "answers": answers},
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
        if not isinstance(answer, dict) or set(answer) not in ({"choice", "note"}, {"choice", "note", "doctor_note"}):
            raise HTTPException(422, f"{eye} 的标注格式不正确")
        if not isinstance(answer.get("doctor_note", ""), str):
            raise HTTPException(422, f"{eye} 的医生备注必须是文本")
        choice, note = answer["choice"], answer["note"]
        if choice not in (None, "positive", "negative", "other") or not isinstance(note, str):
            raise HTTPException(422, f"{eye} 的选择或说明无效")
        if choice != "other" and note:
            raise HTTPException(422, f"{eye} 仅在选择其他时填写说明")
        if body["complete"] and (choice is None or (choice == "other" and not note.strip())):
            raise HTTPException(422, f"请填写完整的 {eye} 标注")


def write_review(path, task, body):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        status, revision, old_answers = read_review(db, task)
        if revision != body["revision"]:
            raise HTTPException(409, "标注已在其他页面更新，请重新载入任务")
        # Older clients omit doctor_note. Preserve it under the same revision lock.
        answers = {
            eye: {"doctor_note": old_answers[eye]["doctor_note"], **answer}
            for eye, answer in body["answers"].items()
        }
        if body["complete"]:
            next_status = "done"
        elif answers == old_answers:
            next_status = status
        elif any(a["choice"] is not None or a["doctor_note"].strip() for a in answers.values()):
            next_status = "draft"
        else:
            next_status = "new"
        if status != next_status or answers != old_answers:
            revision += 1
            db.execute("""INSERT INTO reviews(task_id, revision, status, answers) VALUES (?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET revision=excluded.revision, status=excluded.status,
                    answers=excluded.answers, updated_at=CURRENT_TIMESTAMP""",
                (task["id"], revision, next_status, json.dumps(answers, ensure_ascii=False)))
        return {"status": next_status, "revision": revision}


async def save_review(request):
    task = task_by_id(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "请求包含无效 JSON")
    validate_review(body, task)
    saved = await run_in_threadpool(write_review, request.app.state.db_path, task, body)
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


def reader_page(request, filename):
    path = PROJECT / "web" / filename
    doctor = request.scope.get("campus_doctor")
    if doctor is None:
        return FileResponse(path)
    logout = (f'<form id="campus-logout" data-doctor="{escape(doctor, quote=True)}" '
              'action="/logout" method="post"><button type="submit">退出登录</button></form>')
    return HTMLResponse(path.read_text(encoding="utf-8").replace("<!-- campus-logout -->", logout))


def index(request):
    return reader_page(request, "index.html")


def research_page(request):
    return reader_page(request, "research.html")


async def error_json(request, exc):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        directory = Path(os.environ.get("BZK_MANIFEST_DIR", PROJECT / "data" / "BZK260824"))
        app.state.catalog, app.state.files = read_catalog(directory)
        app.state.db_path = Path(os.environ.get("BZK_REVIEW_DB", PROJECT / ".local" / "reviews.sqlite3"))
        init_db(app.state.db_path)
        yield

    return Starlette(routes=[
        Route("/", index),
        Route("/research", research_page),
        Route("/api/research", research_results),
        Route("/api/research/export.xlsx", export_results),
        Route("/api/tasks", tasks),
        Route("/api/tasks/{task_id}", task_detail),
        Route("/api/tasks/{task_id}/review", save_review, methods=["PUT"]),
        Route("/api/images/{image_id}", serve_image, name="original"),
        Route("/api/images/{image_id}/preview", preview_image, name="preview"),
        Mount("/static", StaticFiles(directory=PROJECT / "web", check_dir=False), name="static"),
    ], lifespan=lifespan, exception_handlers={HTTPException: error_json})


app = create_app()
