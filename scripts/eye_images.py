"""Index per-eye images in one BZK 3_UseableData release."""

import csv
import re
from datetime import date, datetime
from pathlib import Path, PurePosixPath


EYES = {"右眼": "OD", "左眼": "OS"}
PHOTO_TYPES = {"CFP", "SLO"}
SCAN_TYPES = {"OCT", "OCTA"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}
FRAME_NAME = re.compile(r"OCT_f(\d+)\.png")
DATE_DIRECTORY = re.compile(r"(20\d{2})-(\d{1,2})-(\d{1,2})")
# Relative to the dataset root so both manifests identify the same acquisition.
REVIEWED_OCT_FRAMES = {
    Path("BZK260824/3_UseableData/眼底/patient_231/OCT/20260413_163946_右眼_12.00mm_辐射扫描"): 7,
}


def representative_frame(series, frames, doubled_midpoint):
    """Apply an acquisition-specific review before the usual midpoint rule."""
    override = REVIEWED_OCT_FRAMES.get(series)
    if override is not None:
        name = f"OCT_f{override:04d}.png"
        if override not in frames or frames[override].name != name:
            raise ValueError(f"Missing reviewed OCT frame: {series / name}")
        return override
    return min(frames, key=lambda i: (abs(2 * i - doubled_midpoint), i))


def _read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def _source_date(source_path):
    # Only a whole, unambiguous date directory is evidence of a capture date.
    dates = set()
    for part in PurePosixPath(source_path.replace("\\", "/")).parts[:-1]:
        match = DATE_DIRECTORY.fullmatch(part)
        if match:
            dates.add(date(*map(int, match.groups())).isoformat())
    return dates.pop() if len(dates) == 1 else None


def load_image_context(usable_root):
    """Read the shared reports once, without retaining original patient paths."""
    reports = Path(usable_root) / "_reports"
    volumes = {}
    for row in _read_rows(reports / "dicom_inventory.csv"):
        if row["dataset"] != "眼底" or row["component"] != "OCT" or row["status"] != "built":
            continue
        path = row["output_path"]
        count = int(row["frame_count"]) if row["frame_count"] else None
        if count is not None and count < 1:
            raise ValueError(f"Invalid original frame count for {path}: {count}")
        entry = (row["patient_id"], row["eye"], row["modality"], count)
        if path in volumes and volumes[path] != entry:
            raise ValueError(f"Conflicting OCT inventories for {path}")
        volumes[path] = entry

    date_sets = {}
    for row in _read_rows(reports / "manifest.csv"):
        if row["dataset"] != "眼底" or row["modality"] not in PHOTO_TYPES or row["status"] != "built":
            continue
        source_date = _source_date(row["source_path"])
        if source_date:
            key = (row["patient_id"], row["modality"], row["output_path"])
            date_sets.setdefault(key, set()).add(source_date)
    photo_dates = {key: next(iter(values)) for key, values in date_sets.items() if len(values) == 1}
    return {"volumes": volumes, "photo_dates": photo_dates}


def _validate_acquisition(root, patient_id, row):
    eye, modality = row["eye"], row["modality"]
    if row["patient_id"] != patient_id or row["dataset"] != "眼底" or eye not in EYES:
        raise ValueError(f"Invalid acquisition identity for {patient_id}: {row['output_path']}")
    if modality not in PHOTO_TYPES | SCAN_TYPES:
        raise ValueError(f"Unknown modality for {patient_id}: {modality}")
    rel = PurePosixPath(row["output_path"])
    if len(rel.parts) != 4 or rel.parts[:3] != ("眼底", patient_id, modality) or ".." in rel.parts:
        raise ValueError(f"Unexpected acquisition path: {rel}")
    path = root / rel
    if not path.resolve().is_relative_to((root / "眼底" / patient_id).resolve()):
        raise ValueError(f"Acquisition outside patient directory: {rel}")
    if not (path.is_file() if modality in PHOTO_TYPES else path.is_dir()):
        raise ValueError(f"Missing acquisition or wrong file type: {rel}")

    # Scan folder names carry Chinese laterality. CFP also uses _R_ / _L_.
    markers = set(re.findall("[左右]", rel.name))
    markers.update({"R": "右", "L": "左"}[m] for m in re.findall(r"(?:^|_)([RL])(?=_|\.|$)", rel.name))
    if markers and markers != {eye[0]}:
        raise ValueError(f"Eye mismatch in {rel}: expected {eye}")
    embedded_ids = set(re.findall(r"patient_\d+", rel.name))
    if embedded_ids and embedded_ids != {patient_id}:
        raise ValueError(f"Patient mismatch in filename: {rel}")
    return path


