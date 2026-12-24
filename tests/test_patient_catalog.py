"""Regression tests for one task per person, independent of any review database."""

import json
import unittest
from collections import Counter
from pathlib import Path

from review_app import PROJECT, read_catalog
from scripts.eye_images import representative_frame


class PatientCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = PROJECT / "data" / "complete"
        catalog, cls.files, cls.excluded = read_catalog(directory)
        cls.tasks = list(catalog.values())
        cls.by_number = {t["patient_id"].rsplit("/", 1)[-1]: t for t in cls.tasks}
        cls.merged = [t for t in cls.tasks if "sources" in t]
        manifest = json.loads((directory / "roster.json").read_bytes())
        cls.root = Path(manifest["image_root"])
        cls.rows = {(r["group"], r["patient"], r["eye"]): r for r in manifest["eyes"]}

    def test_reviewed_oct_frame_is_specific_to_one_acquisition(self):
        series = Path("BZK260824/3_UseableData/眼底/patient_231/OCT/20260413_163946_右眼_12.00mm_辐射扫描")
        frames = {i: Path(f"OCT_f{i:04d}.png") for i in (0, 7, 9, 17)}
        self.assertEqual(representative_frame(series, frames, 17), 7)
        other = series.with_name("20260413_163947_右眼_12.00mm_辐射扫描")
        self.assertEqual(representative_frame(other, frames, 17), 9)
        self.assertEqual(representative_frame(other, frames, 16), 7)
        del frames[7]
        with self.assertRaisesRegex(ValueError, "OCT_f0007"):
            representative_frame(series, frames, 17)

    def test_patient_identity_targets_and_eye_count(self):
        self.assertEqual(len(self.tasks), 256)
        self.assertEqual(len(self.by_number), 256)
        self.assertEqual(len({(t["final_group"], t["final_patient_id"]) for t in self.tasks}), 256)
        self.assertEqual(Counter(tuple(t["eyes"]) for t in self.tasks), {("OD", "OS"): 242, ("OD",): 8, ("OS",): 6})
        self.assertEqual(len(self.merged), 21)
        self.assertEqual(Counter(len(t["diseases"]) for t in self.tasks), {1: 246, 2: 10})
        self.assertEqual(self.by_number["patient_154"]["final_group"], "眼底组")
        self.assertEqual(self.by_number["patient_239"]["final_group"], "青光眼组")
        for retired in ("patient_176", "patient_180", "patient_233", "patient_290", "patient_300"):
            self.assertNotIn(retired, self.by_number)
        for task in self.merged:
            key = task["final_group"], task["final_patient_id"]
            self.assertEqual(task["patient_id"], key[1])
            self.assertEqual(task["disease"], "，".join(task["diseases"]))
            for side in task["eyes"]:
                self.assertEqual(task["diseases"], self.rows[(*key, side)]["labels"])
            self.assertEqual(len(task["sources"]), 2)
            for source in task["sources"]:
                self.assertIn(source["id"], self.excluded)
                self.assertNotEqual(task["id"], source["id"])
        self.assertEqual(self.by_number["patient_100"]["diseases"], ["BRVO", "青光眼"])
        crvo = self.by_number["patient_256"]
        self.assertEqual((crvo["number"], crvo["diseases"]), (298, ["CRVO"]))
        self.assertEqual(self.by_number["patient_016"]["diseases"], ["RVO", "星状玻璃体变性"])

    def test_source_images_keep_their_eye_frame_and_quality_key(self):
        batch = json.loads((PROJECT / "data/BZK260824/eye_images.json").read_bytes())
        for task in self.merged:
            aliases = task["image_aliases"]
            for eye, reference in task["research_eyes"].items():
                images = {img["original_url"]: img for img in reference["images"]}
                self.assertEqual(len(images), len(reference["images"]))
                self.assertEqual(len(images), sum(len(task["eyes"][eye][s]["candidates"]) for s in ("top", "bottom")))
                for url, image in images.items():
                    path, (_, side, modality) = self.files[url.rsplit("/", 1)[1]]
                    self.assertEqual(side, eye)
                    self.assertIn(modality, ("CFP", "SLO", "OCT"))
                    self.assertEqual(path, (self.root / image["path"]).resolve(strict=True))
                for source in task["sources"]:
                    if eye not in source["eyes"]:
                        continue
                    root = Path(batch["image_root"]) if source["id"].startswith("BZK260824:") else self.root
                    for old in source["research_eyes"][eye]["images"]:
                        key = old["original_url"]
                        new = images[aliases.get(key, key)]
                        self.assertEqual((old["frame"], old["modality"]), (new["frame"], new["modality"]))
                        old_path = (root / old["path"]).resolve(strict=True)
                        new_path = (self.root / new["path"]).resolve(strict=True)
                        if old_path != new_path:
                            # The two reviewed CFP pairs are different JPEG encodings.
                            letter = "R" if eye == "OD" else "L"
                            name = f"20251030_142527_Non_myd_{letter}_001.jpg"
                            copy = f"BZK260824/3_UseableData/眼底/patient_290/CFP/patient_290_{name}"
                            if task["patient_id"] == "patient_027" and old_path == self.root / copy:
                                self.assertEqual(new["path"],
                                                 f"BeiZiKe260807/3_UseableData/眼底/patient_027/CFP/patient_027_{name}")
                                self.assertTrue(new["default"])
                                self.assertNotIn(key.rsplit("/", 1)[1], self.files)
                            else:
                                self.assertTrue(old_path.read_bytes() == new_path.read_bytes())

    def test_additional_roster_images_preserve_original_ids_defaults_and_quality(self):
        old, old_files, _ = read_catalog(PROJECT / "data/BZK260824")
        additions = Counter()
        for task in self.tasks:
            if task["id"] not in old:
                continue
            before = old[task["id"]]
            self.assertEqual(task["number"], before["number"])
            self.assertEqual(task["patient_id"], before["patient_id"])
            for side, reference in before["research_eyes"].items():
                current = task["research_eyes"][side]
                for name in ("top", "bottom"):
                    originals = [i for i in reference["images"] if i["position"] == name]
                    images = [i for i in current["images"] if i["position"] == name]
                    self.assertEqual([i["original_url"] for i in images[:len(originals)]],
                                     [i["original_url"] for i in originals])
                    self.assertEqual(current[name + "_path"], reference[name + "_path"])
                    self.assertEqual(current["bottom_frame"], reference["bottom_frame"])
                    for image in originals:
                        key = image["original_url"].rsplit("/", 1)[1]
                        self.assertEqual(self.files[key], old_files[key])
                    for image in images[len(originals):]:
                        additions[task["patient_id"]] += 1
                        key = image["original_url"].rsplit("/", 1)[1]
                        self.assertEqual(self.files[key][0], (self.root / image["path"]).resolve(strict=True))
                        self.assertFalse(image["default"])
                        self.assertNotIn("OCTA", image["modality"])
        self.assertEqual(dict(additions), {"patient_175": 3, "patient_181": 8, "patient_193": 1,
                                           "patient_201": 4, "patient_240": 11, "patient_296": 2,
                                           "patient_299": 4})
        # A byte-identical CFP in the roster must not duplicate or replace this SLO.
        task = self.by_number["patient_271"]
        self.assertEqual(task["research_eyes"], old[task["id"]]["research_eyes"])

    def test_split_eye_and_duplicate_source_defaults(self):
        task = self.by_number["patient_137"]
        self.assertEqual(task["number"], 259)
        self.assertEqual([len(task["eyes"]["OD"][s]["candidates"]) for s in ("top", "bottom")], [4, 3])
        for name in ("top", "bottom"):
            self.assertIn("/patient_180/", task["research_eyes"]["OD"][name + "_path"])
            self.assertIn("/patient_137/", task["research_eyes"]["OS"][name + "_path"])

        task = self.by_number["patient_182"]
        for eye, photos in (("OD", 3), ("OS", 2)):
            self.assertEqual(len(task["eyes"][eye]["top"]["candidates"]), photos)
            oct_images = [img for img in task["research_eyes"][eye]["images"] if img["position"] == "bottom"]
            self.assertEqual(len(oct_images), 2)
            self.assertEqual({i["path"].split("/")[3] for i in oct_images}, {"patient_182", "patient_300"})
            self.assertIn("/patient_182/", task["research_eyes"][eye]["bottom_path"])
            # The two source tasks share one byte-identical photograph per eye.
            shared = []
            for source in task["sources"]:
                shared.append({task["image_aliases"].get(i["original_url"], i["original_url"])
                               for i in source["research_eyes"][eye]["images"] if i["position"] == "top"})
            self.assertEqual(len(shared[0] & shared[1]), 1)


if __name__ == "__main__":
    unittest.main()
