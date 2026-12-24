"""Initial drafts use synthetic answers and disposable databases only."""

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

from review_app import PROJECT, configure_reviews, init_db, read_catalog, read_review, write_review


class InitialDraftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog, _, _ = read_catalog(PROJECT / "data/complete")
        tasks = {t["patient_id"]: t for t in catalog.values()}
        cls.multi, cls.single = tasks["patient_016"], tasks["patient_260"]
        cls.catalog = {t["id"]: t for t in (cls.multi, cls.single)}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source.sqlite3"
        self.db = Path(temp.name) / "personal.sqlite3"
        init_db(self.source)
        with closing(sqlite3.connect(self.source)) as db, db:
            for task, choice in zip([*self.multi["sources"], self.single], ("positive", "negative", "normal")):
                answers = {}
                for eye, ref in task["research_eyes"].items():
                    grades = {im["original_url"]: (eye == "OS" and i == 1) for i, im in enumerate(ref["images"])}
                    answers[eye] = {"choice": choice, "disease_tags": ["ERM", "PED"] if choice == "positive" else [],
                                    "image_quality": grades}
                db.execute("INSERT INTO reviews VALUES ('xirong', ?, 22, 'done', ?, '2026-12-24 20:30:40')",
                           (task["id"], json.dumps(answers)))
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()

    def start(self, **overrides):
        env = dict(BZK_REVIEW_DB=str(self.db), BZK_INITIAL_REVIEWS=str(self.source),
                   BZK_INITIAL_REVIEWS_SHA256=self.digest)
        with patch.dict(os.environ, {**env, **overrides}, clear=True), patch("review_app.PROJECT", self.db.parent):
            state = SimpleNamespace(catalog=self.catalog)
            configure_reviews(state)
            return state.initialize_reviews

    def load(self, task, name="甲"):
        with closing(sqlite3.connect(self.db)) as db:
            return read_review(db, task, name)

    def test_merged_and_single_eye_results_are_personal_unconfirmed_drafts(self):
        enter = self.start()
        for name in ("甲", "乙"):
            enter(name)
            status, revision, answers, saved_at = self.load(self.multi, name)
            self.assertEqual((status, revision, saved_at), ("draft", 0, None))
            self.assertEqual(answers["OD"]["choices"], {"RVO": "positive", "星状玻璃体变性": "negative"})
            self.assertEqual(answers["OD"]["disease_tags"], ["ERM", "PED"])
            self.assertEqual(list(answers["OS"]["image_quality"].values()), [False, True])
            self.assertEqual(self.load(self.single, name)[2]["OD"]["choice"], "normal")
        result = write_review(self.db, self.multi, dict(answers=answers, revision=0, complete=True), "甲")
        self.assertEqual(result["status"], "done")
        self.assertTrue(result["updated_at"])
        cleared = self.load(self.single)[2]
        cleared["OD"]["choice"] = None
        write_review(self.db, self.single, dict(answers=cleared, revision=0, complete=False), "甲")
        self.start()("甲")
        self.assertEqual(self.load(self.multi)[:3], ("done", 1, answers))
        self.assertEqual(self.load(self.single)[:3], ("new", 1, cleared))
        self.assertEqual(self.load(self.multi, "乙")[:3], ("draft", 0, answers))
        self.assertEqual(self.load(self.single, "乙")[2]["OD"]["choice"], "normal")
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.digest)

    def test_simultaneous_first_visits_and_failed_insert(self):
        enter = self.start()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON reviews
                          WHEN (SELECT COUNT(*) FROM reviews) = 1
                          BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                enter("甲")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reviews").fetchone(), (0,))
            db.execute("DROP TRIGGER fail_second")
        barrier = Barrier(4)

        def visit(_):
            barrier.wait(timeout=10)
            enter("甲")

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(visit, range(4)))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(set(db.execute("SELECT task_id, status FROM reviews")),
                             {(key, "draft") for key in self.catalog})

    def test_rejects_writable_source_original_db_and_wrong_snapshot(self):
        alias = self.db.parent / "alias.sqlite3"
        alias.hardlink_to(self.source)
        for path in (self.source, alias, self.db.parent / ".local/reviews.sqlite3"):
            with self.assertRaisesRegex(ValueError, "独立数据库"):
                self.start(BZK_REVIEW_DB=str(path))
        with self.assertRaisesRegex(ValueError, "复核版"):
            self.start(BZK_INITIAL_REVIEWS_SHA256="0" * 64)
        self.assertFalse(self.db.exists())

    def test_missing_quality_incomplete_or_missing_task_fails_before_initialization(self):
        for sql in ("""UPDATE reviews SET answers='{"OD":{"choice":"normal"}}'""",
                    "UPDATE reviews SET status='draft'", "DELETE FROM reviews"):
            with closing(sqlite3.connect(self.source)) as db, db:
                db.execute(sql + " WHERE task_id=?", (self.single["id"],))
            with self.assertRaises(ValueError):
                self.start(BZK_INITIAL_REVIEWS_SHA256="")
            self.assertFalse(self.db.exists())
