"""Projection and save rules for consolidated tasks, using only a temporary database."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from starlette.exceptions import HTTPException

from review_answers import iter_scoped_reviews
from review_app import PROJECT, init_db, read_catalog, read_review, validate_review, write_review
from research_results import eye_conclusion, image_quality_results, read_scoped_reviews


def multi(choices=None, choice=None, tags=()):
    return {"choice": choice, "choices": choices or {}, "disease_tags": list(tags), "image_quality": {}}


class PatientReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog, _, _ = read_catalog(PROJECT / "data/complete")
        cls.tasks = {t["patient_id"]: t for t in cls.catalog.values() if "sources" in t}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "reviews.sqlite3"
        init_db(self.path)
        self.task = self.tasks["patient_016"]

    def seed(self, number, answers, status="done", user="甲", at=None):
        old = next(s for s in self.task["sources"] if s["number"] == number)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO reviews(annotator,task_id,status,revision,answers,updated_at)
                          VALUES(?,?,?,5,?,COALESCE(?,CURRENT_TIMESTAMP))""",
                       (user, old["id"], status, json.dumps(answers), at))

    def load(self, user="甲"):
        with closing(sqlite3.connect(self.path)) as db:
            status, revision, answers, _ = read_review(db, self.task, user)
            state = read_scoped_reviews(db, self.catalog, user)
            if self.task["id"] in state:
                self.assertEqual(state[self.task["id"]], (status, answers))
        return status, revision, answers

    def save(self, answers, revision=0, complete=False):
        body = {"answers": answers, "revision": revision, "complete": complete}
        validate_review(body, self.task)
        return write_review(self.path, self.task, body, "甲")

    def test_polarities_require_a_known_target_and_all_targets_for_completion(self):
        before = self.load()
        for invalid in (multi({"RVO": "positive"}, "normal"), multi({"RVO": "normal"}),
                        multi({"DR": "positive"}), multi(choice="positive"), multi(choice="normal", tags=["ERM"]),
                        {"choice": None, "disease_tags": []}):
            with self.assertRaises(HTTPException) as error:
                self.save({"OD": invalid, "OS": multi(choice="normal")})
            self.assertEqual(error.exception.status_code, 422)
        self.assertEqual(before, self.load())
        answers = {"OD": multi({"星状玻璃体变性": "negative"}, tags=["ERM"]), "OS": multi(choice="indeterminate")}
        draft = self.save(answers)
        self.assertEqual((draft["revision"], draft["status"]), (1, "draft"))
        with self.assertRaises(HTTPException) as error:
            self.save(answers, 1, complete=True)
        self.assertEqual(error.exception.status_code, 422)
        answers["OD"]["choices"]["RVO"] = "positive"
        done = self.save(answers, 1, complete=True)
        self.assertEqual((done["revision"], done["status"]), (2, "done"))
        self.assertGreater(done["updated_at"], draft["updated_at"])
        with self.assertRaises(HTTPException) as error:
            self.save(answers, 1)
        self.assertEqual(error.exception.status_code, 409)
        answer = self.load()[2]["OD"]
        self.assertEqual(eye_conclusion(self.task, answer, "RVO", "positive"), "RVO阳性, 星状玻璃体变性阴性")
        self.assertIsNone(eye_conclusion(self.task, answer, "RVO", "negative"))

    def test_two_old_reviews_combine_only_for_their_author(self):
        self.seed(151, {"OD": {"choice": "positive", "disease_tags": ["ERM"]}, "OS": {"choice": "normal"}})
        self.seed(152, {"OD": {"choice": "positive"}, "OS": {"choice": "normal"}}, user="乙")
        status, _, answers = self.load()
        self.assertEqual(status, "draft")
        self.assertEqual(answers["OD"]["choices"], {"RVO": "positive"})
        self.seed(152, {"OD": {"choice": "negative", "disease_tags": ["ERM", "RAM"]}, "OS": {"choice": "normal"}})
        status, _, answers = self.load()
        self.assertEqual(status, "done")
        self.assertEqual(answers["OD"]["choices"], {"RVO": "positive", "星状玻璃体变性": "negative"})
        self.assertEqual(answers["OD"]["disease_tags"], ["ERM", "RAM"])
        self.assertEqual(answers["OS"]["choice"], "normal")
        self.assertEqual(answers["OS"]["choices"], {})
        self.assertEqual(self.load("乙")[0], "draft")
        self.assertEqual(self.load("丙")[0], "new")

    def test_merged_time_uses_latest_valid_source_until_patient_is_saved(self):
        def review_time():
            with closing(sqlite3.connect(self.path)) as db:
                records = {key: stamp for key, _, _, stamp in iter_scoped_reviews(db, self.catalog, "甲")}
                self.assertEqual(records[self.task["id"]], read_review(db, self.task, "甲")[3])
                return records[self.task["id"]]

        older, latest = "2026-01-01 09:00:00", "2026-01-01 10:00:00"
        answers = {"OD": {"choice": "negative"}, "OS": {"choice": "normal"}}
        self.seed(151, answers, at=older)
        self.seed(152, answers, at=latest, user="乙")
        self.assertEqual(review_time(), older + ".000000")
        self.seed(152, answers, at=latest)
        self.assertEqual(review_time(), latest + ".000000")
        edited = self.load()[2]
        edited["OD"]["choices"]["RVO"] = "positive"
        saved = self.save(edited)
        self.assertEqual(review_time(), saved["updated_at"])

        self.task = self.tasks["patient_137"]
        self.seed(6, {"OS": {"choice": "positive"}}, at=latest)  # Only OD is eligible in source 6.
        self.seed(259, {"OS": {"choice": "normal"}}, at=older)
        self.assertEqual(review_time(), older + ".000000")

        self.task = self.tasks["patient_256"]
        self.seed(82, {"OD": {"choice": "negative"}}, at=latest)  # Retired RVO source.
        self.seed(298, answers, at=older)
        self.assertEqual(review_time(), older + ".000000")

    def test_split_eyes_quality_and_retired_source_are_preserved(self):
        self.task = self.tasks["patient_137"]
        od = next(s for s in self.task["sources"] if s["number"] == 6)
        url = od["research_eyes"]["OD"]["images"][0]["original_url"]
        self.seed(6, {"OD": {"choice": "positive", "image_quality": {url: True}}, "OS": {"choice": "negative"}})
        status, _, answers = self.load()
        self.assertEqual(status, "draft")
        self.assertIsNone(answers["OS"]["choice"])  # previously excluded eye is not an assessment
        self.assertTrue(answers["OD"]["image_quality"][self.task["image_aliases"][url]])
        answers["OS"]["choice"] = "normal"
        self.assertEqual(self.save(answers, complete=True)["status"], "done")
        self.assertEqual(self.load()[2]["OS"]["choice"], "normal")
        with closing(sqlite3.connect(self.path)) as db:
            rev, raw = db.execute("SELECT revision, answers FROM reviews WHERE task_id=?", (od["id"],)).fetchone()
        self.assertEqual(rev, 5)
        self.assertEqual(json.loads(raw)["OS"]["choice"], "negative")

    def test_patient_027_grades_survive_cfp_removal_and_subsequent_edits(self):
        self.task = self.tasks["patient_027"]
        old = next(t for t in self.task["sources"] if t["disease"] == "AMD")
        raw = {"OD": multi({"AMD": "positive", "PM-CNV": "negative"}, tags=["ERM"]),
               "OS": multi(choice="normal")}
        retained = {}
        for eye in raw:
            photos = old["eyes"][eye]["top"]["candidates"]
            kept = self.task["eyes"][eye]["top"]["candidates"][0]["original_url"]
            retained[eye] = kept
            copy, = [img["original_url"] for img in photos if img["original_url"] != kept]
            scan = self.task["eyes"][eye]["bottom"]["candidates"][0]["original_url"]
            raw[eye]["image_quality"] = {copy: eye == "OD", scan: True}
            if eye == "OS":
                raw[eye]["image_quality"][kept] = False
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO reviews(annotator,task_id,status,revision,answers) VALUES(?,?,'done',5,?)",
                       ("甲", self.task["id"], json.dumps(raw)))

        status, revision, answers = self.load()
        self.assertEqual((status, revision), ("done", 5))
        for eye, answer in answers.items():
            scan = self.task["eyes"][eye]["bottom"]["candidates"][0]["original_url"]
            self.assertEqual(answer["image_quality"], {retained[eye]: eye == "OD", scan: True})
        saved = self.save(answers, 5, complete=True)
        self.assertEqual((saved["revision"], saved["status"]), (5, "done"))
        answers["OD"]["image_quality"][retained["OD"]] = False
        self.save(answers, 5)
        self.save(self.load()[2], 6, complete=True)
        status, _, updated = self.load()
        self.assertEqual(status, "done")
        self.assertFalse(updated["OD"]["image_quality"][retained["OD"]])
        self.assertEqual(updated["OD"]["choices"], raw["OD"]["choices"])
        self.assertEqual(updated["OD"]["disease_tags"], ["ERM"])
        with closing(sqlite3.connect(self.path)) as db:
            saved = json.loads(db.execute("SELECT answers FROM reviews").fetchone()[0])
        self.assertEqual(saved["OD"]["archived_image_quality"], raw["OD"]["image_quality"])
        self.assertEqual(saved["OS"], raw["OS"])

    def test_patient_231_previous_frame_grade_is_archived_only_on_edit(self):
        self.task = self.catalog["BZK260824:patient_231:DR"]
        old_path = "眼底/patient_231/OCT/20260413_163946_右眼_12.00mm_辐射扫描/OCT_f0009.png"
        old = "/api/images/" + hashlib.sha256(old_path.encode()).hexdigest()
        current = self.task["eyes"]["OD"]["bottom"]["candidates"][0]["original_url"]
        photo = self.task["eyes"]["OD"]["top"]["candidates"][0]["original_url"]
        reference = self.task["research_eyes"]["OD"]
        for status, poor in (("done", True), ("draft", False)):
            with self.subTest(status=status, poor=poor):
                raw = {"OD": {"choice": "positive", "disease_tags": ["ERM"], "image_quality": {old: poor, photo: True}},
                       "OS": {"choice": "normal", "disease_tags": []}}
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute("INSERT OR REPLACE INTO reviews(annotator,task_id,status,revision,answers) VALUES(?,?,?,5,?)",
                               ("甲", self.task["id"], status, json.dumps(raw)))
                state, revision, answers = self.load()
                self.assertEqual((state, revision), (status, 5))
                self.assertEqual(answers["OD"]["choice"], "positive")
                self.assertEqual(answers["OD"]["disease_tags"], ["ERM"])
                quality = answers["OD"]["image_quality"]
                self.assertEqual(quality, {photo: True})
                self.assertEqual(image_quality_results(reference, quality)["bottom_quality"], "未记录")
                self.assertEqual(self.save(answers, 5, complete=status == "done")["revision"], 5)
                quality[current] = not poor
                self.save(answers, 5, complete=True)
                self.assertEqual(self.load()[2]["OD"]["image_quality"], {photo: True, current: not poor})
                with closing(sqlite3.connect(self.path)) as db:
                    stored = json.loads(db.execute("SELECT answers FROM reviews").fetchone()[0])
                self.assertEqual(stored["OD"]["archived_image_quality"][old], poor)
                self.assertEqual(stored["OS"], raw["OS"])

    def test_patient_027_conflicting_cfp_grades_require_review(self):
        self.task = self.tasks["patient_027"]
        old = next(t for t in self.task["sources"] if t["disease"] == "AMD")
        photos = old["eyes"]["OD"]["top"]["candidates"]
        raw = {eye: multi(choice="normal") for eye in ("OD", "OS")}
        raw["OD"]["image_quality"] = {img["original_url"]: i == 0 for i, img in enumerate(photos)}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO reviews(annotator,task_id,status,revision,answers) VALUES(?,?,'done',5,?)",
                       ("甲", self.task["id"], json.dumps(raw)))
        status, _, answers = self.load()
        self.assertEqual(status, "draft")
        self.assertIn("质量标记冲突", answers["OD"].pop("merge_warnings")[0])
        self.assertEqual(answers["OD"]["image_quality"], {})
        kept = self.task["eyes"]["OD"]["top"]["candidates"][0]["original_url"]
        answers["OD"]["image_quality"][kept] = True
        self.save(answers, 5, complete=True)
        status, _, updated = self.load()
        self.assertEqual(status, "done")
        self.assertEqual(updated["OD"]["image_quality"], {kept: True})
        self.assertNotIn("merge_warnings", updated["OD"])

    def test_retired_rvo_never_answers_crvo(self):
        self.task = self.tasks["patient_256"]
        self.seed(82, {"OD": {"choice": "positive"}})
        status, _, answers = self.load()
        self.assertEqual(status, "new")
        self.assertIsNone(answers["OD"]["choice"])
        self.seed(298, {"OD": {"choice": "negative"}, "OS": {"choice": "normal"}})
        self.assertEqual(self.load()[0], "done")
        self.assertEqual(self.load()[2]["OD"]["choice"], "negative")

    def test_conflicting_duplicate_image_and_conclusion_require_review(self):
        self.task = self.tasks["patient_182"]
        urls = {}
        for s in self.task["sources"]:
            for img in s["research_eyes"]["OD"]["images"]:
                url = img["original_url"]
                urls.setdefault(self.task["image_aliases"].get(url, url), {})[s["number"]] = url
        key, shared = next((k, v) for k, v in urls.items() if len(v) == 2)
        for number, url in shared.items():
            self.seed(number, {"OD": {"choice": "positive" if number == 8 else "negative",
                                      "image_quality": {url: number == 8}}, "OS": {"choice": "normal"}})
        status, _, answers = self.load()
        self.assertEqual(status, "draft")
        self.assertIsNone(answers["OD"]["choice"])
        self.assertNotIn(key, answers["OD"]["image_quality"])
        self.assertEqual(len(answers["OD"].pop("merge_warnings")), 2)
        answers["OD"]["choice"] = "negative"
        answers["OD"]["image_quality"][key] = False
        self.save(answers)
        self.assertIn("merge_warnings", self.load()[2]["OD"])
        self.save(answers, 1, complete=True)
        self.assertNotIn("merge_warnings", self.load()[2]["OD"])
        self.assertFalse(self.load()[2]["OD"]["image_quality"][key])

    def test_mixed_historical_normal_tag_does_not_hide_a_positive_target(self):
        self.seed(151, {"OD": {"choice": "positive", "disease_tags": ["No Abnormality"]}})
        answer = self.load()[2]["OD"]
        self.assertIsNone(answer["choice"])
        self.assertEqual(answer["choices"], {"RVO": "positive"})
        self.assertEqual(answer["disease_tags"], ["No Abnormality"])
