"""Build the BZK260824 doctor-review task and image manifests."""

import argparse
import fcntl
import hashlib
import json
import os
import re
from collections import defaultdict
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

from eye_images import collect_eye_images, load_image_context
from task_workbooks import load_eye_rows


BATCH = "BZK260824"
EYES = ("OD", "OS")
IMAGE_FILE = "eye_images.json"


def build_manifests(project_root, batch_root):
    qijie = project_root / "docs/BZK260824_qijie逐眼标注.xlsx"
    metadata = project_root / "docs/北自科数据集MetaData.xlsx"
    mapping = batch_root / "4_ManualLabel/exports/BZK260824_qijie编号与CleanedData对应.xlsx"
    usable_root = batch_root / "3_UseableData"
    rows = load_eye_rows(qijie, mapping, metadata)
    if not rows:
        raise ValueError("QiJie 工作簿没有逐眼记录")
    context = load_image_context(usable_root)
    tasks = []
    image_rows = []
    for patient_id, patient_rows in groupby(
        sorted(rows, key=lambda r: r["patient_id"]), key=lambda r: r["patient_id"]
    ):
        if not re.fullmatch(r"patient_[0-9]+", patient_id):
            raise ValueError(f"无效的本批患者编号 {patient_id!r}")
        images = collect_eye_images(usable_root, patient_id, context)
        disease_rows = defaultdict(dict)
        for row in patient_rows:
            by_eye = disease_rows[row["target_disease"]]
            if row["eye"] in by_eye:
                raise ValueError(f'{patient_id} {row["target_disease"]} 有重复眼别')
            by_eye[row["eye"]] = row
        for disease, by_eye in sorted(disease_rows.items()):
            if set(by_eye) != set(EYES):
                raise ValueError(f"{patient_id} {disease} 的工作簿缺少一侧眼记录")
            task_id = f"{BATCH}:{patient_id}:{disease}"
            task = {"task_id": task_id, "patient_id": patient_id,
                    "target_disease": disease, "eyes": {}}
            for eye in EYES:
                row = by_eye[eye]
                view = images[eye]
                merged = row["merged_metadata"]
                task["eyes"][eye] = {
                    "visible": view["visible"],
                    "source_row": row["source_row"],
                    "qijie_label": row["qijie_label"],
                    "qijie_note": row["qijie_note"],
                    "merged_metadata": merged,
                    "differing_count_fields": [
                        k for k, count in view["batch_counts"].items() if count != merged[k]
                    ],
                }
                image_rows.append({"task_id": task_id, "patient_id": patient_id, "eye": eye, **view})
            tasks.append(task)
    header = {"schema_version": 1, "batch": BATCH}
    task_doc = {
        **header,
        "qijie_workbook": str(qijie.relative_to(project_root)),
        "merged_workbook": str(metadata.relative_to(project_root)),
        "mapping_workbook": str(mapping),
        "image_manifest": IMAGE_FILE,
        "tasks": tasks,
    }
    image_doc = {**header, "image_root": str(usable_root), "eyes": image_rows}
    return task_doc, image_doc


def dump_bytes(document):
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write_manifests(output, tasks, images):
    # Finish reading and validating all inputs before publishing either file.
    image_bytes = dump_bytes(images)
    tasks["image_manifest_sha256"] = hashlib.sha256(image_bytes).hexdigest()
    task_bytes = dump_bytes(tasks)
    output.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output) as staging_dir:
        staging = Path(staging_dir)
        (staging / IMAGE_FILE).write_bytes(image_bytes)
        (staging / "tasks.json").write_bytes(task_bytes)
        # Serialize publishers. The checksum lets readers verify both files together.
        directory_fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX)
            current_image = output / IMAGE_FILE
            previous_image = staging / "previous-images"
            if current_image.exists():
                os.link(current_image, previous_image)
            (staging / IMAGE_FILE).replace(current_image)
            try:
                (staging / "tasks.json").replace(output / "tasks.json")
            except OSError:
                if previous_image.exists():
                    previous_image.replace(current_image)
                else:
                    current_image.unlink()
                raise
        finally:
            os.close(directory_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--batch-root", type=Path,
                        default=Path("/data4/lhy/dataset/BeiZiKeData") / BATCH)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    project_root = args.project_root.resolve()
    output = args.output_dir or project_root / "data" / BATCH
    tasks, images = build_manifests(project_root, args.batch_root.resolve())
    write_manifests(output, tasks, images)
    visible = sum(eye["visible"] for eye in images["eyes"])
    print(f'{len(tasks["tasks"])} 条任务，{len(images["eyes"])} 条逐眼记录，'
          f'{visible} 只展示眼。清单位于 {output}')


if __name__ == "__main__":
    main()
