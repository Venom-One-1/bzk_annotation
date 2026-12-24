"""Project per-annotator source reviews onto the current task and its eligible eyes."""

import json
import re
from datetime import datetime


def has_disease_name(answer):
    return any(re.search(r"[^\s\ufeff]", tag) for tag in answer.get("disease_tags", ()))


def is_no_abnormality(tag):
    # Older clients stored the vocabulary key or the doctor's literal text.
    return re.sub(r"[\s_\ufeff]+", " ", tag.casefold()).strip() in {"no abnormality", "未见异常"}


def has_only_normal_tags(answer):
    tags = [tag for tag in answer["disease_tags"] if re.search(r"[^\s\ufeff]", tag)]
    return (answer["choice"] is None and not answer.get("choices") and bool(tags)
            and all(is_no_abnormality(tag) for tag in tags))


def scoped_review(task, stored_status, stored_answers):
    """Project stored answers and progress onto the eyes that are still eligible."""
    answers = {
        eye: {"choice": None, "note": "", "doctor_note": "", "selected_labels": [],
              "disease_tags": ["", "", ""], **stored_answers.get(eye, {})}
        for eye in task["eyes"]
    }
    for eye, answer in answers.items():
        # Duplicate photos can have aliases. A replacement OCT frame is a new
        # image and must stay ungraded until it has its own assessment.
        answer.pop("archived_image_quality", None)
        if answer.get("image_quality") and eye in task.get("research_eyes", {}):
            warnings = list(answer.get("merge_warnings", []))
            answer["image_quality"] = _merge_quality(task, eye, [answer], warnings)
            if warnings:
                answer["merge_warnings"] = warnings
                stored_status = "draft"
        if len(targets(task)) > 1:
            answer.setdefault("choices", {})
        if not answer.get("unresolved_normal_tag") and has_only_normal_tags(answer):
            # A solitary older finding has the same meaning as the explicit button.
            # Keep mixed findings intact for the doctor to resolve.
            answer.update(choice="normal", disease_tags=["", "", ""])
    if stored_answers.keys() - answers.keys() and not any(
        has_edits(a) or a["note"].strip() or a["doctor_note"].strip() or a["selected_labels"]
        for a in answers.values()
    ):
        return "new", answers
    return stored_status, answers


def targets(task):
    return task.get("diseases") or [task.get("disease", "")]


def eye_complete(task, answer):
    if answer["choice"] in ("normal", "indeterminate"):
        return True
    if len(targets(task)) > 1:
        return set(answer.get("choices", {})) == set(targets(task))
    return answer["choice"] in ("positive", "negative") or (answer["choice"] is None and has_disease_name(answer))


def has_edits(answer):
    return (answer["choice"] is not None or answer.get("choices") or has_disease_name(answer)
            or any(answer.get("image_quality", {}).values()) or answer.get("merge_warnings"))


def _merge_quality(task, eye, answers, warnings):
    ratings = {}
    aliases = task.get("image_aliases", {})
    for answer in answers:
        for url, value in answer.get("image_quality", {}).items():
            key = aliases.get(url, url)
            ratings.setdefault(key, set()).add(value)
    quality = {}
    for image in task["research_eyes"][eye]["images"]:
        url = image["original_url"]
        values = ratings.get(url, set())
        if len(values) > 1:
            warnings.append(f"{image['modality']} 第 {image['ordinal']} 张原质量标记冲突，请复核")
        elif values:
            quality[url] = next(iter(values))
    return quality


