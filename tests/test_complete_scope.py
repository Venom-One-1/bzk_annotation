"""Verify the approved final identities against the CSV, separate from the legacy batch fixture."""

import csv
import json
import io
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from openpyxl import load_workbook
from playwright.sync_api import expect
from test_reader import ROOT, WorkstationBrowser


class CompleteScope(WorkstationBrowser):
    manifest_directory = ROOT / "data/complete"
    first_patient = "patient_001"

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

    def test_scrolled_list_stays_put_when_selecting_and_completing_tasks(self):
        page = self.page
        page.set_viewport_size({"width": 2048, "height": 983})
        queue = page.locator("#task-list")
        rows = queue.locator(".task-row")
        selected = queue.locator('[aria-current="true"] .row-number')
        top = queue.bounding_box()["y"]
        page.mouse.move(100, top + 100)
        page.mouse.wheel(0, round(rows.nth(122).bounding_box()["y"] - top) + 1)
        page.wait_for_function("document.getElementById('task-list').scrollTop > 0")

        def position():
            return queue.evaluate("""list => {
                const {x, y} = list.getBoundingClientRect();
                const first = document.elementFromPoint(x + 60, y + 1).closest('.task-row');
                return [list.scrollTop, first.querySelector('.row-number').textContent,
                        first.getBoundingClientRect().top - y];
            }""")

        start = position()
        self.assertEqual(start[1], "123")
        for number in (130, 136, 125, 132, 129, 130, 136, 125):
            # Use mouse coordinates so Playwright does not scroll the target into view.
            box = rows.nth(number - 1).bounding_box()
            page.mouse.click(100, box["y"] + box["height"] / 2)
            expect(selected).to_have_text(str(number))
            self.assertEqual(position(), start)

        for number in (126, 127, 128):
            for button in page.get_by_role("button", name="未见异常", exact=True).all():
                button.click()
            expect(page.locator("#save-state")).to_have_text("草稿已保存")
            self.assertEqual(position(), start)
            page.locator("#complete-task").click()
            expect(selected).to_have_text(str(number))
            self.assertEqual(position(), start)

        # Click the exposed part of the final visible row, then navigate beyond it.
        edge = rows.nth(138).bounding_box()
        page.set_viewport_size({"width": 2048, "height": round(edge["y"] + edge["height"] / 2)})
        before_click = position()
        page.mouse.click(100, edge["y"] + 5)
        expect(selected).to_have_text("139")
        self.assertEqual(position(), before_click)
        for button in page.get_by_role("button", name="未见异常", exact=True).all():
            button.click()
        page.locator("#complete-task").click()
        expect(selected).to_have_text("140")
        expect(rows.nth(139)).to_be_in_viewport(ratio=1)
        after_review = position()
        page.locator("#prev-task").click()
        expect(selected).to_have_text("139")
        page.locator("#next-task").click()
        expect(selected).to_have_text("140")
        self.assertEqual(position(), after_review)

    def test_patient_order_across_batches_and_filtered_navigation(self):
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        ordered = sorted(tasks, key=lambda task: (int(task["patient_id"].rsplit("_", 1)[1]), task["number"]))
        rows = self.page.locator(".task-row")
        numbers = rows.locator(".row-number")
        expected_numbers = [str(position) for position in range(1, len(ordered) + 1)]
        expect(numbers).to_have_text(expected_numbers)
        self.assertEqual(rows.evaluate_all("rows => rows.map(row => row.dataset.task)"),
                         [task["id"] for task in ordered])
        positions = {task["number"]: str(position) for position, task in enumerate(ordered, start=1)}

        current = self.page.locator("#task-number")
        self.page.get_by_text("patient_256 · RVO", exact=True).click()
        expect(current).to_have_text("82")
        self.page.locator("#next-task").click()
        expect(current).to_have_text("298")
        expect(self.page.locator("#target-disease")).to_have_text("CRVO")
        for button in self.page.get_by_role("button", name="未见异常", exact=True).all():
            button.click()
        self.page.locator("#next-task").click()
        expect(current).to_have_text("83")
        expect(self.page.locator("#patient-id")).to_have_text("patient_257")
        self.page.get_by_role("button", name="未见异常", exact=True).first.click()
        self.page.locator("#prev-task").click()
        expect(current).to_have_text("298")

        self.page.locator("#status-filter").select_option(label="标注中")
        expect(numbers).to_have_text([positions[298], positions[83]])
        self.page.locator("#complete-task").click()
        expect(current).to_have_text("83")
        expect(numbers).to_have_text([positions[83]])
        self.page.locator("#status-filter").select_option(label="全部状态")
        expect(numbers).to_have_text(expected_numbers)

    def test_patient_177_switch_normal_and_indeterminate_per_eye(self):
        self.page.locator(".task-row").get_by_text("patient_177", exact=True).click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_177")

        right, left = self.eye("OD"), self.eye("OS")
        normal = left.get_by_role("button", name="未见异常", exact=True)
        unable = right.get_by_role("button", name="无法判断", exact=True)
        selected = '.choice-label[aria-pressed="true"]'
        right.get_by_role("button", name="未见异常", exact=True).click()
        left.get_by_role("button", name="无法判断", exact=True).click()
        expect(right.locator(selected)).to_have_text(["未见异常"])
        expect(left.locator(selected)).to_have_text(["无法判断"])

        for button, text, border in (
            (normal, "rgb(0, 0, 0)", "rgb(0, 0, 0)"),
            (unable, "rgb(96, 57, 130)", "rgb(121, 86, 152)"),
        ):
            expect(button).to_be_enabled()
            expect(button).to_have_css("background-color", "rgb(255, 255, 255)")
            expect(button).to_have_css("color", text)
            expect(button).to_have_css("border-top-color", border)

        normal.click()
        expect(left.locator(selected)).to_have_text(["未见异常"])
        expect(right.locator(selected)).to_have_text(["未见异常"])
        unable.click()
        expect(right.locator(selected)).to_have_text(["无法判断"])
        expect(left.locator(selected)).to_have_text(["未见异常"])
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        self.page.reload()
        expect(self.page.locator("#patient-id")).to_have_text("patient_177")
        expect(right.locator(selected)).to_have_text(["无法判断"])
        expect(left.locator(selected)).to_have_text(["未见异常"])

    def test_short_patient_names_keep_multidisease_tasks_distinct(self):
        rows = self.page.locator(".task-row")
        labels = rows.locator(".row-patient")
        # The two 256 tasks use different raw patient_id formats but share a short number.
        for name in ("patient_089", "patient_256 · RVO", "patient_256 · CRVO"):
            expect(rows.get_by_text(name, exact=True)).to_have_count(1)
        expect(rows.get_by_text("patient_202", exact=True)).to_have_count(2)

        title = self.page.locator("#patient-id")
        target = self.page.locator("#target-disease")
        for number, disease, answer in [(217, "DR", "阳性"), (218, "星状玻璃体变性", "阴性")]:
            row = rows.filter(has=self.page.get_by_text("patient_088 · " + disease, exact=True))
            row.click()
            expect(self.page.locator("#task-number")).to_have_text(str(number))
            expect(title).to_have_text("patient_088")
            expect(target).to_have_text(disease)
            expect(self.page.locator("#final-identity")).to_be_hidden()
            task_id = "完整范围:眼底组:patient_088:" + disease
            self.assertEqual(parse_qs(urlsplit(self.page.url).query)["task"], [task_id])
            choice = self.eye("OD").get_by_role("button", name=disease + answer, exact=True)
            choice.click()
            expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
            self.page.reload()
            expect(row).to_have_attribute("aria-current", "true")
            expect(title).to_have_text("patient_088")
            expect(target).to_have_text(disease)
            expect(choice).to_have_attribute("aria-pressed", "true")

        self.page.locator("#prev-task").click()
        expect(target).to_have_text("DR")
        expect(self.eye("OD").get_by_role("button", name="DR阳性", exact=True)).to_have_attribute("aria-pressed", "true")
        self.eye("OS").get_by_role("button", name="未见异常", exact=True).click()
        self.page.locator("#complete-task").click()
        expect(target).to_have_text("星状玻璃体变性")
        expect(self.eye("OD").get_by_role("button", name="星状玻璃体变性阴性", exact=True)).to_have_attribute(
            "aria-pressed", "true")
        for status, disease in [("标注中", "星状玻璃体变性"), ("已标注", "DR")]:
            self.page.locator("#status-filter").select_option(label=status)
            expect(labels).to_have_text(["patient_088 · " + disease])
            expect(title).to_have_text("patient_088")
            expect(target).to_have_text(disease)

    def test_reviewed_export_keeps_full_list_numbers_and_labels(self):
        expected = self.task_list_fields()
        # Only one target of patient_088 is reviewed. Its label must still include the disease.
        labels = ["patient_088 · DR", "patient_176", "patient_177", "patient_178", "patient_179", "patient_180"]
        for count, label in enumerate(labels, 1):
            self.page.locator(".task-row").get_by_text(label, exact=True).click()
            expect(self.page.locator(".task-row[aria-current=true] .row-patient")).to_have_text(label)
            for button in self.page.get_by_role("button", name="未见异常", exact=True).all():
                button.click()
            self.page.locator("#complete-task").click()
            expect(self.page.locator("#count-completed")).to_have_text(str(count))

        self.page.locator("#status-filter").select_option(label="已标注")
        expect(self.page.locator(".row-patient")).to_have_text(labels)
        reviewed = self.download_rows(self.page.locator("#export-reviewed"))
        for rows in reviewed:
            fields = [(r["任务序号"], r["本批患者编号"]) for r in rows]
            self.assertEqual(fields, [expected[r["任务标识"]] for r in rows])
            self.assertEqual(list(dict.fromkeys(fields)), list(zip([80, 154, 155, 156, 157, 158], labels)))

        self.open_named_page("/research?status=done")
        expect(self.page.locator("#result-count")).to_contain_text("6 条任务")
        self.assertEqual(self.download_rows(self.page.locator("#export-results")), reviewed)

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
        list_fields = self.task_list_fields()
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
        expect(self.page.locator("#final-identity")).to_be_hidden()
        expect(self.page.locator(".task-row[aria-current=true] .row-patient")).to_have_text("patient_239")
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
        expect(self.page.locator("#patient-id")).to_have_text("patient_154")
        expect(self.page.locator(".task-row[aria-current=true] .row-patient")).to_have_text("patient_154")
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
            identity = cases[task]["final_group"] + "/patient_154"
            expect(self.page.locator(".task-heading")).to_contain_text(identity, use_inner_text=True)
            for side in ("OD", "OS"):
                expect(self.eye(side).locator(".review-conclusion")).to_have_text(label)
                for slot in ("top", "bottom"):
                    self.check_image(side, slot)
        self.open_named_page("/research")
        expect(self.page.locator("#result-count")).to_contain_text("共 498 眼")
        main, images = self.download_rows(self.page.locator("#export-results"))
        for rows in (main, images):
            self.assertEqual({(r["任务标识"], r["最终组别"], r["最终患者编号"], r["眼别"]) for r in rows}, all_rows)
            self.assertEqual([(r["任务序号"], r["本批患者编号"]) for r in rows],
                             [list_fields[r["任务标识"]] for r in rows])
            self.assertEqual(list(dict.fromkeys(r["任务序号"] for r in rows)), list(range(1, len(tasks) + 1)))
        self.assertEqual(len(main), len(all_rows))
        self.open_named_page("/research?status=done")
        expect(self.page.locator("#result-count")).to_have_text("共 4 眼 · 2 条任务")
        filtered, _ = self.download_rows(self.page.locator("#export-results"))
        self.assertEqual(filtered, done)
        # A retired batch number must never silently open a different final patient.
        self.open_named_page("/?patient=patient_177")
        expect(self.page.locator("#detail-empty")).to_contain_text("已移出")
        self.open_named_page("/?" + urlencode({"patient": "眼底组/patient_010"}))
        expect(self.page.locator("#patient-id")).to_have_text("patient_010")
        expect(self.eye("OD")).to_have_count(0)
        expect(self.eye("OS")).to_be_visible()
        second = "完整范围:眼底组:patient_074:DR"
        self.page.locator(f'.task-row[data-task="{second}"]').click()
        # Both patients have DR, so wait for the selected patient before reloading.
        expect(self.page.locator("#patient-id")).to_have_text("patient_074")
        expect(self.page.locator("#target-disease")).to_have_text("DR")
        self.page.reload()
        expect(self.page.locator("#target-disease")).to_have_text("DR")
        expect(self.page.locator("#patient-id")).to_have_text("patient_074")
