"""Consolidate complete-scope review tasks without changing the underlying source manifests."""

from collections import defaultdict
from filecmp import cmp

from research_results import default_sources, displayed_candidate_indices


# Manually verified photographs from the same capture have different JPEG bytes.
# Match the two exact source paths, never other images from the same patient/date.
_CONFIRMED_CFP_COPIES = {
    f"BZK260824/3_UseableData/眼底/patient_290/CFP/patient_290_20251030_142527_Non_myd_{side}_001.jpg":
    f"BeiZiKe260807/3_UseableData/眼底/patient_027/CFP/patient_027_20251030_142527_Non_myd_{side}_001.jpg"
    for side in ("R", "L")
}


def _path(candidate, files):
    return files[candidate["original_url"].rsplit("/", 1)[1]][0]


def _merge_slot(name, row, slot, sources, files, aliases, original_paths):
    """Combine roster and source images without losing existing quality keys."""
    kept = []
    if original_paths:
        # For a task that keeps its original ID, retain the full old order and
        # URL keys. Add only the roster images the reader could not yet see.
        original = sources[0][name]
        for i in displayed_candidate_indices(name, original):
            old = original["candidates"][i]
            kept.append(({**old, "path": original_paths[old["original_url"]]}, old))

    # The old manifest stores paths relative to its batch; the roster includes the
    # batch prefix. Compare the resolved files, not their URL hashes or basenames.
    paths = {(_path(c, files), c["frame_index"]): i for i, (_, c) in enumerate(kept)}
    copies = {}
    for raw, candidate in zip(row[name]["candidates"], slot["candidates"]):
        path = _path(candidate, files)
        frame = candidate["frame_index"]
        key = path, frame
        if key in paths:
            continue
        if row["patient_id"] == "眼底组/patient_027" and raw["path"] in _CONFIRMED_CFP_COPIES:
            copies[key] = _CONFIRMED_CFP_COPIES[raw["path"]]
            continue
        # Compare only within this eye and slot. Where a single-task image is
        # already shown, even the modality label can differ between manifests
        # (patient_271: the old SLO and the roster CFP are identical files).
        for index, (_, other) in enumerate(kept):
            if frame != other["frame_index"]:
                continue
            if not original_paths and (candidate["modality"] != other["modality"]
                                       or candidate["capture_date"] != other["capture_date"]):
                continue
            if cmp(path, _path(other, files), shallow=False):
                paths[key] = index
                break
        else:
            paths[key] = len(kept)
            kept.append((raw, candidate))

    # The retained image may come after its copy. Reuse its index for both
    # source defaults and the historical quality URLs below.
    if copies:
        indices = {raw["path"]: i for i, (raw, _) in enumerate(kept)}
        for key, target in copies.items():
            if target not in indices:
                raise ValueError(f"本眼缺少指定保留的彩照 {target}")
            paths[key] = indices[target]

    # The first source is the task matching the final patient number. For eyes
    # previously split between tasks, keep each eye's own original default.
    for source in sources:
        original = source[name]
        for i in displayed_candidate_indices(name, original):
            old = original["candidates"][i]
            key = _path(old, files), old["frame_index"]
            if key not in paths:
                raise ValueError(f"原任务影像未在合并名单中找到 {key}")
            index = paths[key]
            if source is sources[0] and i == original["default_index"]:
                slot["default_index"] = index
            url = kept[index][1]["original_url"]
            if old["original_url"] != url:
                aliases[old["original_url"]] = url
    row[name]["candidates"] = [raw for raw, _ in kept]
    slot["candidates"] = [candidate for _, candidate in kept]


def _merge_eye(row, sources, root, prepare_slot, files, aliases, original_paths=None):
    # Include *all* eligible images in this roster row. For example, the old
    # patient_180 task alone did not contain all of patient_137's OD studies.
    image_row = {"patient_id": f"{row['group']}/{row['patient']}", "eye": row["eye"],
                 "visible": True, "source_aliases": row["source_aliases"]}
    slots = {}
    for name in ("top", "bottom"):
        if not row[name] or (name == "bottom" and any(c["modality"] != "OCT" for c in row[name])):
            raise ValueError(f"名单内缺少独立双模态影像 {row['patient']} {row['eye']}")
        image_row[name] = {"status": "available", "missing_reason": None, "default_index": 0, "candidates": row[name]}
        slots[name] = prepare_slot(image_row, name, root, files)
        _merge_slot(name, image_row, slots[name], sources, files, aliases, original_paths)
    label = "，".join(dict.fromkeys(s["label"] for s in sources if s["label"]))
    note = "，".join(dict.fromkeys(s["note"] for s in sources if s["note"]))
    recommended = list(dict.fromkeys(k for s in sources for k in s["recommended_labels"]))
    eye = {"label": label, "note": note, "recommended_labels": recommended, **slots}
    return eye, {"label": label, **default_sources(image_row, slots)}


def merge_catalog(catalog, files, excluded, rows, root, prepare_slot):
    """Build one task per final (group, patient). Keep retired source IDs for review history."""
    grouped = defaultdict(list)
    for task in catalog.values():
        grouped[task["final_group"], task["final_patient_id"]].append(task)

    merged = {}
    for (group, patient), sources in grouped.items():
        roster = {eye: rows[group, patient, eye] for eye in ("OD", "OS") if (group, patient, eye) in rows}
        if len(sources) == 1:
            original = sources[0]
            task = {**original, "diseases": [original["disease"]],
                    "eyes": original["eyes"].copy(), "research_eyes": original["research_eyes"].copy()}
            # Tasks created from the roster already include all its images.
            if original["id"].startswith("BZK260824:"):
                for eye, row in roster.items():
                    images = original["research_eyes"][eye]["images"]
                    paths = {img["original_url"]: img["path"] for img in images}
                    view, ref = _merge_eye(row, [original["eyes"][eye]], root, prepare_slot, files, {}, paths)
                    if len(ref["images"]) > len(images):
                        task["eyes"][eye], task["research_eyes"][eye] = view, ref
            merged[task["id"]] = task
            continue

        labels = list(dict.fromkeys(d for row in roster.values() for d in row["labels"]))
        # Roster labels supersede the obsolete patient_256 RVO target. Keep the
        # old source for provenance and quality, never as a new CRVO decision.
        active = [s for s in sources if s["disease"] in labels]
        active.sort(key=lambda s: (s["patient_id"].rsplit("/", 1)[-1] != patient, s["number"]))
        if not active or set(labels) != {s["disease"] for s in active}:
            raise ValueError(f"合并任务的目标病与名单不匹配 {group}/{patient}")
        task_id = f"患者:{group}:{patient}"
        task = {"id": task_id, "number": active[0]["number"], "patient_id": patient,
                "final_group": group, "final_patient_id": patient,
                "diseases": labels, "disease": "，".join(labels), "sources": sources,
                "eyes": {}, "research_eyes": {}, "image_aliases": {}}
        ordered = active + [s for s in sources if s["disease"] not in labels]
        for eye, row in roster.items():
            prior = [s["eyes"][eye] for s in ordered if eye in s["eyes"]]
            task["eyes"][eye], task["research_eyes"][eye] = _merge_eye(
                row, prior, root, prepare_slot, files, task["image_aliases"])
        for source in sources:
            excluded[source["id"]] = source["patient_id"]
        merged[task_id] = task

    used = {c["original_url"].rsplit("/", 1)[1] for task in merged.values() for eye in task["eyes"].values()
            for name in ("top", "bottom") for c in eye[name]["candidates"]}
    return merged, {key: files[key] for key in used}, excluded
