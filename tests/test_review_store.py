"""Regression checks for the physician review store; no batch images or server required."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from threading import Barrier

from starlette.exceptions import HTTPException

from review_app import init_db, read_review, validate_review, write_review


def answer(choice=None, note=""):
    return {"choice": choice, "note": note}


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

    def load(self):
        with closing(sqlite3.connect(self.database)) as db:
            return read_review(db, self.task)

    def save(self, answers, revision, complete=False):
        body = {"answers": answers, "revision": revision, "complete": complete}
        validate_review(body, self.task)
        return write_review(self.database, self.task, body)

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

    def test_other_requires_nonblank_text_to_complete_but_saves_partial_draft(self):
        for revision, note in enumerate(("", " \t　")):
            draft = {"OD": answer("positive"), "OS": answer("other", note)}
            self.save(draft, revision)
            self.assertEqual(self.load(), ("draft", revision + 1, draft))
            self.assert_rejected(draft, revision + 1, True, 422)

        complete = {"OD": answer("positive"), "OS": answer("other", "未见异常")}
        self.save(complete, 2, True)
        self.assertEqual(self.load(), ("done", 3, complete))
        self.save(complete, 3)
        self.assertEqual(self.load(), ("done", 3, complete))
        self.save({"OD": answer("negative"), "OS": answer("other", "黄斑前膜")}, 3)
        self.assertEqual(self.load()[:2], ("draft", 4))

    def test_single_visible_eye_and_choice_validation(self):
        del self.task["eyes"]["OS"]
        self.task["eyes"]["OD"]["top"] = {"missing": "缺少彩照或 SLO"}
        self.assertEqual(self.load(), ("new", 0, {"OD": answer()}))
        self.assert_rejected({"OD": answer("negative"), "OS": answer("positive")}, 0, True, 422)
        self.assert_rejected({}, 0, True, 422)
        self.assert_rejected({"OD": answer("无法判断")}, 0, True, 422)
        self.assert_rejected({"OD": answer("positive", "未见异常")}, 0, True, 422)

        complete = {"OD": answer("negative")}
        self.save(complete, 0, True)
        self.assertEqual(self.load(), ("done", 1, complete))

    def test_database_failure_rolls_back_and_same_revision_can_retry(self):
        draft = {"OD": answer("negative"), "OS": answer()}
        self.save(draft, 0)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("""CREATE TRIGGER fail_update AFTER UPDATE ON reviews
                          BEGIN SELECT RAISE(FAIL, 'simulated write failure'); END""")
        complete = {"OD": answer("negative"), "OS": answer("positive")}
        with self.assertRaisesRegex(sqlite3.DatabaseError, "simulated write failure"):
            self.save(complete, 1, True)
        self.assertEqual(self.load(), ("draft", 1, draft))
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("DROP TRIGGER fail_update")
        self.save(complete, 1, True)
        self.assertEqual(self.load(), ("done", 2, complete))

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
