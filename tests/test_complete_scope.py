"""Verify the approved final identities against the CSV, separate from the legacy batch fixture."""

import csv
import hashlib
import io
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

from openpyxl import load_workbook
from playwright.sync_api import expect
from test_reader import ROOT, WorkstationBrowser


class CompleteScope(WorkstationBrowser):
    manifest_directory = ROOT / "data/complete"
    first_patient = "patient_001"

    def expect_queue(self, patients, page=None):
        rows = (page or self.page).locator(".task-row")
        expect(rows.locator(".row-patient")).to_have_text(patients)
        expect(rows.locator(".row-number")).to_have_text([str(i) for i in range(1, len(patients) + 1)])

    def expect_task_number(self, number):
        selected = self.page.locator(".task-row[aria-current=true] .row-number")
        heading = self.page.locator(".task-kicker > span:has(#task-number)")
        if number is None:
            expect(selected).to_have_count(0)
            expect(heading).to_be_hidden()
        else:
            expect(selected).to_have_text(str(number))
            expect(heading).to_be_visible()
            expect(heading).to_have_text(f"任务 {number}")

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
        self.expect_task_number(1)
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

    def test_heading_tracks_filters_without_reselecting_patient(self):
        page = self.page
        self.eye("OD").get_by_role("button", name="未见异常", exact=True).click()
        expect(page.locator("#save-state")).to_have_text("草稿已保存")
        row = page.locator(".task-row").filter(has_text="patient_006")
        row.click()
        task = row.get_attribute("data-task")
        select = page.locator("#status-filter")
        expect(page.locator("#patient-id")).to_have_text("patient_006")
        self.expect_task_number(5)
        for label, number in (("未标注", 4), ("全部状态", 5)):
            select.select_option(label=label)
            self.expect_task_number(number)
            expect(page.locator("#patient-id")).to_have_text("patient_006")
        select.select_option(label="已标注")
        expect(page.locator("#detail-empty")).to_have_text("当前筛选下没有任务")
        self.expect_task_number(None)

        self.open_named_page("/?" + urlencode({"mode": "research", "task": task}))
        expect(page.locator("#readonly-label")).to_be_visible()
        expect(page.locator("#task-number")).to_be_visible()
        expect(page.locator("#task-number")).to_have_text("142")

    def test_patient_order_across_batches_and_filtered_navigation(self):
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        ordered = sorted(tasks, key=lambda task: (int(task["patient_id"].rsplit("_", 1)[1]), task["number"]))
        rows = self.page.locator(".task-row")
        numbers = rows.locator(".row-number")
        expected_numbers = [str(position) for position in range(1, len(ordered) + 1)]
        expect(numbers).to_have_text(expected_numbers)
        patients = rows.locator(".row-patient").all_text_contents()
        self.assertEqual(patients[:3], ["patient_001", "patient_003", "patient_004"])
        self.assertEqual(patients[-1], "patient_311")
        self.assertEqual(rows.evaluate_all("rows => rows.map(row => row.dataset.task)"),
                         [task["id"] for task in ordered])

        number = patients.index("patient_256") + 1
        self.page.get_by_text("patient_256", exact=True).click()
        for side in ("OD", "OS"):
            expect(self.eye(side).locator(".choice-label")).to_have_text(
                ["无法判断", "未见异常", "CRVO阳性", "CRVO阴性"])
        self.expect_task_number(number)
        expect(self.page.locator("#target-disease")).to_have_text("CRVO")
        for button in self.page.get_by_role("button", name="未见异常", exact=True).all():
            button.click()
        self.page.locator("#next-task").click()
        self.expect_task_number(number + 1)
        expect(self.page.locator("#patient-id")).to_have_text("patient_257")
        for button in self.page.get_by_role("button", name="未见异常", exact=True).all():
            button.click()
        self.page.locator("#prev-task").click()
        self.expect_task_number(number)

        self.page.locator("#status-filter").select_option(label="标注中")
        self.expect_queue(["patient_257", "patient_256"])
        self.expect_task_number(2)
        self.page.locator("#prev-task").click()
        self.expect_task_number(1)
        self.page.locator("#complete-task").click()
        self.expect_queue(["patient_256"])
        expect(self.page.locator("#patient-id")).to_have_text("patient_256")
        self.expect_task_number(1)
        self.page.locator("#status-filter").select_option(label="未标注")
        self.expect_queue([p for p in patients if p not in ("patient_256", "patient_257")])
        self.page.locator("#status-filter").select_option(label="全部状态")
        self.expect_queue(patients)

    def test_unannotated_rows_close_gaps_after_middle_and_first_draft(self):
        page = self.page
        patients = page.locator(".task-row .row-patient").all_text_contents()
        self.assertEqual(len(patients), 256)
        self.assertEqual(patients[:3], ["patient_001", "patient_003", "patient_004"])
        select = page.locator("#status-filter")
        select.select_option(label="未标注")
        self.expect_queue(patients)
        for patient in ("patient_003", "patient_001"):
            page.locator(".task-row").get_by_text(patient, exact=True).click()
            expect(page.locator("#patient-id")).to_have_text(patient)
            self.expect_task_number(patients.index(patient) + 1)
            self.eye("OD").get_by_role("button", name="未见异常", exact=True).click()
            expect(page.locator("#save-state")).to_have_text("草稿已保存")
            patients.remove(patient)
            self.expect_queue(patients)
            expect(page.locator("#patient-id")).to_have_text(patient)
            self.expect_task_number(None)
            expect(page.locator("#count-unannotated")).to_have_text(str(len(patients)))
        page.reload()
        expect(page.locator("#patient-id")).to_have_text("patient_001")
        select.select_option(label="未标注")
        self.expect_queue(patients)
        expect(page.locator("#patient-id")).to_have_text("patient_004")
        self.expect_task_number(1)

    def test_recent_drafts_and_reviews_follow_successful_saves(self):
        page = self.page
        select = page.locator("#status-filter")
        rows = page.locator(".task-row")
        current = page.locator("#patient-id")
        saved = page.locator("#save-state")
        complete = page.locator("#complete-task")
        newest_first = ["patient_003", "patient_004", "patient_001"]

        def save_normal(patient):
            rows.get_by_text(patient, exact=True).click()
            expect(current).to_have_text(patient)
            for button in page.get_by_role("button", name="未见异常", exact=True).all():
                button.click()
            expect(saved).to_have_text("草稿已保存")

        for patient in reversed(newest_first):
            save_normal(patient)
        select.select_option(label="标注中")
        self.expect_queue(newest_first)
        rows.last.click()
        expect(current).to_have_text("patient_001")
        self.expect_task_number(3)

        endpoint = "**/api/tasks/*/review"
        page.route(endpoint, lambda route: route.fulfill(status=503, body=""))
        self.eye("OD").get_by_role("button", name="无法判断").click()
        expect(saved).to_contain_text("保存失败")
        self.expect_queue(newest_first)
        self.expect_task_number(3)
        page.unroute(endpoint)
        page.get_by_role("button", name="重试保存").click()
        expect(saved).to_have_text("草稿已保存")
        updated = ["patient_001", "patient_003", "patient_004"]
        self.expect_queue(updated)
        self.expect_task_number(1)
        page.locator("#next-task").click()
        expect(current).to_have_text("patient_003")
        page.reload()
        expect(current).to_have_text("patient_003")
        select.select_option(label="标注中")
        self.expect_queue(updated)
        page.locator("#prev-task").click()
        expect(current).to_have_text("patient_001")

        complete.click()
        expect(current).to_have_text("patient_003")
        rows.last.click()
        expect(current).to_have_text("patient_004")
        complete.click()
        self.expect_queue(["patient_003"])
        expect(current).to_have_text("patient_004")
        self.expect_task_number(None)
        rows.first.click()
        expect(current).to_have_text("patient_003")
        self.expect_task_number(1)
        complete.click()
        expect(page.locator("#count-completed")).to_have_text("3")
        select.select_option(label="全部状态")
        save_normal("patient_005")
        select.select_option(label="已标注")
        self.expect_queue(newest_first)
        expect(current).to_have_text("patient_003")
        self.expect_task_number(1)
        rows.nth(1).click()
        self.expect_task_number(2)
        page.locator("#prev-task").click()
        self.expect_task_number(1)
        page.locator("#next-task").click()
        expect(current).to_have_text("patient_004")
        self.expect_task_number(2)
        self.expect_queue(newest_first)
        self.eye("OD").get_by_role("button", name="无法判断").click()
        expect(saved).to_have_text("草稿已保存")
        self.expect_queue(["patient_003", "patient_001"])
        self.expect_task_number(None)
        select.select_option(label="标注中")
        self.expect_queue(["patient_004", "patient_005"])
        self.expect_task_number(1)
        complete.click()
        expect(current).to_have_text("patient_005")
        select.select_option(label="已标注")
        reviewed = ["patient_004", "patient_003", "patient_001"]
        self.expect_queue(reviewed)
        page.reload()
        expect(current).to_have_text("patient_004")
        select.select_option(label="已标注")
        self.expect_queue(reviewed)
        results = self.download_rows(page.locator("#export-reviewed"))
        for sheet in results:
            self.assertEqual({row["任务序号"] for row in sheet if row["本批患者编号"] == "patient_004"}, {3})
        self.open_named_page("/research?status=done")
        expect(page.locator("#result-count")).to_contain_text("3 条任务")
        self.assertEqual(self.download_rows(page.locator("#export-results")), results)

    def test_time_order_is_personal_with_ties_and_missing_timestamps(self):
        fields = self.task_list_fields()
        patients = [patient for _, patient in fields.values()]
        tasks = list(fields)[:8]
        answers = json.dumps({side: {"choice": "normal"} for side in ("OD", "OS")})
        # Each user has four drafts and four completed reviews of the same patients.
        older, newer = "2026-01-01 09:00:00", "2026-01-01 10:00:00"
        with closing(sqlite3.connect(self.test_db)) as db, db:
            for user, times in ((self.username, ["", older, newer, newer]), ("医生乙", [older, newer, "", older])):
                db.executemany("""INSERT INTO reviews (annotator, task_id, revision, status, answers, updated_at)
                                  VALUES (?, ?, 1, ?, ?, ?)""",
                               [(user, task, "draft" if i < 4 else "done", answers, times[i % 4])
                                for i, task in enumerate(tasks)])
        self.page.reload()
        second = self.browser.new_page(ignore_https_errors=True)
        self.addCleanup(second.close)
        second.goto(self.url + "/")
        self.enter_username(second, "医生乙")
        for page, order in ((self.page, [3, 4, 2, 1]), (second, [2, 1, 4, 3])):
            expect(page.locator("#patient-id")).to_have_text(self.first_patient)
            page.locator("#status-filter").select_option(label="未标注")
            self.expect_queue(patients[8:], page)
            for offset, label in ((0, "标注中"), (4, "已标注")):
                page.locator("#status-filter").select_option(label=label)
                self.expect_queue([patients[n + offset - 1] for n in order], page)
        self.page.locator("#status-filter").select_option(label="标注中")
        self.page.locator(".task-row").get_by_text("patient_005", exact=True).click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_005")
        self.slot("OD", "top").locator(".candidate-select").select_option(index=1)
        self.expect_queue(["patient_004", "patient_005", "patient_003", "patient_001"])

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

    def test_patient_016_multi_target_draft_completion_and_exports(self):
        page = self.page
        row = page.locator(".task-row").filter(has=page.get_by_text("patient_016", exact=True))
        row.click()
        expect(row.locator(".row-number")).to_have_text("14")
        expect(page.locator("#patient-id")).to_have_text("patient_016")
        expect(page.locator("#target-disease")).to_have_text("RVO，星状玻璃体变性")
        expect(page.locator("#final-identity")).to_be_hidden()
        for side in ("OD", "OS"):
            expect(self.eye(side).locator(".choice-label")).to_have_text([
                "无法判断", "未见异常", "RVO阳性", "RVO阴性", "星状玻璃体变性阳性", "星状玻璃体变性阴性"])
            expect(self.eye(side).locator(".doctor-note-title")).to_have_text(
                "请确认除RVO，星状玻璃体变性以外的病种(如果有)")
            expect(self.eye(side).locator(".disease-tag")).to_have_count(1)

        complete = page.locator("#complete-task")
        saved = page.locator("#save-state")
        selected = '.choice-label[aria-pressed="true"]'
        right, left = self.eye("OD"), self.eye("OS")
        left.get_by_role("button", name="未见异常").click()
        right.get_by_role("button", name="星状玻璃体变性阴性").click()
        field = right.locator(".disease-tag")
        field.fill("补充病种")
        field.press("Enter")
        expect(right.locator(".disease-chip")).to_have_count(1)
        expect(complete).to_be_disabled()
        expect(saved).to_have_text("草稿已保存")
        page.reload()
        expect(row).to_have_attribute("aria-current", "true")
        expect(left.locator(selected)).to_have_text(["未见异常"])
        expect(right.locator(selected)).to_have_text(["星状玻璃体变性阴性"])
        expect(complete).to_be_disabled()

        # One target can change or be cleared independently of the other.
        right.get_by_role("button", name="RVO阴性").click()
        expect(right.locator(selected)).to_have_text(["RVO阴性", "星状玻璃体变性阴性"])
        expect(complete).to_be_enabled()
        right.get_by_role("button", name="RVO阳性").click()
        expect(right.locator(selected)).to_have_text(["RVO阳性", "星状玻璃体变性阴性"])
        right.get_by_role("button", name="RVO阳性").click()
        expect(complete).to_be_disabled()
        right.get_by_role("button", name="RVO阳性").click()
        expect(saved).to_have_text("草稿已保存")
        page.reload()
        expect(right.locator(selected)).to_have_text(["RVO阳性", "星状玻璃体变性阴性"])
        expect(left.locator(selected)).to_have_text(["未见异常"])
        complete.click()
        expect(page.locator("#patient-id")).to_have_text("patient_017")
        expect(page.locator(".task-row[aria-current=true] .row-number")).to_have_text("15")
        expect(page.locator("#count-completed")).to_have_text("1")

        reviewed = self.download_rows(page.locator("#export-reviewed"))
        main, images = reviewed
        conclusion = "RVO阳性, 星状玻璃体变性阴性"
        self.assertEqual([(r["眼别"], r["医生结论"], r["额外病种标签"]) for r in main],
                         [("OD", conclusion, "补充病种"), ("OS", "未见异常", None)])
        self.assertEqual({(r["任务序号"], r["本批患者编号"]) for r in main + images}, {(14, "patient_016")})
        self.assertEqual(len(images), len({(r["眼别"], r["影像路径"], r["原始帧号"]) for r in images}))

        self.open_named_page("/research?status=done")
        expect(page.locator("#result-count")).to_have_text("共 2 眼 · 1 条任务")
        self.assertEqual(self.download_rows(page.locator("#export-results")), reviewed)
        page.locator("#disease-filter").select_option("RVO")
        page.locator("#choice-filter").select_option("positive")
        expect(page.locator("#result-count")).to_have_text("共 1 眼 · 1 条任务")
        expect(page.locator(".conclusion")).to_have_text(conclusion)
        page.locator("#choice-filter").select_option("negative")
        expect(page.locator("#result-count")).to_have_text("共 0 眼 · 0 条任务")
        page.locator("#disease-filter").select_option("星状玻璃体变性")
        expect(page.locator("#result-count")).to_have_text("共 1 眼 · 1 条任务")
        page.locator(".task-review-link").click()
        expect(right.locator(".review-conclusion")).to_have_text(conclusion)
        expect(left.locator(".review-conclusion")).to_have_text("未见异常")

    def test_multi_target_exclusive_choice_clears_only_its_eye(self):
        self.visit("patient_088")
        right, left = self.eye("OD"), self.eye("OS")
        selected = '.choice-label[aria-pressed="true"]'
        quality = self.slot("OD", "top").locator(".quality-toggle")
        quality.click()
        left.get_by_role("button", name="DR阴性").click()
        left.get_by_role("button", name="星状玻璃体变性阳性").click()
        right.get_by_role("button", name="DR阳性").click()
        right.get_by_role("button", name="星状玻璃体变性阴性").click()
        field = right.locator(".disease-tag")
        field.fill("其他病种")
        field.press("Enter")
        right.get_by_role("button", name="无法判断").click()
        expect(right.locator(selected)).to_have_text(["无法判断"])
        expect(right.locator(".disease-chip")).to_have_count(0)
        expect(field).to_have_value("")
        expect(quality).to_have_attribute("aria-pressed", "true")
        right.get_by_role("button", name="未见异常").click()
        expect(right.locator(selected)).to_have_text(["未见异常"])
        right.get_by_role("button", name="星状玻璃体变性阳性").click()
        expect(right.locator(selected)).to_have_text(["星状玻璃体变性阳性"])
        expect(self.page.locator("#complete-task")).to_be_disabled()
        right.get_by_role("button", name="无法判断").click()
        field.focus()
        expect(right.locator(selected)).to_have_text(["无法判断"])
        field.fill("e")
        expect(right.locator(selected)).to_have_count(0)
        expect(left.locator(selected)).to_have_text(["DR阴性", "星状玻璃体变性阳性"])
        right.get_by_role("button", name="无法判断").click()
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#count-completed")).to_have_text("1")
        main, _ = self.download_rows(self.page.locator("#export-reviewed"))
        self.assertEqual([r["医生结论"] for r in main], ["无法判断", "DR阴性, 星状玻璃体变性阳性"])

    def test_legacy_conflicting_eye_needs_review_and_originals_are_preserved(self):
        legacy = {
            "完整范围:眼底组:patient_016:RVO": {"OD": {"choice": "positive"}, "OS": {"choice": "normal"}},
            "完整范围:眼底组:patient_016:星状玻璃体变性": {
                "OD": {"choice": "negative"}, "OS": {"choice": "indeterminate"}},
        }
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.executemany("INSERT INTO reviews(annotator,task_id,revision,status,answers) VALUES(?,?,7,'done',?)",
                           [(self.username, key, json.dumps(answers)) for key, answers in legacy.items()])

        self.visit("patient_016")
        page = self.page
        selected = '.choice-label[aria-pressed="true"]'
        right, left = self.eye("OD"), self.eye("OS")
        expect(page.locator("#task-status")).to_have_text("标注中")
        expect(page.locator("#review-warnings")).to_be_visible()
        expect(page.locator("#review-warnings")).to_contain_text("OS")
        expect(right.locator(selected)).to_have_text(["RVO阳性", "星状玻璃体变性阴性"])
        expect(left.locator(selected)).to_have_count(0)
        expect(page.locator("#complete-task")).to_be_disabled()

        left.get_by_role("button", name="未见异常").click()
        page.locator("#complete-task").click()
        expect(page.locator("#patient-id")).to_have_text("patient_017")
        page.locator("#prev-task").click()
        expect(page.locator("#patient-id")).to_have_text("patient_016")
        expect(page.locator("#task-status")).to_have_text("已标注")
        expect(page.locator("#review-warnings")).to_be_hidden()
        expect(right.locator(selected)).to_have_text(["RVO阳性", "星状玻璃体变性阴性"])
        expect(left.locator(selected)).to_have_text(["未见异常"])
        with closing(sqlite3.connect(self.test_db)) as db:
            originals = db.execute("SELECT task_id, answers FROM reviews WHERE annotator = ? AND task_id IN (?, ?)"
                                   " AND status = 'done' AND revision = 7", (self.username, *legacy))
            self.assertEqual({key: json.loads(raw) for key, raw in originals}, legacy)

    def test_multi_target_layout_and_pressed_borders(self):
        self.visit("patient_016")
        buttons = self.eye("OD").locator(".choice-label, .quality-toggle")

        def metrics():
            self.page.mouse.move(0, 0)
            return buttons.evaluate_all("""buttons => buttons.map(button => {
                const {offsetLeft, offsetTop, offsetWidth, offsetHeight} = button;
                const css = getComputedStyle(button);
                return {box: [offsetLeft, offsetTop, offsetWidth, offsetHeight],
                        stroke: parseFloat(css.borderTopWidth),
                        color: css.borderTopColor.match(/[0-9]+/g).map(Number)};
            })""")

        for width in (3200, 1440, 390):
            self.page.set_viewport_size({"width": width, "height": 1050})
            # The inter-button gap is derived from the first control by a ResizeObserver.
            self.page.wait_for_function("""() => {
                const row = document.querySelector('.disease-choices');
                return Math.abs(parseFloat(getComputedStyle(row).columnGap) - row.firstElementChild.offsetWidth / 2) < 1;
            }""")
            initial = metrics()
            controls = initial[:6]
            self.assertEqual(len(controls), 6)
            if width == 390:
                self.assertGreater(controls[-1]["box"][1], controls[0]["box"][1])
            self.assertTrue(buttons.evaluate_all("items => items.every(b => b.scrollWidth <= b.clientWidth)"))
            for previous, current in zip(controls, controls[1:]):
                x, y, w, h = previous["box"]
                nx, ny = current["box"][:2]
                if y == ny:
                    self.assertAlmostEqual(nx - x - w, controls[0]["box"][2] / 2, delta=1.5)
                else:
                    self.assertGreater(ny, y + h)
            for index in range(len(initial)):
                button = buttons.nth(index)
                button.click()
                expect(button).to_have_attribute("aria-pressed", "true")
                active = metrics()
                self.assertEqual([b["box"] for b in active], [b["box"] for b in initial])
                self.assertGreater(active[index]["stroke"], initial[index]["stroke"])
                if index == 1:
                    self.assertEqual(active[index]["color"], [0, 0, 0])
                else:
                    self.assertLess(sum(active[index]["color"]), sum(initial[index]["color"]))
                button.click()
                expect(button).to_have_attribute("aria-pressed", "false")
                self.assertEqual(metrics(), initial)

    def test_patient_027_retains_only_confirmed_cfp_per_eye(self):
        self.visit("patient_027")
        page = self.page
        root = Path(json.loads((self.manifest_directory / "roster.json").read_bytes())["image_root"])
        photos = {side: f"BeiZiKe260807/3_UseableData/眼底/patient_027/CFP/patient_027_20251030_142527_Non_myd_{letter}_001.jpg"
                  for side, letter in (("OD", "R"), ("OS", "L"))}
        scans = {side: f"BZK260824/3_UseableData/眼底/patient_290/OCT/20251030_{scan}_12.00mm_辐射扫描/OCT_f0009.png"
                 for side, scan in (("OD", "143417_右眼"), ("OS", "143548_左眼"))}

        def image_url(path):
            return "/api/images/" + hashlib.sha256(path.encode()).hexdigest()

        def check_photos():
            expect(page.locator("#target-disease")).to_have_text("AMD，PM-CNV")
            for side, photo in photos.items():
                top = self.slot(side, "top")
                self.check_image(side, "top")
                expect(top.locator(".candidate-select")).to_be_hidden()
                expect(top.locator("option")).to_have_count(1)
                expect(top.locator(".slot-image")).to_have_attribute("src", image_url(photo) + "/preview")

        check_photos()
        for side, photo in photos.items():
            with page.expect_response(self.url + image_url(photo)) as original:
                self.slot(side, "top").locator(".image-button").click()
            self.assertTrue(original.value.body() == (root / photo).read_bytes(), photo)
            page.locator("#viewer-image").evaluate("img => img.decode()")
            expect(page.locator("#viewer-image")).to_have_attribute("src", image_url(photo))
            page.keyboard.press("Escape")
            self.check_image(side, "bottom")
            bottom = self.slot(side, "bottom")
            expect(bottom.locator(".slot-image")).to_have_attribute("src", image_url(scans[side]))
            expect(bottom.locator(".slot-frame")).to_have_text("帧号 9")
            self.eye(side).get_by_role("button", name="未见异常", exact=True).click()
        self.slot("OD", "top").locator(".quality-toggle").click()
        expect(page.locator("#save-state")).to_have_text("草稿已保存")
        page.reload()
        check_photos()
        expect(self.slot("OD", "top").locator(".quality-toggle")).to_have_attribute("aria-pressed", "true")
        expect(self.slot("OS", "top").locator(".quality-toggle")).to_have_attribute("aria-pressed", "false")
        page.locator("#complete-task").click()
        expect(page.locator("#count-completed")).to_have_text("1")
        main, images = self.download_rows(page.locator("#export-reviewed"))
        self.assertEqual({r["眼别"]: r["上排默认影像路径"] for r in main}, photos)
        self.assertCountEqual([(r["眼别"], r["影像路径"], r["图像质量"]) for r in images],
                              [("OD", photos["OD"], "差"), ("OS", photos["OS"], "过关"),
                               ("OD", scans["OD"], "过关"), ("OS", scans["OS"], "过关")])

    def test_patient_231_right_oct_uses_frame_7_through_review_and_exports(self):
        page = self.page
        root = Path(json.loads((self.manifest_directory / "roster.json").read_bytes())["image_root"])

        def scan(patient, acquisition, frame=9):
            path = f"眼底/{patient}/OCT/{acquisition}_12.00mm_辐射扫描/OCT_f{frame:04d}.png"
            return path if patient == "patient_231" else "BZK260824/3_UseableData/" + path

        def check_scan(side, path, frame, poor=False):
            slot = self.slot(side, "bottom")
            self.check_image(side, "bottom")
            url = "/api/images/" + hashlib.sha256(path.encode()).hexdigest()
            expect(slot.locator(".slot-image")).to_have_attribute("src", url)
            base = root / "BZK260824/3_UseableData" if path.startswith("眼底/") else root
            self.assertTrue(self.api.get(self.url + url).body() == (base / path).read_bytes(), path)
            expect(slot.locator(".slot-frame")).to_have_text(f"帧号 {frame}")
            expect(slot.locator(".quality-toggle")).to_have_attribute("aria-pressed", "true" if poor else "false")
            return url

        for patient, acquisition in (("patient_258", "20260526_101541_右眼"), ("patient_259", "20260602_103643_右眼")):
            page.locator("#task-list").get_by_text(patient, exact=True).click()
            expect(page.locator("#patient-id")).to_have_text(patient)
            check_scan("OD", scan(patient, acquisition), 9)

        self.visit("patient_231")
        right = scan("patient_231", "20260413_163946_右眼", 7)
        left = scan("patient_231", "20260413_163919_左眼")
        check_scan("OS", left, 9)
        url = check_scan("OD", right, 7)
        bottom = self.slot("OD", "bottom")
        expect(bottom.locator(".capture-date")).to_have_text("2026-04-13")
        expect(bottom.locator("option")).to_have_count(1)
        bottom.locator(".image-button").click()
        expect(page.locator("#viewer-image")).to_have_attribute("src", url)
        page.locator("#viewer-image").evaluate("img => img.decode()")
        page.keyboard.press("Escape")
        for side in ("OD", "OS"):
            self.eye(side).get_by_role("button", name="未见异常", exact=True).click()
        bottom.locator(".quality-toggle").click()
        expect(page.locator("#save-state")).to_have_text("草稿已保存")
        page.reload()
        check_scan("OD", right, 7, poor=True)
        page.locator("#complete-task").click()
        expect(page.locator("#count-completed")).to_have_text("1")

        reviewed = self.download_rows(page.locator("#export-reviewed"))
        main, images = reviewed
        expected = [("OD", right, 7, "差"), ("OS", left, 9, "过关")]
        self.assertCountEqual([(r["眼别"], r["下排默认影像路径"], r["下排默认原始帧号"], r["下排默认图质量"])
                               for r in main], expected)
        self.assertCountEqual([(r["眼别"], r["影像路径"], r["原始帧号"], r["图像质量"])
                               for r in images if r["模态"] == "独立 OCT"], expected)
        self.open_named_page("/research?status=done")
        expect(page.locator("#result-count")).to_have_text("共 2 眼 · 1 条任务")
        self.assertEqual(self.download_rows(page.locator("#export-results")), reviewed)
        page.locator(".task-review-link").first.click()
        expect(self.eye("OD").locator(".review-conclusion")).to_have_text("未见异常")
        check_scan("OD", right, 7, poor=True)
        expect(bottom.locator(".quality-toggle")).to_be_disabled()

    def test_patient_231_cached_grade_for_old_frame_is_not_replayed(self):
        task = "BZK260824:patient_231:DR"
        endpoint = f"{self.url}/api/tasks/{task}"
        old_path = "眼底/patient_231/OCT/20260413_163946_右眼_12.00mm_辐射扫描/OCT_f0009.png"
        old = "/api/images/" + hashlib.sha256(old_path.encode()).hexdigest()
        self.page.evaluate("""([key, task, old]) => {
            const base = JSON.stringify(task.answers);
            task.answers.OD.image_quality = {[old]: true};
            task.answers.OD.choice = 'negative';
            sessionStorage.setItem(key, JSON.stringify({tagEditor: true, revision: task.revision,
                status: task.status, base, sent: [], latest: JSON.stringify(task.answers)}));
        }""", [self.draft_key(task), self.api.get(endpoint).json(), old])
        self.visit("patient_231")
        expect(self.page.locator("#save-state")).to_contain_text("影像已更换")
        expect(self.page.locator("#save-state")).to_contain_text("DR阴性")
        expect(self.slot("OD", "bottom").locator(".quality-toggle")).to_have_attribute("aria-pressed", "false")
        self.assertEqual(self.api.get(endpoint).json()["status"], "new")

    def test_merged_images_can_be_graded_individually(self):
        self.visit("patient_182")
        for side in ("OD", "OS"):
            expect(self.eye(side).locator(".choice-label")).to_have_text(
                ["无法判断", "未见异常", "PM-CNV阳性", "PM-CNV阴性"])
            slot = self.slot(side, "bottom")
            selector = slot.locator(".candidate-select")
            grade = slot.locator(".quality-toggle")
            expect(selector.locator("option")).to_have_count(2)
            self.check_image(side, "bottom")
            first = slot.locator(".slot-image").get_attribute("src")
            selector.select_option(index=1)
            self.check_image(side, "bottom")
            expect(slot.locator(".slot-image")).not_to_have_attribute("src", first)
            grade.click()
            selector.select_option(index=0)
            expect(grade).to_have_attribute("aria-pressed", "false")
            self.eye(side).get_by_role("button", name="PM-CNV阳性", exact=True).click()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        self.page.reload()
        for side in ("OD", "OS"):
            slot = self.slot(side, "bottom")
            expect(slot.locator(".quality-toggle")).to_have_attribute("aria-pressed", "false")
            slot.locator(".candidate-select").select_option(index=1)
            expect(slot.locator(".quality-toggle")).to_have_attribute("aria-pressed", "true")
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#count-completed")).to_have_text("1")
        main, images = self.download_rows(self.page.locator("#export-reviewed"))
        self.assertEqual(len(main), 2)
        for side in ("OD", "OS"):
            octs = [r for r in images if r["眼别"] == side and r["模态"] == "独立 OCT"]
            self.assertEqual([r["图像质量"] for r in octs], ["过关", "差"])
            self.assertEqual({n for r in octs for n in ("patient_182", "patient_300") if n in r["影像路径"]},
                             {"patient_182", "patient_300"})

    def test_reviewed_export_keeps_full_list_numbers_and_labels(self):
        expected = self.task_list_fields()
        # Multi-target, split-eye and single-task patients share the same sidebar numbering.
        labels = ["patient_088", "patient_137", "patient_175", "patient_177", "patient_178", "patient_179"]
        for count, label in enumerate(labels, 1):
            self.page.locator(".task-row").get_by_text(label, exact=True).click()
            expect(self.page.locator(".task-row[aria-current=true] .row-patient")).to_have_text(label)
            for button in self.page.get_by_role("button", name="未见异常", exact=True).all():
                button.click()
            self.page.locator("#complete-task").click()
            expect(self.page.locator("#count-completed")).to_have_text(str(count))

        self.page.locator("#status-filter").select_option(label="已标注")
        self.expect_queue(labels[::-1])
        reviewed = self.download_rows(self.page.locator("#export-reviewed"))
        for rows in reviewed:
            fields = [(r["任务序号"], r["本批患者编号"]) for r in rows]
            self.assertEqual(fields, [expected[r["任务标识"]] for r in rows])
            self.assertEqual(list(dict.fromkeys(fields)), list(zip([76, 115, 146, 147, 148, 149], labels)))

        self.open_named_page("/research?status=done")
        expect(self.page.locator("#result-count")).to_contain_text("6 条任务")
        self.assertEqual(self.download_rows(self.page.locator("#export-results")), reviewed)

    def test_roster_images_history_and_both_exports(self):
        roster = Path("/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批数据需标注眼别级标签眼底组患者List/待医生标注眼别名单.csv")
        with roster.open(encoding="utf-8-sig", newline="") as stream:
            source = list(csv.DictReader(stream))
        expected = {(r["数据集"], r["患者编号"], r["眼别代码"]) for r in source}
        labels = {(r["数据集"], r["患者编号"]): r["患者级标签"].split("；") for r in source}
        labels["青光眼组", "patient_154"] = ["DR"]
        old = "BZK260824:patient_239:DR"
        new = "完整范围:眼底组:patient_154:ERM"
        extra = {("青光眼组", "patient_154", side) for side in ("OD", "OS")}
        expected.update(extra)
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        expect(self.page.locator(".task-row")).to_have_count(256)
        expect(self.page.locator("#count-unannotated")).to_have_text("256")
        list_fields = self.task_list_fields()
        names = {patient for number, patient in list_fields.values()}
        self.assertEqual(len(names), 256)
        self.assertFalse(names & {"patient_290", "patient_233", "patient_176", "patient_180", "patient_300"})
        self.assertEqual(len(tasks), 256)
        self.assertEqual({(t["final_group"], t["final_patient_id"]) for t in tasks}, set(labels))
        merged = {"patient_137", "patient_182", "patient_202", "patient_208", "patient_211", "patient_216",
                  "patient_254", "patient_255", "patient_256", "patient_258", "patient_266"}
        cases = {}
        eye_counts = Counter()
        all_rows = set()
        for summary in tasks:
            data = self.api.get(self.url + "/api/tasks/" + summary["id"]).json()
            identity = data["final_group"], data["final_patient_id"]
            self.assertEqual(data["disease"], "，".join(labels[identity]))
            if len(labels[identity]) == 2 or identity[1] in merged:
                self.assertEqual(list_fields[data["id"]][1], identity[1])
                self.assertEqual(set(data["eyes"]), {"OD", "OS"})
            eye_counts[tuple(sorted(data["eyes"]))] += 1
            for eye, view in data["eyes"].items():
                key = (*identity, eye)
                all_rows.add((summary["id"], *key))
                for slot, allowed in (("top", {"CFP", "SLO"}), ("bottom", {"OCT"})):
                    items = view[slot]["candidates"]
                    self.assertIn(items[view[slot]["default_index"]]["modality"], allowed)
            if data["id"] in (old, new):
                cases[data["id"]] = data
        actual = {r[1:] for r in all_rows}
        self.assertEqual(actual, expected)
        self.assertEqual(len(all_rows), 498)
        self.assertEqual(eye_counts, {("OD", "OS"): 242, ("OD",): 8, ("OS",): 6})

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
        split = [r for r in result if r["final_patient_id"] == "patient_137"]
        self.assertEqual(len(split), 2)
        for row in split:
            original = "patient_180" if row["eye"] == "OD" else "patient_137"
            for slot in ("top", "bottom"):
                self.assertIn("/" + original + "/", row[slot + "_path"])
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
        expect(self.page.locator("#result-count")).to_have_text("共 498 眼 · 256 条任务")
        main, images = self.download_rows(self.page.locator("#export-results"))
        for rows in (main, images):
            self.assertEqual({(r["任务标识"], r["最终组别"], r["最终患者编号"], r["眼别"]) for r in rows}, all_rows)
            self.assertEqual([(r["任务序号"], r["本批患者编号"]) for r in rows],
                             [list_fields[r["任务标识"]] for r in rows])
            self.assertEqual(list(dict.fromkeys(r["任务序号"] for r in rows)), list(range(1, len(tasks) + 1)))
        self.assertEqual(len(main), len(all_rows))
        self.assertEqual(len(images), len({(r["任务标识"], r["眼别"], r["影像路径"], r["原始帧号"]) for r in images}))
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
        self.page.locator(".task-row").get_by_text("patient_074", exact=True).click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_074")
        expect(self.page.locator("#target-disease")).to_have_text("AMD，DR")
        self.page.reload()
        expect(self.page.locator("#target-disease")).to_have_text("AMD，DR")
        expect(self.page.locator("#patient-id")).to_have_text("patient_074")
