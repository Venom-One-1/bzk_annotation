"""Regression checks for the physician review store; no batch images or server required."""

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from threading import Barrier

from starlette.exceptions import HTTPException

from research_results import (
    HISTORICAL_ANNOTATOR, default_sources, display_disease_tags, image_quality_results, read_scoped_reviews,
)
from review_app import display_disease, init_db, read_disease_vocabulary, read_review, validate_review, write_review


def answer(choice=None, tags=("", "", "")):
    return {"choice": choice, "note": "", "doctor_note": "", "selected_labels": [], "disease_tags": list(tags)}


class DiseaseDisplayTests(unittest.TestCase):
    def test_saved_legacy_keys_display_full_names_alongside_free_text(self):
        docs = Path(__file__).resolve().parents[1] / "docs"
        vocabulary = read_disease_vocabulary(docs / "concepts.linyan59.en.txt")
        self.assertNotIn("no_abnormality", vocabulary)
        self.assertEqual(display_disease_tags(vocabulary, ["no_abnormality"]), ["No Abnormality"])
        self.assertEqual(display_disease_tags(vocabulary, ["dr_stable_after_laser", "tigroid", "my Free Text"]),
                         ["Diabetic Retinopathy Stable After Laser", "Tigroid Fundus", "my Free Text"])

    def test_current_batch_keeps_qualifiers_and_existing_prefix(self):
        cases = {"CNV": "PM-CNV", "无CNV": "无PM-CNV", "CNV：不确定": "PM-CNV：不确定",
                 "无PM-CNV": "无PM-CNV", "PM-CNV": "PM-CNV", "DR": "DR"}
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertEqual(display_disease("BZK260824", label), expected)
                self.assertEqual(display_disease("another-batch", label), label)


class ImageQualityResultsTests(unittest.TestCase):
    def test_second_oct_remains_default_when_octa_is_interleaved(self):
        def slot(modalities, default):
            candidates = [
                {"original_url": f"/images/{modality}-{i}", "path": f"{modality}-{i}.png", "modality": modality,
                 "capture_date": None, "frame_index": 9 if modality == "OCT" else None}
                for i, modality in enumerate(modalities)
            ]
            return {"candidates": candidates, "default_index": default}

        slots = {"top": slot(["CFP"], 0), "bottom": slot(["OCTA", "OCT", "OCTA", "OCT"], 3)}
        reference = default_sources(slots, slots)
        # A review from the one-OCT interface recorded only the old default.
        row = image_quality_results(reference, {"/images/OCT-3": False})
        self.assertEqual(row["bottom_path"], "OCT-3.png")
        self.assertEqual(row["bottom_quality"], "过关")
        self.assertEqual(row["bottom_all_quality"], "1/2 未记录，2/2 过关")
        self.assertEqual([(im["path"], im["ordinal"], im["is_default"], im["quality"]) for im in row["images"]], [
            ("CFP-0.png", "1/1", "是", "未记录"),
            ("OCT-1.png", "1/2", "否", "未记录"),
            ("OCT-3.png", "2/2", "是", "过关"),
        ])


class ReviewStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = Path(temp.name) / "reviews.sqlite3"
        init_db(self.database)
        self.task = {
            "id": "example",
            "eyes": {
                "OD": {"label": "DR", "note": "初标备注"},
                "OS": {"label": "未见异常", "note": ""},
            },
        }
        self.empty = {"OD": answer(), "OS": answer()}

    def load(self, annotator="医生甲"):
        with closing(sqlite3.connect(self.database)) as db:
            status, revision, answers, _ = read_review(db, self.task, annotator)
            return status, revision, answers

    def save(self, answers, revision, complete=False, annotator="医生甲"):
        body = {"answers": answers, "revision": revision, "complete": complete}
        validate_review(body, self.task)
        return write_review(self.database, self.task, body, annotator)

    def assert_rejected(self, answers, revision, complete, code):
        before = self.load()
        with self.assertRaises(HTTPException) as raised:
            self.save(answers, revision, complete)
        self.assertEqual(raised.exception.status_code, code)
        self.assertEqual(self.load(), before)

    def test_reference_is_separate_and_empty_draft_resets_status(self):
        original = deepcopy(self.task["eyes"])
        self.assertEqual(self.load(), ("new", 0, self.empty))
        self.save(self.empty, 0)
        self.assertEqual(self.load(), ("new", 0, self.empty))

        draft = {"OD": answer("negative"), "OS": answer()}
        self.save(draft, 0)
        self.assertEqual(self.load(), ("draft", 1, draft))
        self.assert_rejected(draft, 1, True, 422)
        self.save(self.empty, 1)
        self.assertEqual(self.load(), ("new", 2, self.empty))
        self.assertEqual(self.task["eyes"], original)

    def test_blank_choice_can_complete_only_with_disease_in_same_eye(self):
        draft = {"OD": answer("positive"), "OS": answer(tags=("  ", "　", "\ufeff"))}
        self.save(draft, 0)
        self.assert_rejected(draft, 1, True, 422)
        # No vocabulary selection is required to save a name in the last slot.
        draft["OS"]["disease_tags"][2] = "词表外病种"
        self.save(draft, 1, True)
        self.assertEqual(self.load(), ("done", 2, draft))
        draft["OS"]["disease_tags"][2] = ""
        self.assert_rejected(draft, 2, True, 422)
        self.save(draft, 2)
        self.assertEqual(self.load(), ("draft", 3, draft))

    def test_normal_choice_is_exclusive_and_can_be_cleared(self):
        normal = {"OD": answer("normal"), "OS": answer("negative")}
        self.save(normal, 0, True)
        self.assertEqual(self.load(), ("done", 1, normal))
        self.assert_rejected({**normal, "OD": answer("normal", tags=("", "词表外", ""))}, 1, False, 422)
        for tag in ("no_abnormality", "No  Abnormality ", "未见异常"):
            with self.subTest(tag=tag):
                self.assert_rejected({**normal, "OD": answer(tags=(tag, "", ""))}, 1, False, 422)
        cleared = {**normal, "OD": answer()}
        self.save(cleared, 1)
        self.assertEqual(self.load(), ("draft", 2, cleared))
        self.assert_rejected(cleared, 2, True, 422)

    def test_legacy_normal_and_mixed_findings_remain_recoverable(self):
        lone = answer(tags=("", "no_abnormality", ""))
        mixed = answer("negative", tags=("no_abnormality", "手输疾病", ""))
        old = {"OD": lone, "OS": mixed}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO reviews(annotator,task_id,revision,status,answers) VALUES (?,?,?,?,?)",
                       ("医生甲", self.task["id"], 1, "draft", json.dumps(old)))
        projected = {"OD": answer("normal"), "OS": mixed}
        self.assertEqual(self.load(), ("draft", 1, projected))
        self.assert_rejected(projected, 1, True, 422)
        # A draft can retain a mixed finding while editing the fellow eye.
        self.save({**projected, "OD": answer("positive")}, 1)
        self.assertEqual(self.load()[2]["OS"], mixed)
        remaining = {"OD": answer("positive"), "OS": answer(tags=("no_abnormality", "", ""))}
        self.save(remaining, 2)
        self.assertIsNone(self.load()[2]["OS"]["choice"])
        self.assertTrue(self.load()[2]["OS"]["unresolved_normal_tag"])
        self.assert_rejected(remaining, 3, True, 422)
        resolved = {"OD": answer("positive"), "OS": answer("negative", tags=("手输疾病", "", ""))}
        self.save(resolved, 3, True)
        self.assertEqual(self.load(), ("done", 4, resolved))

    def test_unmodified_legacy_normal_eye_preserves_original_payload(self):
        old = {"OD": answer(tags=("No Abnormality", "", "")), "OS": answer()}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO reviews(annotator,task_id,revision,status,answers) VALUES (?,?,?,?,?)",
                       ("医生甲", self.task["id"], 1, "draft", json.dumps(old)))
        modern_echo = {**answer("normal", []), "image_quality": {}}
        self.save({"OD": modern_echo, "OS": answer("positive")}, 1, True)
        with closing(sqlite3.connect(self.database)) as db:
            stored = json.loads(db.execute("SELECT answers FROM reviews").fetchone()[0])
        self.assertEqual(stored["OD"], old["OD"])

    def test_three_slots_survive_choice_changes_and_legacy_saves(self):
        draft = {"OD": answer(tags=("macular_epiretinal_membrane", "", "手输一")), "OS": answer("negative")}
        self.save(draft, 0)
        self.assertEqual(self.load(), ("draft", 1, draft))
        for revision, choice in enumerate(("negative", "positive", None), 1):
            self.save({"OD": {"choice": choice, "note": ""}, "OS": {"choice": "negative", "note": ""}}, revision)
            draft["OD"]["choice"] = choice
            self.assertEqual(self.load(), ("draft", revision + 1, draft))

    def test_tags_accept_any_length_but_require_single_line_strings(self):
        for tags in (None, {}, "甲",
                     ["", False, ""], ["", "a\nb", ""], ["", "a\rb", ""], ["", "a\u2028b", ""]):
            with self.subTest(tags=tags):
                self.assert_rejected({**self.empty, "OD": {"choice": None, "disease_tags": tags}}, 0, False, 422)
        self.assert_rejected({**self.empty, "OD": answer("other")}, 0, False, 422)

    def test_indeterminate_and_unlimited_tags_survive_save_and_conflict(self):
        five = ["macular_hole", "手输一", "手输二", "自填三", "自填四"]
        initial = {"OD": {**answer("negative", five), "image_quality": {}},
                   "OS": {**answer("indeterminate", []), "image_quality": {}}}
        self.save(initial, 0, True)
        self.assertEqual(self.load(), ("done", 1, initial))
        self.assert_rejected({**initial, "OS": answer("indeterminate", tags=["互斥"])}, 1, False, 422)
        # Tabs loaded before the upgrade can send a fresh revision with only three slots.
        self.assert_rejected({**initial, "OD": answer("negative", five[:3])}, 1, False, 409)
        self.assert_rejected({**initial, "OS": {"choice": None, "note": ""}}, 1, False, 409)
        self.assert_rejected({**initial, "OS": answer("positive")}, 1, False, 409)
        edited = deepcopy(initial)
        del edited["OD"]["disease_tags"][2]
        edited["OS"]["choice"] = None
        self.save(edited, 1)
        self.assertEqual(self.load(), ("draft", 2, edited))
        self.assert_rejected(edited, 2, True, 422)

    def test_quality_is_per_visible_image_and_cannot_complete_an_eye(self):
        self.task["eyes"]["OD"].update(
            top={"candidates": [{"original_url": "photo"}, {"original_url": "slo"}], "default_index": 0},
            bottom={"candidates": [{"original_url": "octa", "modality": "OCTA"},
                                   {"original_url": "oct", "modality": "OCT"},
                                   {"original_url": "second-oct", "modality": "OCT"}], "default_index": 1},
        )
        self.task["eyes"]["OS"]["top"] = {"candidates": [{"original_url": "left"}], "default_index": 0}
        for bad in (None, [], {"left": True}, {"octa": True}, {"slo": 1}, {"slo": "true"}):
            with self.subTest(quality=bad):
                self.assert_rejected({**self.empty, "OD": {**answer(), "image_quality": bad}}, 0, False, 422)
        draft = {**self.empty, "OD": {**answer(), "image_quality": {"slo": True, "photo": False, "second-oct": False}}}
        self.save(draft, 0)
        self.assertEqual(self.load(), ("draft", 1, draft))
        self.assert_rejected(draft, 1, True, 422)
        self.assertEqual(self.load("医生乙"), ("new", 0, self.empty))
        reset = {**self.empty, "OD": {**answer(), "image_quality": {"slo": False}}}
        self.save(reset, 1)
        self.assertEqual(self.load()[0], "new")
        self.assertEqual(self.load()[2]["OD"]["image_quality"], {"slo": False, "photo": False, "second-oct": False})
        self.save({**self.empty, "OD": answer("indeterminate"), "OS": answer("positive")}, 2, True)
        self.assertEqual(self.load()[2]["OD"]["image_quality"], {"slo": False, "photo": False, "second-oct": False})
        self.assertNotIn("image_quality", self.load()[2]["OS"])

    def test_existing_review_and_history_survive_new_edits(self):
        old = {"OD": {"choice": "other", "note": "旧说明", "doctor_note": "旧备注", "selected_labels": ["旧标签"]},
               "OS": {"choice": "negative", "note": ""}}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES (?, ?, ?, ?, ?)",
                       ("医生甲", self.task["id"], 7, "done", json.dumps(old)))
        original = {"OD": {**answer(), **old["OD"]}, "OS": answer("negative")}
        self.assertEqual(self.load(), ("done", 7, original))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(json.loads(db.execute("SELECT answers FROM reviews").fetchone()[0]), old)

        # Old notes/labels do not satisfy a new blank choice. Modern clients can
        # submit only editable fields; stale echoes of historic fields are ignored.
        fresh = {"OD": {"choice": None, "disease_tags": ["", "", ""]}, "OS": {"choice": "negative", "disease_tags": ["", "", ""]}}
        self.assert_rejected(fresh, 7, True, 422)
        fresh["OD"].update(disease_tags=["", "手输名称", ""], doctor_note="", selected_labels=[])
        self.save(fresh, 7, True)
        updated = {"OD": {**answer(tags=("", "手输名称", "")), "doctor_note": "旧备注",
                          "selected_labels": ["旧标签"], "legacy_other": {"choice": "other", "note": "旧说明"}},
                   "OS": answer("negative")}
        self.assertEqual(self.load(), ("done", 8, updated))
        self.assert_rejected(old, 7, False, 409)
        self.assert_rejected(old, 8, False, 409)
        self.save(updated, 8, True)
        self.assertEqual(self.load(), ("done", 8, updated))

    def test_pending_legacy_draft_retains_old_fields_but_cannot_complete(self):
        self.task["eyes"]["OD"]["recommended_labels"] = ["原推荐"]
        draft = {"OD": {"choice": "other", "note": "旧说明", "doctor_note": "旧备注", "selected_labels": ["原推荐"]},
                 "OS": {"choice": "positive", "note": ""}}
        self.save(draft, 0)
        self.assertEqual(self.load()[2]["OD"], {**answer(), **draft["OD"]})
        self.assert_rejected(draft, 1, True, 422)
        # No edits to old fields can remove new slots. Omitted old notes are
        # also preserved by older clients which predate doctor_note.
        legacy = {"OD": {"choice": "positive", "note": ""}, "OS": draft["OS"]}
        self.save(legacy, 1, True)
        od = self.load()[2]["OD"]
        self.assertEqual(od["legacy_other"], {"choice": "other", "note": "旧说明"})
        self.assertEqual((od["doctor_note"], od["selected_labels"]), ("旧备注", ["原推荐"]))

    def test_invalid_legacy_labels_leave_storage_unchanged(self):
        self.task["eyes"]["OS"]["recommended_labels"] = ["左眼测试"]
        for value in (None, "右眼测试", ["左眼测试"], [""], ["  "], ["乙", "乙"], [{}]):
            with self.subTest(value=value):
                self.assert_rejected({**self.empty, "OD": {"choice": None, "note": "", "selected_labels": value}},
                                     0, False, 422)

    def test_old_draft_on_removed_eye_is_new_and_preserved_across_scoped_saves(self):
        del self.task["eyes"]["OS"]
        excluded = {"choice": "other", "note": "历史眼说明", "doctor_note": "历史自由文本",
                    "selected_labels": ["原推荐"], "disease_tags": ["旧病种", "", ""]}
        snapshot = {"OD": {"choice": None, "note": ""}, "OS": excluded}
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executemany("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES (?, ?, ?, ?, ?)",
                           [(name, task_id, 3, "draft", json.dumps(snapshot)) for name, task_id in
                            (("医生甲", self.task["id"]), ("医生乙", self.task["id"]), ("医生甲", "整例排除"))])
        visible = {"OD": answer()}
        self.assertEqual(self.load(), ("new", 3, visible))
        self.assertEqual(self.save(visible, 3), {"revision": 3, "status": "new", "updated_at": None})
        self.assert_rejected(snapshot, 3, False, 422)  # Stale tab still submits two eyes.
        self.assert_rejected(visible, 3, True, 422)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(read_scoped_reviews(db, {self.task["id"]: self.task}, "医生甲"),
                             {self.task["id"]: ("new", visible)})
            self.assertEqual(db.execute("SELECT DISTINCT answers FROM reviews").fetchall(), [(json.dumps(snapshot),)])

        active = {"OD": answer(tags=("", "新范围内填写", ""))}
        self.save(active, 3)
        self.assertEqual(self.load(), ("draft", 4, active))
        self.assert_rejected(visible, 3, False, 409)  # Older scoped tab cannot overwrite the new revision.
        self.save(active, 4, True)
        self.assertEqual(self.load(), ("done", 5, active))
        self.assertEqual(self.load("医生乙"), ("new", 3, visible))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(read_scoped_reviews(db, {self.task["id"]: self.task}, "医生甲"),
                             {self.task["id"]: ("done", active)})
            rows = db.execute("SELECT annotator, task_id, status, revision, answers FROM reviews").fetchall()
        self.assertEqual(len(rows), 3)
        for name, task_id, status, revision, raw in rows:
            if (name, task_id) == ("医生甲", self.task["id"]):
                self.assertEqual((status, revision, json.loads(raw)), ("done", 5, {**active, "OS": excluded}))
            else:
                self.assertEqual((status, revision, raw), ("draft", 3, json.dumps(snapshot)))

    def test_retained_left_eye_draft_requires_explicit_confirmation(self):
        previous = {"OD": answer("negative"), "OS": answer("positive")}
        self.save(previous, 0)
        del self.task["eyes"]["OD"]
        visible = {"OS": previous["OS"]}
        self.assertEqual(self.load(), ("draft", 1, visible))
        self.save(visible, 1, complete=True)
        self.assertEqual(self.load(), ("done", 2, visible))
        self.save({"OS": answer()}, 2)
        self.assertEqual(self.load(), ("new", 3, {"OS": answer()}))
        with closing(sqlite3.connect(self.database)) as db:
            saved = json.loads(db.execute("SELECT answers FROM reviews").fetchone()[0])
            self.assertEqual(saved, {"OD": previous["OD"], "OS": answer()})

    def test_single_visible_eye_and_choice_validation(self):
        del self.task["eyes"]["OS"]
        self.task["eyes"]["OD"]["top"] = {"missing": "缺少彩照或 SLO"}
        self.assertEqual(self.load(), ("new", 0, {"OD": answer()}))
        self.assert_rejected({"OD": answer("negative"), "OS": answer("positive")}, 0, True, 422)
        self.assert_rejected({}, 0, True, 422)
        self.assert_rejected({"OD": answer("无法判断")}, 0, True, 422)
        self.assert_rejected({"OD": answer()}, 0, True, 422)

        complete = {"OD": answer(tags=("", "手输名称", ""))}
        self.save(complete, 0, True)
        self.assertEqual(self.load(), ("done", 1, complete))

    def test_database_failure_rolls_back_and_same_revision_can_retry(self):
        draft = {"OD": answer("negative"), "OS": answer()}
        first = self.save(draft, 0)
        self.assertRegex(first["updated_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6}$")
        self.assertEqual(self.save(draft, 1), first)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("""CREATE TRIGGER fail_update AFTER UPDATE ON reviews
                          BEGIN SELECT RAISE(FAIL, 'simulated write failure'); END""")
        complete = {"OD": answer("negative"), "OS": answer("positive")}
        with self.assertRaisesRegex(sqlite3.DatabaseError, "simulated write failure"):
            self.save(complete, 1, True)
        self.assertEqual(self.load(), ("draft", 1, draft))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT updated_at FROM reviews").fetchone()[0], first["updated_at"])
            db.execute("DROP TRIGGER fail_update")
        saved = self.save(complete, 1, True)
        self.assertGreater(saved["updated_at"], first["updated_at"])
        self.assertEqual(self.save(complete, 2, True), saved)
        self.assertEqual(self.load(), ("done", 2, complete))

    def test_unnamed_records_are_migrated_exactly_once_even_with_two_workers(self):
        self.database = self.database.with_name("legacy.sqlite3")
        rows = [
            (self.task["id"], 3, "draft", '{"OD": {"choice":"other","note":"原说明"}}', "2026-10-02 04:21:38"),
            ("previous-task", 6, "done", '{"OS": {"choice":"negative","doctor_note":"记录二"}}', "2026-10-06 12:05:00"),
        ]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE reviews (
                task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL,
                answers TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.executemany("INSERT INTO reviews VALUES (?, ?, ?, ?, ?)", rows)

        start = Barrier(2)
        def migrate():
            start.wait(timeout=5)
            init_db(self.database)

        with ThreadPoolExecutor(max_workers=2) as workers:
            migrations = [workers.submit(migrate) for _ in range(2)]
            for job in migrations:
                job.result()
        self.assertEqual(self.load(), ("new", 0, self.empty))
        self.assertEqual(self.load("医生乙"), ("new", 0, self.empty))
        self.save({"OD": answer("positive"), "OS": answer("negative")}, 0, complete=True)
        init_db(self.database)
        with closing(sqlite3.connect(self.database)) as db:
            archived = db.execute("""SELECT task_id, revision, status, answers, updated_at
                                     FROM reviews WHERE annotator = ?""", (HISTORICAL_ANNOTATOR,)).fetchall()
            self.assertCountEqual(archived, rows)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews").fetchone(), (3,))
        self.assertEqual(self.load()[:2], ("done", 1))
        self.assertEqual(self.load("医生乙"), ("new", 0, self.empty))

    def test_simultaneous_reviewers_have_separate_revisions_and_answers(self):
        edits = {
            "医生甲": {"OD": answer("positive"), "OS": answer("negative")},
            "医生乙": {"OD": answer(tags=("独立草稿", "", "")), "OS": answer()},
        }
        start = Barrier(2)
        def submit(name):
            start.wait(timeout=5)
            self.save(edits[name], 0, complete=name == "医生甲", annotator=name)

        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(submit, edits))
        self.assertEqual(self.load("医生甲"), ("done", 1, edits["医生甲"]))
        self.assertEqual(self.load("医生乙"), ("draft", 1, edits["医生乙"]))
        self.assertEqual(self.load("新标注者"), ("new", 0, self.empty))

    def test_competing_windows_conflict_then_merge_after_reading_latest(self):
        edits = [{"OD": answer("positive"), "OS": answer()}, {"OD": answer(), "OS": answer("negative")}]
        start = Barrier(2)

        def submit(answers):
            start.wait(timeout=5)
            try:
                self.save(answers, 0)
                return 200
            except HTTPException as exc:
                return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(submit, edits))
        self.assertCountEqual(results, [200, 409])
        status, revision, saved = self.load()
        self.assertEqual((status, revision, saved), ("draft", 1, edits[results.index(200)]))
        merged = {"OD": edits[0]["OD"], "OS": edits[1]["OS"]}
        self.save(merged, revision, True)
        self.assertEqual(self.load(), ("done", 2, merged))


if __name__ == "__main__":
    unittest.main()
