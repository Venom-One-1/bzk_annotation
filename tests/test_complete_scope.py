"""Verify the approved final identities against the CSV, separate from the legacy batch fixture."""

import csv
import json
import io
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

from openpyxl import load_workbook
from playwright.sync_api import expect
from test_reader import ROOT, WorkstationBrowser


class CompleteScope(WorkstationBrowser):
    manifest_directory = ROOT / "data/complete"

    def download_rows(self, button):
        with self.page.expect_download() as event:
            button.click()
        book = load_workbook(io.BytesIO(event.value.path().read_bytes()), read_only=True)
        try:
            result = []
            for sheet in book:
                rows = iter(sheet.values)
                header = next(rows)
                result.append([dict(zip(header, values)) for values in rows])
            return result
        finally:
            book.close()

    def test_roster_images_history_and_both_exports(self):
        roster = Path("/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批数据需标注眼别级标签眼底组患者List/待医生标注眼别名单.csv")
        with roster.open(encoding="utf-8-sig", newline="") as stream:
            expected = {(r["数据集"], r["患者编号"], r["眼别代码"]) for r in csv.DictReader(stream)}
        old = "BZK260824:patient_239:DR"
        new = "完整范围:眼底组:patient_154:ERM"
        extra = {("青光眼组", "patient_154", side) for side in ("OD", "OS")}
        expected.update(extra)
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        expect(self.page.locator(".task-row")).to_have_count(len(tasks))
        cases = {}
        old_eyes = set()
        all_rows = set()
        for summary in tasks:
            data = self.api.get(self.url + "/api/tasks/" + summary["id"]).json()
            for eye, view in data["eyes"].items():
                key = data["final_group"], data["final_patient_id"], eye
                if data["id"].startswith("BZK260824:"):
                    old_eyes.add(key)
                all_rows.add((summary["id"], *key))
                for slot, allowed in (("top", {"CFP", "SLO"}), ("bottom", {"OCT"})):
                    items = view[slot]["candidates"]
                    self.assertIn(items[view[slot]["default_index"]]["modality"], allowed)
            if data["id"] in (old, new):
                cases[data["id"]] = data
        actual = {r[1:] for r in all_rows}
        self.assertEqual(actual, expected)
        self.assertEqual((len(actual), len(actual - old_eyes), len(old_eyes - extra)), (498, 288, 208))

        # Seed a pre-expansion draft under its original primary key.
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(annotator,task_id,revision,status,answers) VALUES(?,?,7,'draft',?)",
                       (self.username, old, json.dumps({side: {"choice": "positive"} for side in ("OD", "OS")})))
        self.visit("patient_239")
        expect(self.page.locator("#final-identity")).to_contain_text("青光眼组/patient_154")
        expect(self.page.locator("#task-status")).to_have_text("标注中")
        for side in ("OD", "OS"):
            expect(self.eye(side).get_by_role("button", name="DR阳性")).to_have_attribute("aria-pressed", "true")
        raw = json.loads((ROOT / "data/BZK260824/eye_images.json").read_bytes())
        legacy = {e["eye"]: e for e in raw["eyes"] if e["task_id"] == old}
        result = self.api.get(self.url + "/api/research").json()["rows"]
        for row in (r for r in result if r["task_id"] in cases):
            for slot in ("top", "bottom"):
                if row["task_id"] == old:
                    self.check_image(row["eye"], slot)
                    ref = legacy[row["eye"]][slot]
                    self.assertEqual(row[slot + "_path"], ref["candidates"][ref["default_index"]]["path"])
                else:
                    self.assertIn("BeiZiKe260807/3_UseableData/眼底/patient_154/", row[slot + "_path"])
        self.page.locator("#complete-task").click()
        self.open_named_page("/?patient=patient_154")
        expect(self.page.locator("#patient-id")).to_have_text("眼底组/patient_154")
        expect(self.page.locator("#task-status")).to_have_text("未标注")
        for side in ("OD", "OS"):
            for slot in ("top", "bottom"):
                self.check_image(side, slot)
            self.eye(side).get_by_role("button", name="ERM阴性").click()
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#count-completed")).to_have_text("2")
        done, images = self.download_rows(self.page.locator("#export-reviewed"))
        for rows in (done, images):
            self.assertEqual({(r["任务标识"], r["最终组别"], r["最终患者编号"], r["眼别"]) for r in rows},
                             {r for r in all_rows if r[0] in cases})
        self.assertEqual({(r["任务标识"], r["医生结论"]) for r in done}, {(old, "DR阳性"), (new, "ERM阴性")})
        for task, label in ((old, "DR阳性"), (new, "ERM阴性")):
            self.open_named_page("/?" + urlencode({"mode": "research", "task": task}))
            for side in ("OD", "OS"):
                expect(self.eye(side).locator(".review-conclusion")).to_have_text(label)
                for slot in ("top", "bottom"):
                    self.check_image(side, slot)
        self.open_named_page("/research")
        expect(self.page.locator("#result-count")).to_contain_text("共 498 眼")
        main, images = self.download_rows(self.page.locator("#export-results"))
        for rows in (main, images):
            self.assertEqual({(r["任务标识"], r["最终组别"], r["最终患者编号"], r["眼别"]) for r in rows}, all_rows)
        self.assertEqual(len(main), len(all_rows))
        self.open_named_page("/research?status=done")
        filtered, _ = self.download_rows(self.page.locator("#export-results"))
        self.assertEqual(filtered, done)
        # A retired batch number must never silently open a different final patient.
        self.open_named_page("/?patient=patient_177")
        expect(self.page.locator("#detail-empty")).to_contain_text("已移出")
        self.visit("眼底组/patient_010")
        expect(self.eye("OD")).to_have_count(0)
        expect(self.eye("OS")).to_be_visible()
        second = "完整范围:眼底组:patient_074:DR"
        self.page.locator(f'.task-row[data-task="{second}"]').click()
        expect(self.page.locator("#target-disease")).to_have_text("DR")
        self.page.reload()
        expect(self.page.locator("#target-disease")).to_have_text("DR")
        expect(self.page.locator("#patient-id")).to_have_text("眼底组/patient_074")
