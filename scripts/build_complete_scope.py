"""Resolve the reviewed two-batch eye roster to its de-identified display images."""

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from eye_images import _candidate_order, representative_frame

PROJECT = Path(__file__).resolve().parents[1]
ROOT = Path("/data4/lhy/dataset/BeiZiKeData")
ROSTER = ROOT / "RawDataLable/前两批数据需标注眼别级标签眼底组患者List"
RELEASES = ("3_UseableData", "1_InitialCleanedData")


def display_candidate(db, source, patient, aliases, scan=None):
    # Some raw photos have a registered duplicate before the conversion step.
    rows = db.execute("""
        SELECT DISTINCT f.root, f.path, f.role, f.modality, f.eye, s.source_group, s.source_patient_id, s.batch
        FROM processing p JOIN files f ON f.id=p.output_file_id JOIN sources s ON s.id=f.source_id
        WHERE (p.input_file_id=:id OR p.input_file_id IN (
            SELECT p2.output_file_id FROM processing p2 JOIN files a ON a.id=p2.output_file_id
            WHERE p2.input_file_id=:id AND a.stage='原始'))
        AND f.stage='中间' AND f.patient_group=:grp AND f.patient_id=:patient
        AND f.modality=:mod AND (f.eye=:eye OR f.eye IS NULL)
    """, {"id": source["file_id"], "grp": patient[0], "patient": patient[1],
          "mod": source["modality"], "eye": source["eye"]})
    choices = []
    for row in rows:
        release = Path(row["root"])
        alias = [row["batch"], row["source_group"], row["source_patient_id"]]
        path = Path(row["path"])
        if (alias not in aliases or release.name not in RELEASES or release.parent != ROOT / row["batch"]
                or len(path.parts) < 4 or [alias[0], *path.parts[:2]] not in aliases
                or path.parts[2] != source["modality"] or ".." in path.parts):
            continue
        if scan:
            match = re.fullmatch(r"OCT_f(\d+)\.png", path.name)
            if row["role"] != "BScan" or not match:
                continue
            frame = int(match[1])
        else:
            if path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                continue
            frame = None
        if (release / path).is_file():
            choices.append((RELEASES.index(release.name), (release / path).relative_to(ROOT), frame))
    if not choices:
        raise ValueError(f"Missing display derivative for raw file {source['file_id']} ({patient})")
    tier = min(choice[0] for choice in choices)
    paths = sorted((path, frame) for rank, path, frame in choices if rank == tier)
    if scan:
        if len({path.parent for path, _ in paths}) != 1:
            raise ValueError(f"Ambiguous OCT series for {source['file_id']}")
        frames = {index: path for path, index in paths}
        if len(frames) != len(paths):
            raise ValueError(f"Ambiguous OCT frame for {source['file_id']}")
        frame = representative_frame(paths[0][0].parent, frames, min(frames) + max(frames))
        path = frames[frame]
    else:
        if len(paths) != 1:
            raise ValueError(f"Ambiguous photograph for {source['file_id']}")
        path, frame = paths[0]
    candidate = {"modality": source["modality"], "path": path.as_posix(), "raw_file_id": source["file_id"],
                 "capture_date": source["capture_date"] or None, "scan_type": ""}
    if scan:
        candidate.update(frame_index=frame, scan_type=scan["code"].split("_")[-1],
                         exported_frame_indices=[index for _, index in paths])
    return candidate


def build():
    roster = ROSTER / "待医生标注眼别名单.csv"
    evidence = json.loads((ROSTER / "核对记录/患者与原始影像依据.json").read_bytes())
    people = {(p["patient_group"], p["patient_id"]): p for p in evidence["candidates"]}
    eyes = {}
    with roster.open(encoding="utf-8-sig", newline="") as stream, closing(sqlite3.connect(
        (ROOT / "CleanedData/ProcessProgress.sqlite").as_uri() + "?mode=ro", uri=True
    )) as db:
        db.row_factory = sqlite3.Row
        for row in csv.DictReader(stream):
            patient = row["数据集"], row["患者编号"]
            eye = row["眼别代码"]
            key = (*patient, eye)
            if key in eyes or patient[0] != "眼底组" or not row["患者级标签"].strip():
                raise ValueError(f"Invalid roster row {key}")
            person = people[patient]
            aliases = [[a["batch"], a["source_group"], a["source_patient_id"]] for a in person["source_aliases"]]
            top = [display_candidate(db, f, patient, aliases) for f in person["fundus_files"] if f["eye"] == eye]
            bottom = []
            for scan in person["independent_oct_scans"]:
                if scan["eye"] != eye:
                    continue
                files = scan["structural_files"]
                if (len(files) != 1 or files[0]["eye"] != eye or files[0]["modality"] != "OCT"
                        or "OCTA" in scan["code"].upper()):
                    raise ValueError(f"Unresolved structural scan {key} {scan['code']}")
                bottom.append(display_candidate(db, files[0], patient, aliases, scan))
            expected = Counter({m: int(n) for m, n in re.findall(r"(CFP|SLO)\s*(\d+)张", row["眼底图资料"])})
            if not top or not bottom or Counter(c["modality"] for c in top) != expected or len(bottom) != int(row["独立OCT组数"]):
                raise ValueError(f"Imaging evidence differs from roster {key}")
            # Identical raw copies can lead to the same cleaned image.
            slots = {k: sorted({c["path"]: c for c in v}.values(), key=_candidate_order)
                     for k, v in (("top", top), ("bottom", bottom))}
            eyes[key] = {"group": patient[0], "patient": patient[1], "eye": eye, "labels": row["患者级标签"].split("；"),
                         "source_aliases": aliases, **slots}
    if len({key[:2] for key in eyes}) != 255 or Counter(key[2] for key in eyes) != {"OD": 249, "OS": 247}:
        raise ValueError("Roster differs from the approved scope")
    return {"image_root": str(ROOT), "roster_sha256": hashlib.sha256(roster.read_bytes()).hexdigest(),
            "eyes": list(eyes.values())}


if __name__ == "__main__":
    scope = build()
    destination = PROJECT / "data/complete/roster.json"
    destination.parent.mkdir(exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, delete=False) as output:
        json.dump(scope, output, ensure_ascii=False, indent=2)
        output.write("\n")
    Path(output.name).chmod(0o644)
    Path(output.name).replace(destination)