def _scan_evidence(root, directory, row, context):
    """Return displayable-image presence, a representative B-scan and frame count."""
    entries = [f for f in directory.iterdir()
               if f.suffix.lower() in IMAGE_SUFFIXES and f.is_file() and f.stat().st_size]
    frames = {}
    for path in entries:
        match = FRAME_NAME.fullmatch(path.name)
        if match:
            number = int(match.group(1))
            if number in frames:
                raise ValueError(f"Duplicate structural frame number in {directory}")
            frames[number] = path
    if not frames:
        return bool(entries), None, 0
    indices = sorted(frames)
    volume = context["volumes"].get(row["output_path"])
    original_count = None
    if volume:
        if volume[:3] != (row["patient_id"], row["eye"], row["modality"]):
            raise ValueError(f"Inventory identity mismatch in {directory}")
        original_count = volume[3]
    if original_count is not None:
        if indices[-1] >= original_count:
            raise ValueError(f"Exported frame exceeds DICOM frame count in {directory}")
        doubled_midpoint = original_count - 1
        midpoint_source = "dicom_inventory"
    else:
        doubled_midpoint = indices[0] + indices[-1]
        midpoint_source = "exported_range"
    series = directory.relative_to(root.parent.parent)
    index = representative_frame(series, frames, doubled_midpoint)
    return True, {
        "path": frames[index].relative_to(root).as_posix(),
        "frame_index": index,
        "original_frame_count": original_count,
        "exported_frame_indices": indices,
        "frame_midpoint_source": midpoint_source,
    }, len(indices)


def _date_fields(row, context):
    timestamp = row["acquisition_datetime"].strip()
    if timestamp:
        return {"capture_date": datetime.fromisoformat(timestamp).date().isoformat(),
                "date_source": "acquisition_datetime"}
    key = (row["patient_id"], row["modality"], row["output_path"])
    fallback = context["photo_dates"].get(key)
    return {"capture_date": fallback, "date_source": "manifest_source_path" if fallback else None}


def _candidate_order(candidate):
    modality = candidate["modality"]
    scan_type = candidate["scan_type"] or ""
    single_frame = len(candidate.get("exported_frame_indices", ())) == 1
    conventional = "辐射扫描" in scan_type or "黄斑OCTA" in scan_type
    capture_date = candidate["capture_date"]
    return (modality in {"SLO", "OCTA"}, single_frame, not conventional,
            capture_date is None, capture_date or "", candidate["path"])


def _slot(visible, candidates, reason):
    candidates.sort(key=_candidate_order)
    return {
        "status": "available" if candidates else ("missing" if visible else "hidden"),
        "missing_reason": reason if visible and not candidates else None,
        "candidates": candidates,
        "default_index": 0 if candidates else None,
    }


def collect_eye_images(usable_root, patient_id, context):
    """Collect every usable candidate and choose defaults in a reproducible order."""
    if not re.fullmatch(r"patient_\d+", patient_id):
        raise ValueError(f"Invalid patient ID: {patient_id}")
    root = Path(usable_root)
    counts = ("cfp_count", "slo_count", "oct_group_count", "octa_group_count",
              "oct_bscan_count", "octa_bscan_count")
    eyes = {code: {"visible": False, "top": [], "bottom": [], "batch_counts": dict.fromkeys(counts, 0)}
            for code in EYES.values()}
    index = root / "眼底" / patient_id / "metadata" / "acquisitions.csv"
    seen = set()
    for row in _read_rows(index):
        path = _validate_acquisition(root, patient_id, row)
        if row["output_path"] in seen:
            raise ValueError(f"Duplicate acquisition path: {row['output_path']}")
        seen.add(row["output_path"])
        result = eyes[EYES[row["eye"]]]
        modality = row["modality"]
        counts_eye = result["batch_counts"]
        if modality in PHOTO_TYPES:
            if path.suffix.lower() not in IMAGE_SUFFIXES:
                raise ValueError(f"Invalid photograph format: {path}")
            if not path.stat().st_size:
                continue
            counts_eye[modality.lower() + "_count"] += 1
            result["visible"] = True
            candidate = {"path": row["output_path"]}
            slot = "top"
        else:
            counts_eye[modality.lower() + "_group_count"] += 1
            has_image, candidate, frame_count = _scan_evidence(root, path, row, context)
            counts_eye[modality.lower() + "_bscan_count"] += frame_count
            result["visible"] |= has_image
            if candidate is None:
                continue
            slot = "bottom"
        candidate.update(modality=modality, scan_type=row["scan_type"], **_date_fields(row, context))
        result[slot].append(candidate)
    for result in eyes.values():
        result["top"] = _slot(result["visible"], result["top"], "缺少彩照或 SLO")
        result["bottom"] = _slot(result["visible"], result["bottom"], "缺少 OCT 及 OCTA 结构 B 扫描")
    return eyes