def _combine_eye(task, eye, records):
    """Combine only this eye's eligible source records, leaving originals in SQLite."""
    out = {"choice": None, "disease_tags": [], "selected_labels": []}
    warnings = []
    decisions = {}
    exclusive = set()
    labels = targets(task)
    for source, answer in records:
        disease = source["disease"]
        # The retired RVO task contributes image quality, never a CRVO decision.
        if disease not in labels:
            continue
        for field in ("disease_tags", "selected_labels"):
            for tag in answer[field]:
                if tag.strip() and tag not in out[field]:
                    out[field].append(tag)
        for field in ("note", "doctor_note"):
            if answer[field].strip():
                out[field] = "\n".join(dict.fromkeys(filter(None, [out.get(field), answer[field]])))
        choice = answer["choice"]
        if choice in ("positive", "negative"):
            decisions.setdefault(disease, set()).add(choice)
        elif choice in ("normal", "indeterminate"):
            exclusive.add(choice)
        elif choice == "other":
            warnings.append(f"原任务 {source['number']} 有旧版其他结论，请复核")
        if answer.get("legacy_other"):
            out["legacy_other"] = answer["legacy_other"]
        if answer.get("unresolved_normal_tag"):
            out["unresolved_normal_tag"] = True

    if len(exclusive) > 1 or (exclusive and (decisions or out["disease_tags"])):
        descriptions = {"normal": "未见异常", "indeterminate": "无法判断",
                        "positive": "阳性", "negative": "阴性"}
        history = "、".join(f"任务 {s['number']} {s['disease']} {descriptions[a['choice']]}"
                           for s, a in records if s["disease"] in labels and a["choice"] in descriptions)
        warnings.append(f"原任务整眼结论发生冲突（{history}），请重新判断")
        decisions.clear()
    elif exclusive:
        out["choice"] = next(iter(exclusive))
    for disease, values in decisions.items():
        if len(values) > 1:
            warnings.append(f"{disease} 原任务同时存在阳性和阴性，请重新判断")
        elif len(labels) > 1:
            out.setdefault("choices", {})[disease] = next(iter(values))
        else:
            out["choice"] = next(iter(values))

    out["image_quality"] = _merge_quality(task, eye, (a for _, a in records), warnings)
    if warnings:
        out["merge_warnings"] = warnings
    return out


def _project_sources(task, rows):
    # This is a read-only fallback until the doctor saves the consolidated task.
    # Never rewrite the source rows, even after the new review is complete.
    by_eye = {eye: [] for eye in task["eyes"]}
    reviewed = True
    times = []
    for source in task["sources"]:
        status, _, raw, updated_at = rows.get(source["id"], ("new", 0, {}, None))
        status, answers = scoped_review(source, status, raw)
        if source["disease"] in targets(task):
            if status != "done":
                reviewed = False
            if status in ("draft", "done") and updated_at:
                times.append(updated_at)
        for eye, answer in answers.items():
            if eye in by_eye:
                by_eye[eye].append((source, answer))
    combined = {eye: _combine_eye(task, eye, records) for eye, records in by_eye.items()}
    if reviewed and all(eye_complete(task, a) and not a.get("merge_warnings")
                        and not any(map(is_no_abnormality, a["disease_tags"])) for a in combined.values()):
        status = "done"
    else:
        status = "draft" if any(map(has_edits, combined.values())) else "new"
    return status, 0, combined, max(times, default=None)


def _stored(task, rows):
    if task["id"] in rows:
        return rows[task["id"]]
    if any(s["id"] in rows for s in task.get("sources", ())):
        return _project_sources(task, rows)
    return "new", 0, {}, None


def _review_time(value):
    # SQLite's historical CURRENT_TIMESTAMP values have seconds precision.
    # Use a single UTC text format so the browser can compare without losing microseconds.
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).isoformat(" ", timespec="microseconds")
    except ValueError:
        return None


def _records(db, annotator, ids=None):
    sql = "SELECT task_id, status, revision, answers, updated_at FROM reviews WHERE annotator = ?"
    params = [annotator]
    if ids:
        sql += " AND task_id IN (" + ",".join("?" for _ in ids) + ")"
        params.extend(ids)
    return {key: (status, revision, json.loads(raw), _review_time(updated_at))
            for key, status, revision, raw, updated_at in db.execute(sql, params)}


def stored_review(db, task, annotator):
    ids = [task["id"], *(s["id"] for s in task.get("sources", ()))]
    return _stored(task, _records(db, annotator, ids))


def iter_scoped_reviews(db, catalog, annotator):
    rows = _records(db, annotator)
    for key, task in catalog.items():
        status, _, answers, updated_at = _stored(task, rows)
        if key in rows or answers:
            status, answers = scoped_review(task, status, answers)
            yield key, status, answers, updated_at if status != "new" else None


def read_scoped_reviews(db, catalog, annotator):
    return {key: (status, answers) for key, status, answers, _ in iter_scoped_reviews(db, catalog, annotator)}
