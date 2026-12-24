"""Browser acceptance for the reading workstation. Uses an isolated SQLite file."""

import csv
import hashlib
import json
import os
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


class WorkstationBrowser(unittest.TestCase):
    manifest_directory = ROOT / "data/BZK260824"
    first_patient = "patient_175"
    username = "医生甲"

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.test_db = Path(temp.name) / "test.sqlite3"
        cert, key = (Path(temp.name) / name for name in ("loopback.crt", "loopback.key"))
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            authority = f"127.0.0.1:{listener.getsockname()[1]}"
            cls.url = "https://" + authority
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", "uvicorn", "campus_app:app",
                 "--fd", str(listener.fileno()), "--log-level", "warning",
                 "--ssl-certfile", str(cert), "--ssl-keyfile", str(key)],
                cwd=ROOT,
                env={**os.environ, "BZK_REVIEW_DB": str(cls.test_db), "BZK_MANIFEST_DIR": str(cls.manifest_directory),
                     "BZK_CAMPUS_ENTRY": "shared", "BZK_CAMPUS_SHARED_ISSUED_AT": datetime.now(timezone.utc).isoformat(),
                     "BZK_CAMPUS_AUTHORITY": authority},
                pass_fds=(listener.fileno(),),
            )
        def stop_server():
            process.terminate()
            process.wait(timeout=15)
        cls.addClassCleanup(stop_server)
        http = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=str(cert))))
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError(f"Uvicorn exited with code {process.returncode}")
            try:
                with http.open(cls.url + "/", timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, TimeoutError):
                time.sleep(.1)
        else:
            raise RuntimeError("Uvicorn did not start")
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch(
            executable_path=os.environ.get("BZK_TEST_CHROMIUM"), headless=True
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("DELETE FROM reviews")
        context = self.browser.new_context(viewport={"width": 1440, "height": 960}, ignore_https_errors=True)
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page_errors = []
        self.page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        self.page.goto(self.url + "/")
        session = self.enter_username(self.page, self.username)
        expect(self.page.locator("#patient-id")).to_have_text(self.first_patient)
        self.api = self.playwright.request.new_context(
            ignore_https_errors=True, extra_http_headers={"Authorization": "Bearer " + session["token"], "Origin": self.url}
        )
        self.addCleanup(self.api.dispose)

    def enter_username(self, page, name):
        expect(page.locator("#annotator-dialog")).to_be_visible()
        page.locator("#annotator-name").fill(name)
        with page.expect_response(lambda response: response.url.endswith("/api/annotator")
                                  and response.request.method == "POST") as accepted:
            page.locator("#annotator-name").press("Enter")
        self.assertTrue(accepted.value.ok)
        expect(page.locator("#annotator-dialog")).to_be_hidden()
        expect(page.locator("#current-annotator")).to_contain_text(name.strip())
        return accepted.value.json()

    def draft_key(self, task_id):
        return f"bzk-review-v2:{quote(self.username, safe='')}:{task_id}"

    def tearDown(self):
        self.assertEqual(self.page_errors, [])

    def open_named_page(self, path):
        self.page.goto(self.url + path, wait_until="domcontentloaded")
        # Chromium treats a goto to the exact current URL as a reload of this tab.
        self.page.wait_for_selector("#annotator-dialog[open], #current-annotator:not([hidden])")
        if self.page.locator("#annotator-dialog").is_visible():
            self.enter_username(self.page, self.username)

    def visit(self, patient):
        self.open_named_page(f"/?patient={patient}")
        expect(self.page.locator("#patient-id")).to_have_text(patient)

    def task_list_fields(self):
        rows = self.page.locator(".task-row").evaluate_all("""items => items.map(row => [
            row.dataset.task, Number(row.querySelector('.row-number').textContent),
            row.querySelector('.row-patient').textContent
        ])""")
        return {task: (number, label) for task, number, label in rows}

    def eye(self, side):
        return self.page.locator(f".eye-card[data-eye='{side}']")

    def slot(self, side, slot):
        return self.eye(side).locator(f".image-slot[data-slot='{slot}']")

    def check_image(self, side, slot):
        locator = self.slot(side, slot).locator("img.slot-image")
        expect(locator).to_be_visible()
        locator.evaluate("img => img.decode()")
        self.assertGreater(locator.evaluate("img => img.naturalWidth"), 0)


class ReadingWorkstation(WorkstationBrowser):
    def test_two_browsers_review_patient_175_independently(self):
        first = self.page
        other_browser = self.playwright.chromium.launch(
            executable_path=os.environ.get("BZK_TEST_CHROMIUM"), headless=True
        )
        self.addCleanup(other_browser.close)
        second = other_browser.new_page(ignore_https_errors=True)
        second.on("pageerror", lambda err: self.page_errors.append(str(err)))
        second.goto(self.url + "/")
        expect(second.locator(".task-row")).to_have_count(0)
        second.locator("#annotator-name").fill("   ")
        second.locator("#annotator-enter").click()
        expect(second.get_by_text("请输入用户名", exact=True)).to_be_visible()
        self.enter_username(second, " 医生乙 ")

        participants = [(first, "医生甲", "甲的右眼记录", "阳性", "阴性"),
                        (second, "医生乙", "乙的右眼记录", "阴性", "阳性")]
        for page, _, _, _, _ in participants:
            expect(page.locator("#patient-id")).to_have_text("patient_175")
            expect(page.locator("#count-unannotated")).to_have_text("113")
            expect(page.locator("#count-completed")).to_have_text("0")
        for page, _, note, right, left in participants:
            od = page.locator(".eye-card[data-eye=OD]")
            os_eye = page.locator(".eye-card[data-eye=OS]")
            od.get_by_role("button", name="DR" + right, exact=True).click()
            od.get_by_role("combobox").first.fill(note)
            od.get_by_role("combobox").first.press("Enter")
            os_eye.get_by_role("button", name="DR" + left, exact=True).click()

            expect(page.locator("#save-state")).to_have_text("草稿已保存")
            expect(page.locator("#count-in-progress")).to_have_text("1")
            expect(od.get_by_role("combobox").first).to_have_value(note)
            if page == first:
                first.locator("#complete-task").click()
                expect(first.locator("#patient-id")).to_have_text("patient_176")
                expect(first.locator("#count-completed")).to_have_text("1")
                expect(first.locator("#count-in-progress")).to_have_text("0")
                second.reload()
                expect(second.locator("#task-status")).to_have_text("未标注")
                expect(second.locator("#count-unannotated")).to_have_text("113")
                expect(second.locator(".eye-card button[aria-pressed=true]")).to_have_count(0)
                for field in second.locator(".eye-card input[role=combobox]").all():
                    expect(field).to_have_value("")
        expect(second.locator("#patient-id")).to_have_text("patient_175")
        expect(second.locator("#task-status")).to_have_text("标注中")
        expect(second.locator("#count-completed")).to_have_text("0")

        for page, name, note, right, left in participants:
            other_name = "医生乙" if page == first else "医生甲"
            status = "done" if page == first else "draft"
            expect(page.locator("body")).not_to_contain_text(other_name)
            columns, reviewed = self.download_workbook(page.locator("#export-reviewed").click, page)
            self.assertIn("标注者", columns)
            eyes = {("patient_175", "OD"), ("patient_175", "OS")}
            self.assertEqual(set(reviewed), eyes if status == "done" else set())

            page.locator("#research-link").click()
            expect(page.locator("#current-annotator")).to_contain_text(name)
            page.locator("#status-filter").select_option(status)
            rows = page.locator(".result-row")
            expect(rows).to_have_count(2)
            od = page.locator(".result-row[data-eye=OD]")
            expect(od).to_have_attribute("data-patient", "patient_175")
            expect(od.locator(".conclusion")).to_have_text("DR" + right)
            expect(od.locator(".disease-tag-text")).to_contain_text(note)
            _, filtered = self.download_workbook(page.locator("#export-results").click, page)
            self.assertEqual(set(filtered), eyes)
            self.assertEqual({row["标注者"] for row in filtered.values()}, {name})
            self.assertEqual(filtered["patient_175", "OD"]["额外病种标签"], note)
            self.assertEqual(filtered["patient_175", "OD"]["医生结论"], "DR" + right)
            self.assertEqual(filtered["patient_175", "OS"]["医生结论"], "DR" + left)
            if status == "done":
                self.assertEqual(reviewed, filtered)

            od.locator(".task-review-link").click()
            expect(page.locator("#current-annotator")).to_contain_text(name)
            expect(page.locator(".eye-card[data-eye=OD] .review-disease-tags")).to_contain_text(note)
            expect(page.locator(".eye-card[data-eye=OS] .review-conclusion")).to_have_text("DR" + left)
            expect(page.locator("body")).not_to_contain_text(other_name)

        second.close()
        resumed = other_browser.new_page(ignore_https_errors=True)
        resumed.goto(self.url + "/")
        self.enter_username(resumed, "医生乙")
        expect(resumed.locator("#patient-id")).to_have_text("patient_175")
        expect(resumed.locator("#task-status")).to_have_text("标注中")
        expect(resumed.locator("#count-completed")).to_have_text("0")
        od = resumed.locator(".eye-card[data-eye=OD]")
        expect(od.locator(".disease-chip .tag-name")).to_have_text("乙的右眼记录")
        expect(od.get_by_role("button", name="DR阴性")).to_have_attribute("aria-pressed", "true")

    def test_sibling_tabs_keep_their_own_pending_edit_and_identity(self):
        first = self.page
        second = first.context.new_page()
        self.addCleanup(second.close)
        second.goto(self.url + "/")
        self.enter_username(second, "医生乙")
        # Keep both tabs' pending records on the client, then let each reload save them.
        failed = "**/api/tasks/*/review"
        for page, note in [(first, "甲待恢复"), (second, "乙待恢复")]:
            page.on("dialog", lambda dialog: dialog.accept())
            page.route(failed, lambda route: route.abort("failed"))
            field = page.locator(".eye-card[data-eye=OD]").get_by_role("combobox").first
            field.fill(note)
            field.press("Enter")
            expect(page.locator("#save-state")).to_contain_text("保存失败")
        for page, name, note in [(second, "医生乙", "乙待恢复"), (first, "医生甲", "甲待恢复")]:
            page.unroute(failed)
            page.reload()
            expect(page.locator("#current-annotator")).to_contain_text(name)
            expect(page.locator(".eye-card[data-eye=OD] .disease-chip .tag-name")).to_have_text(note)
            expect(page.locator("#save-state")).to_have_text("草稿已保存")
        with closing(sqlite3.connect(self.test_db)) as db:
            saved = db.execute("SELECT annotator, answers FROM reviews WHERE task_id = ?",
                               ("BZK260824:patient_175:DR",))
            self.assertEqual({name: json.loads(answers)["OD"]["disease_tags"][0] for name, answers in saved},
                             {"医生甲": "甲待恢复", "医生乙": "乙待恢复"})

    def test_deep_links_prompt_and_do_not_adopt_unsigned_records(self):
        task = "BZK260824:patient_175:DR"
        answers = {eye: {"choice": "positive", "disease_tags": ["未署名的记录", "", ""]}
                   for eye in ("OD", "OS")}
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES(?, ?, 2, 'done', ?)",
                       ("历史未署名", task, json.dumps(answers)))

        for destination in ["/research?status=done", f"/?task={task}&mode=research"]:
            with self.subTest(destination=destination):
                page = self.page.context.new_page()
                try:
                    page.goto(self.url + destination)
                    expect(page.locator("#annotator-dialog")).to_be_visible()
                    expect(page.locator(".eye-card,.result-row")).to_have_count(0)
                    page.locator("#annotator-name").fill("历史未署名")
                    with page.expect_response(lambda response: response.url.endswith("/api/annotator")) as denied:
                        page.locator("#annotator-enter").click()
                    self.assertFalse(denied.value.ok)
                    expect(page.locator("#annotator-dialog")).to_be_visible()
                    expect(page.locator("#annotator-enter")).to_be_enabled()
                    self.enter_username(page, self.username)
                    if destination.startswith("/research"):
                        expect(page.locator("#result-count")).to_contain_text("共 0 眼")
                    else:
                        expect(page.locator("#patient-id")).to_have_text("patient_175")
                        expect(page.locator("#task-status")).to_have_text("未标注")
                        expect(page.locator(".review-conclusion").first).to_have_text("未填写")
                    expect(page.locator("body")).not_to_contain_text("未署名的记录")
                finally:
                    page.close()

        # Old anonymous sessionStorage caches on upgraded tabs have no author either.
        self.page.evaluate("""([task, answers]) => {
            sessionStorage.setItem("bzk-review:draft:" + task, JSON.stringify({
                revision: 0, status: "new", base: "{}", latest: JSON.stringify(answers), sent: []
            }));
        }""", [task, answers])
        self.page.reload()
        expect(self.page.locator("#task-status")).to_have_text("未标注")
        expect(self.fields("OD").first).to_have_value("")
        with closing(sqlite3.connect(self.test_db)) as db:
            self.assertEqual(db.execute("SELECT annotator, revision, status, answers FROM reviews").fetchall(),
                             [("历史未署名", 2, "done", json.dumps(answers))])

    def test_scoped_images_queue_and_removed_links(self):
        originating_tasks = json.loads((ROOT / "data/BZK260824/tasks.json").read_bytes())["tasks"]
        approved = (ROOT / "docs/BZK260824-annotation-scope.md").read_text()
        approved_eyes = {patient: {side} for patient, side in re.findall(
            r"^\| `(patient_\d+)` \| [左右]眼（(OD|OS)）", approved, re.MULTILINE)}
        for group in re.findall(r"^\| \d+–\d+ \| \d+ \| (.+)$", approved, re.MULTILINE):
            for patient in re.findall(r"`(patient_\d+)`", group):
                approved_eyes[patient] = {"OD", "OS"}
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        expected_ids = [t["task_id"] for t in originating_tasks if t["patient_id"] in approved_eyes]
        self.assertEqual([t["id"] for t in tasks], expected_ids)
        self.assertEqual(len(approved_eyes), 113)
        self.assertEqual(sum(map(len, approved_eyes.values())), 212)
        queue = self.page.locator(".task-row")
        expect(queue).to_have_count(113)
        self.assertEqual(queue.evaluate_all("rows => rows.map(row => row.dataset.task)"), [t["id"] for t in tasks])
        for task in tasks:
            detail = self.api.get(f"{self.url}/api/tasks/{task['id']}").json()
            self.assertEqual(set(detail["eyes"]), approved_eyes[task["patient_id"]])
            self.assertEqual(set(detail["answers"]), set(detail["eyes"]))

        for patient, sides in [("patient_175", ["OD", "OS"]), ("patient_180", ["OD"]), ("patient_188", ["OS"])]:
            self.visit(patient)
            expect(self.page.locator(".eye-card")).to_have_count(len(sides))
            for side in sides:
                for position in ("top", "bottom"):
                    self.check_image(side, position)
                expect(self.slot(side, "bottom").locator(".source-name")).to_have_text("独立 OCT")
                expect(self.fields(side)).to_have_count(1)
        self.visit("patient_183")
        self.page.locator("#next-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_185")
        for patient, disease in [("patient_184", "DR"), ("patient_305", "CNV")]:
            task_id = f"BZK260824:{patient}:{disease}"
            for path in [f"/?patient={patient}", f"/?task={task_id}&mode=research"]:
                self.open_named_page(path)
                expect(self.page.locator("#detail-empty")).to_contain_text("已移出本批标注范围")
                expect(self.page.locator(".eye-card")).to_have_count(0)
            endpoint = self.url + "/api/tasks/" + task_id
            self.assertEqual(self.api.get(endpoint).status, 410)
            self.assertEqual(self.api.put(endpoint + "/review", data={"answers": {}}).status, 410)

    def test_single_eye_scope_recovers_drafts_and_preserves_excluded_history(self):
        old_eye = {"choice": "negative", "note": "", "doctor_note": "被排除眼原备注",
                   "selected_labels": ["原标签"], "disease_tags": ["被排除眼原病种", "", ""]}
        cases = {"patient_180": ("OD", "OS", "范围调整前本地暂存"),
                 "patient_188": ("OS", "OD", "原左眼草稿")}
        baseline = {}
        excluded_id = "BZK260824:patient_184:DR"
        with closing(sqlite3.connect(self.test_db)) as db, db:
            for patient, (side, hidden, tag) in cases.items():
                task_id = f"BZK260824:{patient}:DR"
                answers = {side: {"choice": None, "disease_tags": [tag if side == "OS" else "", "", ""]},
                           hidden: old_eye}
                baseline[patient] = answers
                db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES(?, ?, 3, 'draft', ?)",
                           (self.username, task_id, json.dumps(answers)))
            excluded_record = json.dumps({"OD": old_eye, "OS": old_eye})
            db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES(?, ?, 4, 'done', ?)",
                       (self.username, excluded_id, excluded_record))

        self.visit("patient_180")
        expect(self.page.locator("#count-unannotated")).to_have_text("112")
        expect(self.page.locator("#count-in-progress")).to_have_text("1")
        expect(self.page.locator("#count-completed")).to_have_text("0")
        expect(self.page.locator("#task-status")).to_have_text("未标注")
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.page.evaluate("""([key, base, tag]) => {
            const pack = value => JSON.stringify(value, ['OD', 'OS', 'choice', 'disease_tags']);
            const latest = JSON.parse(pack(base));
            latest.OD.disease_tags[0] = tag;
            latest.OS.disease_tags[0] = '被排除眼暂存修改';
            sessionStorage.setItem(key, JSON.stringify({
                revision: 3, status: 'draft', base: pack(base), sent: [], latest: pack(latest)
            }));
        }""", [self.draft_key("BZK260824:patient_180:DR"), baseline["patient_180"], cases["patient_180"][2]])
        self.page.reload()
        expect(self.chips("OD")).to_have_text([cases["patient_180"][2]])
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        expect(self.page.locator("#count-in-progress")).to_have_text("2")

        for patient, (side, hidden, tag) in cases.items():
            self.visit(patient)
            expect(self.page.locator(".eye-card")).to_have_count(1)
            expect(self.eye(hidden)).to_have_count(0)
            expect(self.chips(side)).to_have_text([tag])
            self.toggle(side, "DR阳性" if side == "OD" else "DR阴性").click()
            self.page.locator("#complete-task").click()
            expect(self.page.locator("#patient-id")).not_to_have_text(patient)
        expect(self.page.locator("#count-completed")).to_have_text("2")
        expect(self.page.locator("#count-in-progress")).to_have_text("0")
        _, reviewed = self.download_workbook(self.page.locator("#export-reviewed").click)
        expected = {(patient, side) for patient, (side, _, _) in cases.items()}
        self.assertEqual(set(reviewed), expected)
        self.open_named_page("/research?status=done")
        expect(self.page.locator("#result-count")).to_contain_text("共 2 眼")
        expect(self.page.locator(".result-row")).to_have_count(2)
        self.assertEqual(self.research_download(), reviewed)
        for patient, (side, hidden, tag) in cases.items():
            task_id = f"BZK260824:{patient}:DR"
            self.assertEqual(reviewed[patient, side]["额外病种标签"], tag)
            self.visit(patient)
            self.page.reload()
            expect(self.page.locator("#task-status")).to_have_text("已标注")
            expect(self.chips(side)).to_have_text([tag])
            expect(self.eye(hidden)).to_have_count(0)
            self.open_named_page(f"/?task={task_id}&mode=research")
            expect(self.eye(hidden)).to_have_count(0)
            expect(self.eye(side).locator(".review-disease-tags")).to_contain_text(tag)
            expect(self.page.locator("body")).not_to_contain_text(old_eye["doctor_note"])
            with closing(sqlite3.connect(self.test_db)) as db:
                status, saved = db.execute("SELECT status, answers FROM reviews WHERE task_id = ? AND annotator = ?",
                                           (task_id, self.username)).fetchone()
            self.assertEqual(status, "done")
            self.assertEqual(json.loads(saved)[hidden], old_eye)
        with closing(sqlite3.connect(self.test_db)) as db:
            excluded = db.execute("SELECT revision, status, answers FROM reviews WHERE task_id = ? AND annotator = ?",
                                  (excluded_id, self.username)).fetchone()
        self.assertEqual(excluded, (4, "done", excluded_record))

    def fields(self, side):
        return self.eye(side).locator("input[type=text][role=combobox]")

    def chips(self, side):
        return self.eye(side).locator(".disease-chip .tag-name")

    def confirm_text(self, side, text):
        field = self.fields(side)
        field.fill(text)
        field.press("Enter")

    def remove_tag(self, side, label):
        self.eye(side).get_by_role("button", name=f"删除 {label}", exact=True).click()

    def toggle(self, side, label):
        return self.eye(side).get_by_role("button", name=label, exact=True)

    def test_annotations_start_with_clinician_verification(self):
        for patient in ("patient_176", "patient_187", "patient_206"):
            self.visit(patient)
            for side in ("OD", "OS"):
                eye = self.eye(side)
                expect(eye.get_by_text("人工核验", exact=True)).not_to_be_visible()
                disease = self.page.locator("#target-disease").inner_text()
                expect(eye.locator(".choice-label")).to_have_text(
                    ["无法判断", "未见异常", disease + "阳性", disease + "阴性"])
                expect(eye.locator("textarea, .reference, .recommendations")).to_have_count(0)
                expect(eye.get_by_text("其他", exact=True)).to_have_count(0)
                expect(eye).not_to_contain_text("初步标注")
                expect(self.fields(side)).to_have_count(1)
        patient = self.page.locator("#patient-id")
        disease = self.page.locator("#target-disease")
        expect(disease).to_have_css("font-size", patient.evaluate("el => getComputedStyle(el).fontSize"))
        self.assertNotEqual(disease.evaluate("el => getComputedStyle(el).color"),
                            patient.evaluate("el => getComputedStyle(el).color"))

    def test_pm_cnv_display_across_source_spellings(self):
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        sources = [task for task in tasks if task["id"].endswith((":CNV", ":PM-CNV"))]
        self.assertEqual(len(sources), 25)
        self.assertEqual({task["disease"] for task in sources}, {"PM-CNV"})
        for patient in ("patient_182", "patient_233", "patient_282"):
            self.visit(patient)
            expect(self.page.locator("#target-disease")).to_have_text("PM-CNV")
            for side in ("OD", "OS"):
                for label in ("PM-CNV阳性", "PM-CNV阴性"):
                    expect(self.toggle(side, label)).to_be_visible()

    def assert_image_heading_sizes(self, side):
        for position in ("top", "bottom"):
            heading = self.slot(side, position).locator(".slot-heading")
            for selector in (".slot-title", ".quality-toggle", ".quality-toggle .choice-mark"):
                expect(heading.locator(selector)).to_have_css("font-size", "14px")
            self.assertEqual(heading.locator(".choice-mark").evaluate(
                "el => getComputedStyle(el, '::before').fontSize"), "14px")

    def test_choice_buttons_and_disease_names_fit_at_all_widths(self):
        self.visit("patient_179")
        for side in ("OD", "OS"):
            self.confirm_text(side, "词表外标签")
        for width, height in ((2560, 1231), (1440, 960), (780, 960), (390, 844)):
            self.page.set_viewport_size({"width": width, "height": height})
            for side in ("OD", "OS"):
                with self.subTest(width=width, side=side):
                    card = self.eye(side).bounding_box()
                    for control in [*self.eye(side).locator(".choice-label").all(), *self.fields(side).all()]:
                        expect(control).to_be_visible()
                        box = control.bounding_box()
                        self.assertGreaterEqual(box["x"], max(0, card["x"]) - 1)
                        self.assertLessEqual(box["x"] + box["width"], min(width, card["x"] + card["width"]) + 1)
                    row = self.eye(side).locator(".disease-choices")
                    controls = [control.bounding_box() for control in row.locator(":scope > *").all()]
                    self.assert_image_heading_sizes(side)
                    expected_gap = controls[0]["width"] / 2
                    for previous, current in zip(controls, controls[1:]):
                        horizontal_gap = current["x"] - previous["x"] - previous["width"]
                        vertical_gap = current["y"] - previous["y"] - previous["height"]
                        self.assertGreater(max(horizontal_gap, vertical_gap), 0)
                        if abs(previous["y"] - current["y"]) < 1:
                            self.assertAlmostEqual(horizontal_gap, expected_gap, delta=1)
                    chip = self.eye(side).locator(".disease-chip").bounding_box()
                    self.assertGreater(chip["y"], max(box["y"] + box["height"] for box in controls))
                    if width == 2560:
                        self.assertLess(max(box["y"] for box in controls) - min(box["y"] for box in controls), 1)
                    remove = self.eye(side).get_by_role("button", name="删除 词表外标签").bounding_box()
                    self.assertLessEqual(abs(remove["y"] - chip["y"]), 2)
                    self.assertLessEqual(abs(remove["x"] + remove["width"] - chip["x"] - chip["width"]), 2)

    def test_patient_176_verification_marks_and_heading_sizes(self):
        self.visit("patient_176")
        ink_colors = {"未见异常": "rgb(0, 0, 0)", "BRVO阳性": "rgb(134, 47, 48)", "BRVO阴性": "rgb(29, 99, 68)"}

        def check_eye(side, selected):
            for label, ink in ink_colors.items():
                button = self.toggle(side, label)
                mark = button.locator(".choice-mark")
                expect(button).to_have_attribute("aria-pressed", str(label == selected).lower())
                expect(button).to_have_css("background-color", "rgb(255, 255, 255)")
                expect(button).to_have_css("color", ink)
                self.assertEqual(mark.evaluate("el => getComputedStyle(el, '::before').color"), ink)
                expect(mark).to_be_visible()
                glyph = mark.evaluate("el => getComputedStyle(el, '::before').content")
                self.assertEqual(glyph.strip('"'), "√" if label == selected else "○")
            condition = self.eye(side).get_by_text("请确认除BRVO以外的病种(如果有)", exact=True)
            expect(condition).to_have_css("font-size", "18px")

        for side in ("OD", "OS"):
            eye = self.eye(side)
            expect(eye.locator(".assessment")).not_to_contain_text("医生备注")
            for field in self.fields(side).all():
                expect(field).to_have_css("font-size", "18px")
            check_eye(side, None)

        self.toggle("OD", "BRVO阳性").click()
        check_eye("OD", "BRVO阳性")
        check_eye("OS", None)
        self.toggle("OS", "BRVO阳性").click()
        self.toggle("OD", "BRVO阴性").click()
        check_eye("OD", "BRVO阴性")
        check_eye("OS", "BRVO阳性")
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        self.page.reload()
        check_eye("OD", "BRVO阴性")
        check_eye("OS", "BRVO阳性")
        self.toggle("OD", "BRVO阴性").click()
        check_eye("OD", None)
        check_eye("OS", "BRVO阳性")

    def test_bilateral_toggle_and_unlisted_disease_review(self):
        self.visit("patient_181")
        complete = self.page.locator("#complete-task")
        expect(complete).to_be_disabled()
        for side in ("OD", "OS"):
            positive, negative = self.toggle(side, "AMD阳性"), self.toggle(side, "AMD阴性")
            for button in (positive, negative):
                expect(button).to_have_attribute("aria-pressed", "false")
                expect(button).to_have_css("background-color", "rgb(255, 255, 255)")
                button.click()
                expect(button).to_have_attribute("aria-pressed", "true")
                button.click()
                expect(button).to_have_attribute("aria-pressed", "false")
            negative.click()
            positive.click()
            expect(negative).to_have_attribute("aria-pressed", "false")
            expect(positive).to_have_attribute("aria-pressed", "true")

        expect(complete).to_be_enabled()
        self.toggle("OS", "AMD阳性").click()
        expect(complete).to_be_disabled()
        free_text = "词表外测试病种"
        left = self.fields("OS")
        left.fill(free_text)
        expect(complete).to_be_disabled()
        left.press("Enter")
        expect(complete).to_be_enabled()
        self.page.reload()
        expect(self.toggle("OD", "AMD阳性")).to_have_attribute("aria-pressed", "true")
        for label in ("AMD阳性", "AMD阴性"):
            expect(self.toggle("OS", label)).to_have_attribute("aria-pressed", "false")
        expect(self.chips("OS")).to_have_text([free_text])
        for field in self.fields("OD").all():
            expect(field).to_have_value("")
        self.remove_tag("OS", free_text)
        for value in ("", "　 "):
            self.confirm_text("OS", value)
            expect(complete).to_be_disabled()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        endpoint = self.url + "/api/tasks/BZK260824:patient_181:AMD"
        draft = self.api.get(endpoint).json()
        rejected = self.api.put(endpoint + "/review", data={
            "revision": draft["revision"], "answers": draft["answers"], "complete": True,
        })
        self.assertEqual(rejected.status, 422)
        self.confirm_text("OS", free_text)
        complete.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_182")
        stored = self.api.get(endpoint).json()
        self.assertEqual(stored["status"], "done")
        self.assertEqual([tag for tag in stored["answers"]["OS"]["disease_tags"] if tag], [free_text])
        self.assertIsNone(stored["answers"]["OS"]["choice"])

    def test_english_recommendation_matches_distances_and_ties(self):
        self.visit("patient_181")
        field = self.fields("OD").first
        options = self.eye("OD").locator(".assessment").get_by_role("option")
        erm = "ERM（Macular Epiretinal Membrane）"
        brao = "BRAO（Branch Retinal Artery Occlusion）"
        brvo = "BRVO（Branch Retinal Vein Occlusion）"
        crao = "CRAO（Central Retinal Artery Occlusion）"
        crvo = "CRVO（Central Retinal Vein Occlusion）"
        for query in ("  ER ", "epiRETiNal"):
            with self.subTest(query=query):
                field.fill(query)
                expect(options.first).to_have_text(erm)
        field.fill("me")
        expect(options.first).to_have_text("ME（Macular Edema）")

        # 'br' has three matches at distance 2. 'occlusion' has two at 7 and two at 8.
        field.fill("br")
        expect(options).to_have_text([brao, brvo, erm])
        field.fill("occlusion")
        expect(options).to_have_text([crao, crvo, brao, brvo])
        # These first three tie at 3, with CSC ahead of CNV in the source file.
        field.fill("ri")
        expect(options).to_have_text([
            "CSC（Central Serous Chorioretinopathy）", "CNV（Choroidal Neovascularization）",
            "DCA（Diffuse Chorioretinal Atrophy）", "PM-CNV（Pathologic Myopia Choroidal Neovascularization）",
            "Retinal Arteriosclerosis", "Optic Atrophy In Posterior Segment",
        ])
        field.fill("diabetic retinopathy")
        expect(options.first).to_have_text("DR-1（Diabetic Retinopathy 1）")
        # Switching queries after scrolling also brings a full-name initials match into view.
        field.fill("retinal")
        listbox = self.eye("OD").get_by_role("listbox")
        listbox.evaluate("list => list.scrollTop = list.scrollHeight")
        self.assertGreater(listbox.evaluate("list => list.scrollTop"), 0)
        field.fill("  mH ")
        expect(options.first).to_have_text("Macular Hole")
        expect(options.first).to_be_in_viewport(ratio=1)
        field.fill("macular hole")
        expect(options).to_have_text(["Macular Hole", "LMH（Lamellar Macular Hole）"])
        field.fill("brv0")
        expect(options.first).to_have_text(brvo)
        field.fill("   ")
        expect(options).to_have_count(0)
        expect(field).to_have_attribute("aria-expanded", "false")

    def assert_dimmed_dr_controls(self, side):
        for control in (self.toggle(side, "DR阳性"), self.toggle(side, "DR阴性"), self.fields(side)):
            expect(control).to_be_enabled()
            expect(control).to_have_css("background-color", "rgb(241, 243, 242)")
            expect(control).to_have_css("color", "rgb(104, 112, 110)")

    def test_patient_175_direct_edit_from_normal_or_indeterminate(self):
        self.visit("patient_175")
        right = self.toggle("OD", "DR阳性")
        right.click()
        left = self.eye("OS")
        field = self.fields("OS")
        complete = self.page.locator("#complete-task")
        selected = left.locator('.choice-label[aria-pressed="true"]')

        for initial in ("未见异常", "无法判断"):
            for target in ("DR阳性", "DR阴性", "ERM"):
                with self.subTest(initial=initial, target=target):
                    self.toggle("OS", initial).click()
                    expect(selected).to_have_text(initial)
                    self.assert_dimmed_dr_controls("OS")
                    expect(complete).to_be_enabled()
                    if target == "ERM":
                        field.click()
                        expect(selected).to_have_text(initial)
                        self.assert_dimmed_dr_controls("OS")
                        self.page.keyboard.press("e")
                        expect(field).to_have_value("e")
                        expect(selected).to_have_count(0)
                        expect(self.chips("OS")).to_have_count(0)
                        expect(complete).to_be_disabled()
                    else:
                        self.toggle("OS", target).click()
                        expect(selected).to_have_text(target)
                    for control in (self.toggle("OS", "DR阳性"), self.toggle("OS", "DR阴性"), field):
                        expect(control).to_have_css("background-color", "rgb(255, 255, 255)")
                    if target == "ERM":
                        left.get_by_role("option", name="ERM（Macular Epiretinal Membrane）").click()
                        expect(self.chips("OS")).to_have_text(["ERM"])
                    expect(complete).to_be_enabled()
                    expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
                    self.page.reload()
                    expect(right).to_have_attribute("aria-pressed", "true")
                    if target == "ERM":
                        expect(selected).to_have_count(0)
                        expect(self.chips("OS")).to_have_text(["ERM"])
                    else:
                        expect(selected).to_have_text(target)

    def test_patient_175_normal_is_exclusive_and_clears_only_its_eye(self):
        self.visit("patient_175")
        complete = self.page.locator("#complete-task")
        right = self.eye("OD")
        field = self.fields("OD")
        positive, negative = (self.toggle("OD", "DR" + label) for label in ("阳性", "阴性"))
        normal = self.toggle("OD", "未见异常")
        expect(right.get_by_text("请确认除DR以外的病种(如果有)", exact=True)).to_be_visible()
        expect(normal).to_have_css("border-top-color", "rgb(0, 0, 0)")
        expect(right.locator(".choice-label")).to_have_text(["无法判断", "未见异常", "DR阳性", "DR阴性"])

        self.toggle("OS", "DR阴性").click()
        self.confirm_text("OS", "左眼独立记录")
        positive.click()
        field.fill("pm")
        right.get_by_role("option", name="PM-CNV（Pathologic Myopia Choroidal Neovascularization）").click()
        expect(field).to_have_value("PM-CNV")
        self.confirm_text("OD", "词表外右眼病种")
        expect(self.chips("OD")).to_have_text(["PM-CNV", "词表外右眼病种"])
        self.remove_tag("OD", "词表外右眼病种")
        self.page.reload()
        expect(self.chips("OD")).to_have_text(["PM-CNV"])
        expect(positive).to_have_attribute("aria-pressed", "true")
        field.fill("待确认的词")
        normal.click()
        for reload in (False, True):
            if reload:
                self.page.reload()
            expect(normal).to_have_attribute("aria-pressed", "true")
            glyph = normal.locator(".choice-mark").evaluate("el => getComputedStyle(el, '::before').content")
            self.assertEqual(glyph.strip('"'), "√")
            self.assert_dimmed_dr_controls("OD")
            expect(field).to_have_value("")
            expect(self.chips("OD")).to_have_count(0)
            expect(self.chips("OS")).to_have_text(["左眼独立记录"])
            expect(self.toggle("OS", "DR阴性")).to_have_attribute("aria-pressed", "true")
            expect(complete).to_be_enabled()
        normal.click()
        expect(positive).to_be_enabled()
        expect(negative).to_be_enabled()
        expect(field).to_be_enabled()
        for button in (normal, positive, negative):
            expect(button).to_have_attribute("aria-pressed", "false")
        expect(complete).to_be_disabled()
        for query in ("no", "na", "No Abnormality", "未见异常"):
            field.fill(query)
            expect(right.get_by_role("option", name="No Abnormality", exact=True)).to_have_count(0)
            if query in ("No Abnormality", "未见异常"):
                field.press("Enter")
                expect(self.chips("OD")).to_have_count(0)
                expect(normal).to_have_attribute("aria-pressed", "false")
        field.fill("未列入词表的诊断")
        expect(complete).to_be_disabled()
        field.press("Enter")
        expect(complete).to_be_enabled()
        self.remove_tag("OD", "未列入词表的诊断")
        expect(complete).to_be_disabled()

    def test_single_field_multiple_confirmed_tags_and_both_exports(self):
        self.visit("patient_179")
        field = self.fields("OD")
        options = self.eye("OD").get_by_role("option")
        labels = ["DR-1", "CNV", "PM-CNV"]
        full_names = ["Diabetic Retinopathy 1", "Choroidal Neovascularization",
                      "Pathologic Myopia Choroidal Neovascularization"]
        for abbreviation, full in zip(labels, full_names):
            field.fill(abbreviation)
            expect(options.first).to_have_text(f"{abbreviation}（{full}）")
            if abbreviation == "PM-CNV":
                field.press("ArrowDown")
                field.press("Enter")
            else:
                options.first.click()
            expect(field).to_have_value(abbreviation)
        expect(self.chips("OD")).to_have_text(labels)
        self.confirm_text("OD", "第四个病种")
        expect(self.chips("OD")).to_have_text([*labels, "第四个病种"])
        self.remove_tag("OD", "CNV")
        self.confirm_text("OD", "词表外名称")
        self.toggle("OS", "未见异常").click()
        self.page.reload()
        expect(self.chips("OD")).to_have_text(["DR-1", "PM-CNV", "第四个病种", "词表外名称"])
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_180")
        reviewed = self.download_workbook(self.page.locator("#export-reviewed").click)
        self.open_named_page("/research?status=done")
        expect(self.page.locator("#result-count")).to_have_text("共 2 眼 · 1 条任务")
        columns, records = self.download_workbook(self.page.locator("#export-results").click)
        self.assertEqual((columns, records), reviewed)
        expected_tags = [full_names[0], full_names[2], "第四个病种", "词表外名称"]
        self.assertEqual(records["patient_179", "OD"]["额外病种标签"], ",".join(expected_tags))
        self.assertEqual(records["patient_179", "OS"]["医生结论"], "未见异常")
        self.assertIsNone(records["patient_179", "OS"]["额外病种标签"])
        self.page.locator("#choice-filter").select_option("normal")
        expect(self.page.locator(".result-row")).to_have_count(1)
        self.page.locator(".task-review-link").click()
        expect(self.eye("OS").locator(".review-conclusion")).to_have_text("未见异常")
        expect(self.eye("OD").locator(".review-disease-tags span")).to_have_text(expected_tags)

    def test_vocabulary_and_longest_candidate_fit_on_one_line(self):
        self.visit("patient_182")
        catalog = self.api.get(self.url + "/api/tasks").json()
        suggestions = catalog["disease_suggestions"]
        with (ROOT / "docs/concepts.linyan59.en.txt").open(encoding="utf-8", newline="") as source:
            terms = [(row["英文简称"], row["英文全称"]) for row in csv.DictReader(source)]
        self.assertEqual(len(terms), 60)
        self.assertEqual([(row["abbreviation"], row["full_name"]) for row in suggestions], terms)
        self.assertEqual([row["key"] for row in suggestions], catalog["disease_vocabulary"])
        self.assertNotIn("No Abnormality", [name for _, name in terms])
        longest = max(terms, key=lambda term: len(term[1]))
        pm_cnv = next(term for term in terms if term[0] == "PM-CNV")
        for width in (1440, 1920):
            self.page.set_viewport_size({"width": width, "height": 960})
            for side in ("OD", "OS"):
                expect(self.eye(side).get_by_text("请确认除PM-CNV以外的病种(如果有)", exact=True)).to_be_visible()
                for abbr, full in [pm_cnv, longest]:
                    self.fields(side).fill(full)
                    label = full if abbr.casefold() == full.casefold() else f"{abbr}（{full}）"
                    option = self.eye(side).get_by_role("option", name=label, exact=True)
                    expect(option).to_be_visible()
                    metrics = option.evaluate("""el => {
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        const text = range.getBoundingClientRect(), list = el.parentElement.getBoundingClientRect();
                        return [range.getClientRects().length, text.left, text.right, list.left, list.right,
                            document.documentElement.clientWidth];
                    }""")
                    lines, left, right, start, end, viewport = metrics
                    self.assertEqual(lines, 1, (width, side, label, metrics))
                    self.assertGreaterEqual(left, max(0, start) - 1)
                    self.assertLessEqual(right, min(viewport, end) + 1, (width, side, label, metrics))

    def test_patient_175_image_quality_and_eye_findings(self):
        self.visit("patient_175")

        def quality(eye, slot):
            return self.slot(eye, slot).locator(".quality-toggle")

        left_images = self.slot("OS", "top").locator(".candidate-select")
        complete = self.page.locator("#complete-task")
        expect(self.page.locator(".quality-toggle")).to_have_count(4)
        for button in self.page.locator(".quality-toggle").all():
            expect(button).to_have_attribute("aria-pressed", "false")
        quality("OD", "bottom").click()
        expect(self.page.locator("#task-status")).to_have_text("标注中")
        expect(complete).to_be_disabled()
        left_images.select_option("1")
        quality("OS", "top").click()
        left_images.select_option("0")
        expect(quality("OS", "top")).to_have_attribute("aria-pressed", "false")

        self.toggle("OD", "DR阳性").click()
        tags = ["CNV", "PM-CNV", "DR-1", "BRVO", "词表外验收病种"]
        for label in tags[:-1]:
            self.fields("OD").fill(label)
            self.eye("OD").get_by_role("option").first.click()
        self.confirm_text("OD", tags[-1])
        expect(self.chips("OD")).to_have_text(tags)
        self.remove_tag("OD", "DR-1")
        tags.remove("DR-1")
        expect(self.chips("OD")).to_have_text(tags)

        unable = self.toggle("OS", "无法判断")
        self.toggle("OS", "DR阴性").click()
        self.confirm_text("OS", "将清空的病种")
        self.fields("OS").fill("尚未确认的文字")
        unable.click()
        expect(self.chips("OS")).to_have_count(0)
        expect(self.fields("OS")).to_have_value("")
        self.assert_dimmed_dr_controls("OS")
        normal = self.toggle("OS", "未见异常")
        expect(normal).to_be_enabled()
        expect(normal).to_have_css("background-color", "rgb(255, 255, 255)")
        unable.click()
        expect(self.fields("OS")).to_be_enabled()
        expect(complete).to_be_disabled()
        unable.click()
        left_images.select_option("1")
        expect(quality("OS", "top")).to_have_attribute("aria-pressed", "true")
        for expected in ("false", "true"):
            quality("OS", "top").click()
            expect(quality("OS", "top")).to_have_attribute("aria-pressed", expected)

        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        self.page.reload()
        expect(unable).to_have_attribute("aria-pressed", "true")
        expect(self.toggle("OD", "DR阳性")).to_have_attribute("aria-pressed", "true")
        expect(self.chips("OD")).to_have_text(tags)
        expect(quality("OD", "top")).to_have_attribute("aria-pressed", "false")
        expect(quality("OD", "bottom")).to_have_attribute("aria-pressed", "true")
        expect(quality("OS", "bottom")).to_have_attribute("aria-pressed", "false")
        expect(quality("OS", "top")).to_have_attribute("aria-pressed", "false")
        left_images.select_option("1")
        expect(quality("OS", "top")).to_have_attribute("aria-pressed", "true")

        complete.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_176")
        reviewed = self.download_workbook(self.page.locator("#export-reviewed").click, include_quality=True)
        self.open_named_page("/research?status=done")
        expect(self.page.locator(".result-row")).to_have_count(2)
        filtered = self.download_workbook(self.page.locator("#export-results").click, include_quality=True)
        self.assertEqual(reviewed, filtered)
        columns, rows, details = reviewed
        self.assertEqual([name for name in columns if "病种标签" in name], ["额外病种标签"])
        od, os_eye = (rows["patient_175", side] for side in ("OD", "OS"))
        self.assertEqual(od["额外病种标签"], "Choroidal Neovascularization,"
                         "Pathologic Myopia Choroidal Neovascularization,Branch Retinal Vein Occlusion,词表外验收病种")
        self.assertEqual((od["医生结论"], os_eye["医生结论"], os_eye["额外病种标签"]), ("DR阳性", "无法判断", None))
        self.assertEqual((od["上排默认图质量"], od["下排默认图质量"]), ("过关", "差"))
        self.assertEqual((os_eye["上排默认图质量"], os_eye["下排默认图质量"]), ("过关", "过关"))
        manifest = json.loads((ROOT / "data/BZK260824/eye_images.json").read_bytes())
        expected_images = {}
        for eye in manifest["eyes"]:
            if eye["patient_id"] != "patient_175":
                continue
            side = eye["eye"]
            for slot in ("top", "bottom"):
                for index, candidate in enumerate(eye[slot]["candidates"]):
                    if slot == "bottom" and candidate["modality"] != "OCT":
                        continue
                    poor = (side, slot, index) in {("OD", "bottom", 0), ("OS", "top", 1)}
                    expected_images[side, candidate["path"]] = (candidate.get("frame_index"), "差" if poor else "过关")
        self.assertEqual(len(details), 5)
        self.assertEqual({(r["眼别"], r["影像路径"]): (r["原始帧号"], r["图像质量"]) for r in details}, expected_images)
        self.assertEqual({(r["标注者"], r["本批患者编号"]) for r in details}, {(self.username, "patient_175")})

        self.page.locator("#choice-filter").select_option("indeterminate")
        expect(self.page.locator(".result-row")).to_have_count(1)
        self.page.locator(".task-review-link").click()
        expect(self.eye("OS").locator(".review-conclusion")).to_have_text("无法判断")
        expect(quality("OD", "bottom")).to_be_disabled()
        expect(quality("OD", "bottom")).to_have_attribute("aria-pressed", "true")
        left_images.select_option("1")
        expect(quality("OS", "top")).to_have_attribute("aria-pressed", "true")
        self.visit("patient_260")
        expect(self.eye("OS")).to_have_count(0)
        expect(self.eye("OD").locator(".choice-label")).to_have_count(4)
        expect(self.page.locator(".quality-toggle")).to_have_count(2)
        self.assert_image_heading_sizes("OD")

    def test_second_image_grades_survive_reload_review_and_both_exports(self):
        cases = [
            ("patient_175", "OS", "top", "SLO"),
            ("patient_179", "OS", "top", "彩照（CFP）"),
            ("patient_209", "OD", "bottom", "独立 OCT"),
        ]
        manifest = json.loads((ROOT / "data/BZK260824/eye_images.json").read_bytes())
        sources = {(eye["patient_id"], eye["eye"]): eye for eye in manifest["eyes"]}

        for patient, eye, slot_name, modality in cases:
            with self.subTest(patient=patient, eye=eye):
                self.visit(patient)
                slot = self.slot(eye, slot_name)
                selector = slot.locator(".candidate-select")
                grade = slot.locator(".quality-toggle")
                expect(selector.locator("option")).to_have_count(2)
                expect(selector).to_have_value("0")
                first = slot.locator(".slot-image").get_attribute("src")
                selector.select_option(index=1)
                expect(slot.locator(".slot-image")).not_to_have_attribute("src", first)
                expect(slot.locator(".source-name")).to_have_text(modality)
                grade.click()
                selector.select_option(index=0)
                expect(grade).to_have_attribute("aria-pressed", "false")
                expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
                self.page.reload()
                expect(grade).to_have_attribute("aria-pressed", "false")
                selector.select_option(index=1)
                expect(grade).to_have_attribute("aria-pressed", "true")
                for side in ("OD", "OS"):
                    self.toggle(side, "未见异常").click()
                self.page.locator("#complete-task").click()
                expect(self.page.locator("#patient-id")).not_to_have_text(patient)

        reviewed = self.download_workbook(self.page.locator("#export-reviewed").click, include_quality=True)
        self.open_named_page("/research?status=done")
        expect(self.page.locator(".result-row")).to_have_count(6)
        filtered = self.download_workbook(self.page.locator("#export-results").click, include_quality=True)
        self.assertEqual(reviewed, filtered)
        _, rows, details = reviewed
        self.assertTrue(all(row["模态"] in ("SLO", "彩照（CFP）", "独立 OCT") for row in details))
        for patient, eye, slot_name, modality in cases:
            with self.subTest(patient=patient, eye=eye, workbook=True):
                main = rows[patient, eye]
                column = "独立 OCT 各图质量" if slot_name == "bottom" else "彩照 / SLO 各图质量"
                self.assertEqual(main[column], "1/2 过关，2/2 差")
                candidates = [c for c in sources[patient, eye][slot_name]["candidates"] if c["modality"] != "OCTA"]
                self.assertEqual(len(candidates), 2)
                if slot_name == "bottom":
                    self.assertEqual([c["capture_date"] for c in candidates], ["2026-03-23", "2026-06-17"])
                    self.assertEqual([c["frame_index"] for c in candidates], [9, 9])
                images = [r for r in details if (r["本批患者编号"], r["眼别"], r["模态"]) == (patient, eye, modality)]
                self.assertEqual([r["候选序号"] for r in images], ["1/2", "2/2"])
                self.assertEqual([r["是否默认"] for r in images], ["是", "否"])
                self.assertEqual([r["图像质量"] for r in images], ["过关", "差"])
                self.assertEqual([r["影像路径"] for r in images], [c["path"] for c in candidates])
                self.assertEqual([r["原始帧号"] for r in images], [c.get("frame_index") for c in candidates])

                self.open_named_page(f"/?task={main['任务标识']}&mode=research")
                slot = self.slot(eye, slot_name)
                grade = slot.locator(".quality-toggle")
                expect(grade).to_be_disabled()
                for index, expected in enumerate(("false", "true")):
                    slot.locator(".candidate-select").select_option(index=index)
                    expect(grade).to_have_attribute("aria-pressed", expected)
                    digest = hashlib.sha256(images[index]["影像路径"].encode()).hexdigest()
                    expect(slot.locator(".slot-image")).to_have_attribute("src", re.compile(digest))

    def test_historical_oct_grades_keep_missing_second_acquisition_unrecorded(self):
        task_id = "BZK260824:patient_209:AMD"
        path = "眼底/patient_209/OCT/20260323_140942_右眼_12.00mm_辐射扫描/OCT_f0009.png"
        url = "/api/images/" + hashlib.sha256(path.encode()).hexdigest()
        old = {"OD": {"choice": "positive", "image_quality": {url: False}}, "OS": {"choice": "negative"}}
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES(?, ?, 1, 'done', ?)",
                       (self.username, task_id, json.dumps(old)))
        self.open_named_page(f"/?task={task_id}&mode=research")
        slot = self.slot("OD", "bottom")
        expect(slot.locator(".quality-toggle")).to_be_visible()
        slot.locator(".candidate-select").select_option(index=1)
        expect(slot.locator(".quality-unrecorded")).to_be_visible()
        self.open_named_page("/research?status=done")
        expect(self.page.locator(".result-row")).to_have_count(2)
        _, rows, images = self.download_workbook(self.page.locator("#export-results").click, include_quality=True)
        self.assertEqual(rows["patient_209", "OD"]["独立 OCT 各图质量"], "1/2 过关，2/2 未记录")
        self.assertEqual([r["图像质量"] for r in images if r["眼别"] == "OD" and r["模态"] == "独立 OCT"],
                         ["过关", "未记录"])

    def test_single_eye_disease_only_review(self):
        self.visit("patient_260")
        expect(self.eye("OS")).to_have_count(0)
        expect(self.fields("OD")).to_have_count(1)
        complete = self.page.locator("#complete-task")
        expect(complete).to_be_disabled()
        self.confirm_text("OD", "右眼词表外病种")
        complete.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
        self.visit("patient_260")
        expect(self.chips("OD")).to_have_text(["右眼词表外病种"])
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        saved = self.api.get(self.url + "/api/tasks/BZK260824:patient_260:DR").json()
        self.assertEqual(set(saved["answers"]), {"OD"})
        self.assertIsNone(saved["answers"]["OD"]["choice"])

    def test_viewer_mouse_gestures(self):
        page = self.page
        self.visit("patient_175")
        for slot_name, source, point in [
            ("top", "SLO", (3726, 1222)),  # Vessel bifurcation above and left of the optic disc.
            ("bottom", "独立 OCT", (384, 261)),
        ]:
            with self.subTest(source=source):
                if slot_name == "bottom":
                    page.locator("#research-link").click()
                    page.get_by_role("link", name="回看任务 1，patient_175", exact=True).first.click()
                    expect(page.get_by_text("阅片回看", exact=True)).to_be_visible()
                slot = self.slot("OD", slot_name)
                expect(slot.locator(".source-name")).to_have_text(source)
                slot.locator(".image-button").click()
                dialog = page.locator("#viewer")
                image = dialog.locator("#viewer-image")
                stage = dialog.locator("#viewer-stage")
                level = dialog.locator("#zoom-level")
                expect(dialog).to_be_visible()
                image.evaluate("img => img.decode()")
                fit = level.inner_text()
                dialog.locator("#zoom-in").click()
                # Move both native scroll axes into their travel ranges.
                stage.evaluate("s => s.scrollTo((s.scrollWidth-s.clientWidth)/2, (s.scrollHeight-s.clientHeight)/2)")
                def position():
                    return stage.evaluate("s => [s.scrollLeft, s.scrollTop]")
                def landmark():
                    return image.evaluate("""(img, [x, y]) => {
                        const r = img.getBoundingClientRect();
                        return [r.left + x * r.width / img.naturalWidth, r.top + y * r.height / img.naturalHeight];
                    }""", point)
                x, y = landmark()
                page.mouse.move(x, y)
                background = page.locator(".reading-room")
                background_top = background.evaluate("el => el.scrollTop")
                for delta in (-120, 120):
                    old = int(level.inner_text().rstrip("%"))
                    page.mouse.wheel(0, delta)
                    expect(level).not_to_have_text(f"{old}%")
                    new = int(level.inner_text().rstrip("%"))
                    self.assertGreater((old - new) * delta, 0)
                    lx, ly = landmark()
                    self.assertAlmostEqual(lx, x, delta=2)
                    self.assertAlmostEqual(ly, y, delta=2)
                self.assertEqual(background.evaluate("el => el.scrollTop"), background_top)

                left, top = position()
                page.mouse.down()
                page.mouse.move(x - 45, y - 33, steps=4)
                page.mouse.up()
                moved = position()
                self.assertAlmostEqual(moved[0], left + 45, delta=1)
                self.assertAlmostEqual(moved[1], top + 33, delta=1)
                page.mouse.move(x + 30, y + 25)
                self.assertEqual(position(), moved)

                stage.evaluate("s => s.scrollTo(0, 0)")
                page.mouse.down()
                page.mouse.move(x + 70, y + 60)
                page.mouse.up()
                self.assertEqual(position(), [0, 0])
                dialog.locator("#zoom-original").click()
                expect(level).to_have_text("100%")
                dialog.locator("#zoom-out").click()
                expect(level).not_to_have_text("100%")
                dialog.locator("#zoom-in").click()
                expect(level).to_have_text("100%")
                dialog.locator("#zoom-fit").click()
                expect(level).to_have_text(fit)
                if slot_name == "top":
                    page.keyboard.press("Escape")
                else:
                    page.mouse.click(2, 2)  # Modal backdrop.
                expect(dialog).to_be_hidden()
                expect(page.locator("#patient-id")).to_have_text("patient_175")

    def test_default_oct_and_fundus_candidates(self):
        # Pin the displayed source paths, since both OD acquisitions in patient_209 use frame 9.
        default_scans = {
            "patient_175": {"OD": "20251219_100702_右眼_12.00mm_辐射扫描",
                            "OS": "20251219_100947_左眼_12.00mm_辐射扫描"},
            "patient_209": {"OD": "20260323_140942_右眼_12.00mm_辐射扫描"},
        }
        for patient, scans in default_scans.items():
            self.visit(patient)
            for eye, scan in scans.items():
                with self.subTest(patient=patient, eye=eye):
                    path = f"眼底/{patient}/OCT/{scan}/OCT_f0009.png"
                    url = "/api/images/" + hashlib.sha256(path.encode()).hexdigest()
                    bottom = self.slot(eye, "bottom")
                    selector = bottom.locator(".candidate-select")
                    if patient == "patient_209":
                        expect(selector).to_be_visible()
                        expect(selector.locator("option")).to_have_count(2)
                    else:
                        expect(selector).to_be_hidden()
                    expect(bottom.locator("option").filter(has_text="OCTA")).to_have_count(0)
                    expect(bottom.locator(".source-name")).to_have_text("独立 OCT")
                    expect(bottom.locator(".slot-frame")).to_have_text("帧号 9")
                    expect(bottom.locator(".slot-image")).to_have_attribute("src", url)
                    self.check_image(eye, "bottom")
                    bottom.locator(".image-button").click()
                    expect(self.page.locator("#viewer-image")).to_have_attribute("src", url)
                    self.page.locator("#viewer-image").evaluate("img => img.decode()")
                    self.page.locator("#zoom-original").click()
                    expect(self.page.locator("#zoom-level")).to_have_text("100%")
                    self.page.keyboard.press("Escape")
            expect(self.page.locator("#task-status")).to_have_text("未标注")
        expect(self.slot("OD", "top").locator(".source-name")).to_have_text("彩照（CFP）")

        self.visit("patient_175")
        top = self.slot("OS", "top")
        selector = top.locator(".candidate-select")
        expect(selector.locator("option")).to_have_count(2)
        first_src = top.locator(".slot-image").get_attribute("src")
        selector.select_option(index=1)
        expect(top.locator(".slot-image")).not_to_have_attribute("src", first_src)
        expect(top.locator(".source-name")).to_have_text("SLO")
        self.check_image("OS", "top")

    def test_04_filter_and_review(self):
        self.visit("patient_175")
        expect(self.page.locator("#prev-task")).to_be_disabled()
        self.page.locator("#next-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_176")
        self.visit("patient_260")
        number = self.page.locator("#task-number")
        full_number = self.page.locator('.task-row[aria-current="true"] .row-number').inner_text()
        expect(number).to_have_text(full_number)
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.toggle("OD", "未见异常").click()
        # Immediate navigation must persist the last choice.
        self.page.locator("#prev-task").click()
        expect(self.page.locator("#patient-id")).not_to_have_text("patient_260")
        self.page.locator("#status-filter").select_option(label="标注中")
        expect(self.page.locator(".task-row")).to_have_count(1)
        self.page.locator(".task-row").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(number).to_have_text("1")
        expect(self.toggle("OD", "未见异常")).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#prev-task")).to_be_disabled()
        expect(self.page.locator("#next-task")).to_be_disabled()
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(self.page.locator("#status-filter option:checked")).to_have_text("标注中")
        expect(self.page.locator(".task-row")).to_have_count(0)
        expect(number.locator("..")).to_be_hidden()
        expect(self.toggle("OD", "未见异常")).to_have_attribute("aria-pressed", "true")
        self.page.locator("#status-filter").select_option(label="已标注")
        expect(self.page.locator(".task-row")).to_have_count(1)
        expect(number).to_be_visible()
        expect(number).to_have_text("1")
        self.page.locator(".task-row").click()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        self.page.reload()
        self.visit("patient_260")
        expect(number).to_have_text(full_number)
        expect(self.toggle("OD", "未见异常")).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#task-status")).to_have_text("已标注")

    def test_05_active_draft_in_filtered_list(self):
        self.visit("patient_187")
        self.page.locator("#status-filter").select_option(label="未标注")
        self.eye("OD").get_by_text("DR阳性", exact=True).click()
        expect(self.page.locator("#task-status")).to_have_text("标注中")
        expect(self.page.locator('.task-row[data-patient="patient_187"]')).to_have_count(0)
        expect(self.eye("OS")).to_be_visible()
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.page.locator("#next-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_188")


    def test_stage3_bilateral_answers_require_both_eyes(self):
        self.visit("patient_175")
        complete = self.page.locator("#complete-task")
        expect(complete).to_be_disabled()
        self.toggle("OD", "DR阴性").click()
        expect(complete).to_be_disabled()
        self.fields("OS").first.fill("　 ")
        expect(complete).to_be_disabled()
        self.toggle("OS", "未见异常").click()
        expect(complete).to_be_enabled()
        self.toggle("OD", "DR阴性").click()
        expect(complete).to_be_disabled()
        self.confirm_text("OD", "前膜")
        expect(complete).to_be_enabled()
        with self.page.expect_response(lambda r: r.request.method == "PUT"
                                       and r.url.endswith("/review")
                                       and r.request.post_data_json["complete"]) as saved:
            complete.click()
        self.assertTrue(saved.value.ok)
        self.assertEqual(saved.value.json()["status"], "done")

    def test_stage3_only_visible_eye_requires_an_answer(self):
        self.visit("patient_310")
        expect(self.eye("OS")).to_have_count(0)
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.toggle("OD", "未见异常").click()
        expect(self.page.locator("#complete-task")).to_be_enabled()

    def test_stage3_unsent_edit_survives_reload_and_navigation(self):
        self.visit("patient_197")
        note = self.fields("OD").first
        self.confirm_text("OD", "原草稿")
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")

        # Stall writes in this document only. The next load can reach the real server.
        self.page.evaluate("""() => {
            const send = window.fetch.bind(window);
            window.heldWrites = 0;
            window.fetch = (url, options) => {
                if (options?.method === 'PUT' && String(url).endsWith('/review')) {
                    window.heldWrites++;
                    return new Promise(() => {});
                }
                return send(url, options);
            };
        }""")
        self.eye("OS").get_by_role("button", name=re.compile("阴性$")).click()
        self.page.wait_for_function("window.heldWrites === 1")
        self.page.on("dialog", lambda dialog: dialog.accept())

        self.confirm_text("OD", "右眼补记")
        # Confirm a tag and reload in one event-loop turn while an older write is pending.
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            note.evaluate("""field => {
                field.value = '刷新前最后一笔';
                field.dispatchEvent(new Event('input', {bubbles: true}));
                field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                location.reload();
            }""")
        expect(self.page.locator("#patient-id")).to_have_text("patient_197")
        expect(self.eye("OD").locator("button[aria-pressed=true]")).to_have_count(0)
        expect(self.chips("OD")).to_have_text(["原草稿", "右眼补记", "刷新前最后一笔"])
        expect(self.eye("OS").get_by_role("button", name=re.compile("阴性$"))).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        task_id = self.page.locator(".task-row[aria-current=true]").get_attribute("data-task")
        detail_url = self.url + "/api/tasks/" + task_id
        persisted = self.api.get(detail_url).json()
        self.assertEqual(persisted["status"], "draft")
        self.assertEqual(persisted["answers"]["OD"]["disease_tags"], ["原草稿", "右眼补记", "刷新前最后一笔"])
        self.assertEqual(persisted["answers"]["OS"]["choice"], "negative")

        self.remove_tag("OD", "原草稿")
        self.confirm_text("OD", "切换前补记")
        self.page.locator(".task-row[data-patient=patient_201]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_201")
        self.page.locator(".task-row[data-patient=patient_197]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_197")
        expect(self.chips("OD")).to_have_text(["右眼补记", "刷新前最后一笔", "切换前补记"])
        expect(self.eye("OS").get_by_role("button", name=re.compile("阴性$"))).to_have_attribute("aria-pressed", "true")
        self.assertEqual(self.api.get(detail_url).json()["answers"]["OD"]["disease_tags"][2], "切换前补记")

    def seed_review(self, task, *, complete):
        endpoint = f"{self.url}/api/tasks/{task['id']}"
        data = self.api.get(endpoint).json()
        answers = {side: {"choice": "negative", "disease_tags": ["", "", ""]} for side in data["eyes"]}
        response = self.api.put(endpoint + "/review", data={
            "answers": answers, "complete": complete, "revision": data["revision"],
        })
        self.assertEqual(response.status, 200)

    def test_review_opens_next_list_row_in_every_status(self):
        destination = "BZK260824:patient_176:BRVO"
        endpoint = f"{self.url}/api/tasks/{destination}"
        for status, source_choice in [("未标注", "DR阳性"), ("标注中", "DR阴性"), ("已标注", "DR阳性")]:
            with self.subTest(status=status):
                if status != "未标注":
                    self.seed_review({"id": destination}, complete=status == "已标注")
                before = self.api.get(endpoint).json()
                self.visit("patient_175")
                self.toggle("OD", source_choice).click()
                self.toggle("OS", source_choice).click()
                self.page.locator("#complete-task").click()

                expect(self.page.locator("#patient-id")).to_have_text("patient_176")
                expect(self.page.locator(".task-row[aria-current=true]")).to_have_attribute("data-task", destination)
                expect(self.page.locator("#task-status")).to_have_text(status)
                expect(self.page.locator(".task-row[data-patient=patient_175] .row-status")).to_have_text("已标注")
                expect(self.page.locator(".task-row[data-patient=patient_178] .row-status")).to_have_text("未标注")
                for side in ("OD", "OS"):
                    expect(self.toggle(side, "BRVO阴性")).to_have_attribute(
                        "aria-pressed", "false" if status == "未标注" else "true")
                after = self.api.get(endpoint).json()
                for key in ("status", "answers", "revision"):
                    self.assertEqual(after[key], before[key])

    def test_review_opens_next_row_visible_in_filter_when_clicked(self):
        for task in ("BZK260824:patient_178:AMD", "BZK260824:patient_175:DR"):
            self.seed_review({"id": task}, complete=False)
        self.visit("patient_175")
        self.page.locator("#status-filter").select_option(label="标注中")
        matches = self.page.locator(".task-row .row-patient")
        expect(matches).to_have_text(["patient_175", "patient_178"])

        # A concurrent draft will move to the top of the refreshed list.
        self.seed_review({"id": "BZK260824:patient_176:BRVO"}, complete=False)
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_178")
        expect(self.page.locator("#task-status")).to_have_text("标注中")
        expect(self.page.locator("#status-filter option:checked")).to_have_text("标注中")
        expect(matches).to_have_text(["patient_176", "patient_178"])
        expect(self.page.locator(".task-row[aria-current=true]")).to_have_attribute("data-patient", "patient_178")
        expect(self.toggle("OD", "AMD阴性")).to_have_attribute("aria-pressed", "true")

    def test_stage3_last_row_stays_after_failed_save_and_retry(self):
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        self.visit(tasks[-1]["patient_id"])
        for side in ("OD", "OS"):
            self.eye(side).get_by_text("PM-CNV阴性", exact=True).click()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        endpoint = "**/api/tasks/*/review"
        # Simulate a failed completion and verify that the saved draft can be retried.
        self.page.route(endpoint, lambda route: route.fulfill(status=503, body=""))
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#save-state")).to_contain_text("保存失败")
        expect(self.page.locator("#patient-id")).to_have_text(tasks[-1]["patient_id"])
        expect(self.page.locator("#task-status")).to_have_text("标注中")
        self.page.unroute(endpoint)
        self.page.get_by_role("button", name="重试保存").click()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.page.locator("#patient-id")).to_have_text(tasks[-1]["patient_id"])
        expect(self.page.locator("#save-state")).to_have_text("审核已完成")
        expect(self.page.locator("#count-completed")).to_have_text("1")
        expect(self.page.locator("#next-task")).to_be_disabled()
        stored = self.api.get(f"{self.url}/api/tasks/{tasks[-1]['id']}").json()
        self.assertEqual(stored["status"], "done")
        self.assertTrue(all(answer["choice"] == "negative" for answer in stored["answers"].values()))

    def test_stage3_lost_completion_acknowledgement(self):
        self.visit("patient_260")
        self.eye("OD").get_by_text("DR阴性", exact=True).click()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")

        # Let the actual PUT commit, then reject its response in the same
        # browser fetch chain that the editor uses, before it can read the receipt.
        self.page.evaluate("""() => {
            const fetch = window.fetch.bind(window);
            window.lostCompletionReply = false;
            window.fetch = async (url, options) => {
                const response = await fetch(url, options);
                if (!window.lostCompletionReply && response.ok && options?.method === 'PUT' &&
                        String(url).endsWith('/review') && JSON.parse(options.body).complete) {
                    window.lostCompletionReply = true;
                    throw new TypeError('模拟完成回执丢失');
                }
                return response;
            };
        }""")
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
        self.assertTrue(self.page.evaluate("window.lostCompletionReply"))
        expect(self.page.locator("#count-completed")).to_have_text("1")
        self.visit("patient_260")
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.toggle("OD", "DR阴性")).to_have_attribute("aria-pressed", "true")

    def test_stage3_reload_preserves_newer_server_review(self):
        self.visit("patient_260")
        endpoint = f"{self.url}/api/tasks/BZK260824:patient_260:DR"
        self.page.route("**/api/tasks/*/review", lambda route: route.abort("failed"))
        self.eye("OD").get_by_text("DR阳性", exact=True).click()
        expect(self.page.locator("#save-state")).to_contain_text("保存失败")
        self.page.unroute("**/api/tasks/*/review")
        remote = {"OD": {"choice": "negative", "disease_tags": ["另一窗口的病种", "", ""]}}
        result = self.api.put(endpoint + "/review", data={
            "answers": remote, "revision": 0, "complete": True,
        })
        self.assertTrue(result.ok)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.reload()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.toggle("OD", "DR阴性")).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#save-state")).to_contain_text("阳性")
        self.assertEqual(self.api.get(endpoint).json()["answers"]["OD"]["disease_tags"], remote["OD"]["disease_tags"])

    def test_named_tab_recovers_older_answer_format_without_erasing_newer_note(self):
        self.visit("patient_260")
        task_id = "BZK260824:patient_260:DR"
        endpoint = self.url + "/api/tasks/" + task_id
        cache_key = self.draft_key(task_id)

        def set_legacy_cache(revision, status, old_choice, choice):
            self.page.evaluate("""([key, revision, status, oldChoice, choice]) => {
                const pack = choice => JSON.stringify({OD: {choice, note: ''}});
                sessionStorage.setItem(key, JSON.stringify({
                    revision, status, base: pack(oldChoice), sent: [pack(choice)], latest: pack(choice)
                }));
            }""", [cache_key, revision, status, old_choice, choice])

        set_legacy_cache(0, "new", None, "positive")
        self.page.reload()
        expect(self.toggle("OD", "DR阳性")).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        draft = self.api.get(endpoint).json()
        self.assertEqual(draft["answers"]["OD"]["doctor_note"], "")

        set_legacy_cache(draft["revision"], "draft", "positive", "negative")
        remote = {"OD": {"choice": "negative", "disease_tags": ["另一窗口的病种", "", ""]}}
        response = self.api.put(endpoint + "/review", data={
            "answers": remote, "revision": draft["revision"], "complete": False,
        })
        self.assertTrue(response.ok)
        self.page.reload()
        expect(self.chips("OD")).to_have_text(["另一窗口的病种"])
        expect(self.page.locator("#save-state")).to_contain_text("核对")
        self.assertEqual(self.api.get(endpoint).json()["answers"]["OD"]["disease_tags"], remote["OD"]["disease_tags"])

    def test_stage3_complete_last_outstanding_task(self):
        tasks = self.api.get(self.url + "/api/tasks").json()["tasks"]
        for task in tasks[:-1]:
            self.seed_review(task, complete=True)
        self.visit(tasks[-1]["patient_id"])
        for side in ("OD", "OS"):
            self.eye(side).get_by_text("PM-CNV阴性", exact=True).click()
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#save-state")).to_have_text("全部任务已审核完成")
        expect(self.page.locator("#patient-id")).to_have_text(tasks[-1]["patient_id"])
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.page.locator("#count-completed")).to_have_text(str(len(tasks)))
        expect(self.page.locator("#complete-task")).to_be_disabled()

    def download_workbook(self, trigger, page=None, *, include_quality=False):
        with (page or self.page).expect_download() as pending:
            trigger()
        download = pending.value
        self.assertTrue(download.suggested_filename.endswith(".xlsx"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.xlsx"
            download.save_as(path)
            book = load_workbook(path, data_only=False, read_only=True)
            try:
                if include_quality:
                    detail = iter(book["图像质量明细"].values)
                    header = next(detail)
                    quality_rows = [dict(zip(header, values)) for values in detail]
                rows = iter(book["逐眼审核结果"].rows)
                columns = [cell.value for cell in next(rows)]
                records = []
                for cells in rows:
                    self.assertFalse(any(cell.data_type == "f" for cell in cells),
                                     "导出的逐眼记录中包含可执行的 Excel 公式")
                    records.append(dict(zip(columns, (cell.value for cell in cells))))
            finally:
                book.close()
        keys = [(row["本批患者编号"], row["眼别"]) for row in records]
        self.assertEqual(len(keys), len(set(keys)), "逐眼导出出现重复行")
        main = columns, dict(zip(keys, records))
        return (*main, quality_rows) if include_quality else main

    def research_download(self):
        _, rows = self.download_workbook(self.page.locator("#export-results").click)
        return rows

    def test_legacy_other_preserved_after_new_clinician_review(self):
        task_id = "BZK260824:patient_260:DR"
        old = {"OD": {"choice": "other", "note": "原其他说明", "doctor_note": "原医生备注",
                      "selected_labels": ["旧推荐标签"]}}
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES(?, ?, 1, 'done', ?)",
                       (self.username, task_id, json.dumps(old)))
        self.open_named_page(f"/?task={task_id}&mode=research")
        expect(self.eye("OD").locator(".quality-unrecorded:visible")).to_have_count(2)
        self.open_named_page("/research?status=done")
        expect(self.page.locator(".result-row")).to_have_count(1)
        _, historical, images = self.download_workbook(self.page.locator("#export-results").click, include_quality=True)
        historical_eye = historical["patient_260", "OD"]
        self.assertEqual((historical_eye["上排默认图质量"], historical_eye["下排默认图质量"]), ("未记录", "未记录"))
        self.assertEqual([item["图像质量"] for item in images], ["未记录", "未记录"])
        for column in ("彩照 / SLO 各图质量", "独立 OCT 各图质量"):
            self.assertEqual(historical_eye[column], "1/1 未记录")
        self.visit("patient_260")
        for field in self.fields("OD").all():
            expect(field).to_have_value("")
        expect(self.page.locator("#complete-task")).to_be_disabled()
        tags = ["Macular Hole", "Macular Edema", "第三框自填病种"]
        for tag in tags:
            self.confirm_text("OD", tag)
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
        reviewed = self.download_workbook(self.page.locator("#export-reviewed").click)
        self.open_named_page("/research?choice=disease_only&status=done")
        result = self.page.locator("#result-rows .result-row")
        expect(result).to_have_count(1)
        expect(result.locator(".conclusion")).to_have_text("仅填写病种")
        columns, rows = self.download_workbook(self.page.locator("#export-results").click)
        self.assertEqual((columns, rows), reviewed)
        self.assertEqual(columns, [
            "任务序号", "本批患者编号", "目标疾病", "眼别", "医生结论", "任务审核状态", "审核参与情况",
            "上排默认影像来源", "下排默认影像来源", "上排默认图质量", "下排默认图质量",
            "彩照 / SLO 各图质量", "独立 OCT 各图质量", "上排默认影像路径", "下排默认影像路径",
            "上排默认拍摄日期", "下排默认拍摄日期", "下排默认原始帧号", "任务标识",
            "额外病种标签", "标注者", "最终组别", "最终患者编号",
        ])
        self.assertEqual(set(rows), {("patient_260", "OD")})
        row = rows["patient_260", "OD"]
        self.assertEqual(row["医生结论"], "仅填写病种")
        self.assertEqual(row["额外病种标签"], ",".join(tags))
        result.locator(".task-review-link").click()
        eye = self.eye("OD")
        expect(eye.locator(".review-conclusion")).to_have_text("仅填写病种")
        expect(eye.locator(".review-disease-tags span")).to_have_text(tags)
        expect(eye.locator(".review-legacy-choice")).to_have_text("其他")
        expect(eye.locator(".review-other-note")).to_have_text("原其他说明")
        expect(eye.locator(".review-doctor-note")).to_have_text("原医生备注")
        expect(eye.locator(".review-selected-labels")).to_have_text("旧推荐标签")

    def test_stage4_trials_filters_and_downloaded_workbook(self):
        legacy = {"OD": {"choice": "positive", "note": "", "doctor_note": "=对照\n上次影像"},
                  "OS": {"choice": "other", "note": "前膜", "doctor_note": "左眼随访"}}
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(annotator, task_id, revision, status, answers) VALUES(?, ?, 1, 'done', ?)",
                       (self.username, "BZK260824:patient_187:DR", json.dumps(legacy)))
        cases = {
            "patient_187": ("已标注", {"OD": ("positive", []), "OS": ("other", [])}),
            "patient_188": ("标注中", {"OS": ("negative", ["左眼核对"])}),
            "patient_260": ("已标注", {"OD": (None, ["=词表外病种"])}),
            "patient_233": ("已标注", {"OD": ("negative", ["参考结构帧"]), "OS": ("positive", [])}),
            "patient_310": ("标注中", {"OD": (None, ["下次复查"])}),
        }
        for patient, (status, answers) in cases.items():
            with self.subTest(patient=patient):
                self.visit(patient)
                expect(self.page.locator(".eye-card")).to_have_count(len(answers))
                for side, (choice, tags) in answers.items():
                    for slot in ("top", "bottom"):
                        self.check_image(side, slot)
                    if patient == "patient_187":
                        continue
                    if choice:
                        label = "阳性" if choice == "positive" else "阴性"
                        self.eye(side).get_by_role("button", name=re.compile(label + "$")).click()
                    for tag in tags:
                        self.confirm_text(side, tag)
                if patient == "patient_187":
                    continue
                if status == "已标注":
                    self.page.locator("#complete-task").click()
                    expect(self.page.locator("#patient-id")).not_to_have_text(patient)
                else:
                    expect(self.page.locator("#save-state")).to_have_text("草稿已保存")

        list_fields = self.task_list_fields()
        self.page.locator("#research-link").click()
        expect(self.page.locator("#result-count")).to_contain_text("212")
        reviewed = self.page.locator(".result-row[data-patient=patient_187][data-eye=OS]")
        expect(reviewed.locator("td[data-col='其他说明']")).to_have_text("前膜")
        expect(reviewed.locator("td[data-col='医生备注']")).to_have_text("左眼随访")
        all_rows = self.research_download()

        directory = ROOT / "data/BZK260824"
        tasks = json.loads((directory / "tasks.json").read_text())["tasks"]
        sources = json.loads((directory / "eye_images.json").read_text())["eyes"]
        eyes = {(entry["task_id"], entry["eye"]): entry for entry in sources}
        self.assertEqual(len(all_rows), 212)
        self.assertEqual(len(eyes), 276)
        titles = {"positive": "阳性", "negative": "阴性"}
        modalities = {"CFP": "彩照（CFP）", "SLO": "SLO", "OCT": "独立 OCT", "OCTA": "OCTA 结构 B 扫描"}
        for task in tasks:
            patient = task["patient_id"]
            status, answers = cases.get(patient, ("未标注", {}))
            disease = "PM-CNV" if task["target_disease"] == "CNV" else task["target_disease"]
            for side in task["eyes"]:
                with self.subTest(exported_patient=patient, eye=side):
                    source = eyes[task["task_id"], side]
                    if (not source["top"]["candidates"]
                            or not any(c["modality"] == "OCT" for c in source["bottom"]["candidates"])):
                        self.assertNotIn((patient, side), all_rows)
                        continue
                    row = all_rows[patient, side]
                    self.assertEqual(row["任务标识"], task["task_id"])
                    self.assertEqual((row["任务序号"], row["本批患者编号"]), list_fields[task["task_id"]])
                    self.assertEqual(row["目标疾病"], disease)
                    self.assertEqual(row["任务审核状态"], status)
                    self.assertEqual(row["审核参与情况"], "参与审核")
                    choice, tags = answers.get(side, (None, []))
                    if choice in titles:
                        conclusion = disease + titles[choice]
                    elif choice == "other":
                        conclusion = "其他"
                    else:
                        conclusion = "仅填写病种" if any(tags) else None
                    self.assertEqual(row["医生结论"], conclusion)
                    self.assertEqual(row["额外病种标签"] or "", ",".join(tags))
                    for position, prefix in [("top", "上排"), ("bottom", "下排")]:
                        slot = eyes[task["task_id"], side][position]
                        candidate = slot["candidates"][slot["default_index"]] if slot["candidates"] else {}
                        source = modalities[candidate["modality"]] if candidate else slot["missing_reason"]
                        self.assertEqual(row[prefix + "默认影像来源"] or "", source or "")
                        self.assertEqual(row[prefix + "默认影像路径"] or "", candidate.get("path", ""))
                        self.assertEqual(row[prefix + "默认拍摄日期"] or "", candidate.get("capture_date") or "")
                        if position == "bottom":
                            self.assertEqual(row["下排默认原始帧号"], candidate.get("frame_index"))

        # The same three-way intersection controls the visible grid and the real XLSX.
        for field, value in (("disease", "PM-CNV"), ("status", "done"), ("choice", "negative")):
            self.page.locator(f"#{field}-filter").select_option(value)
        result = self.page.locator("#result-rows .result-row")
        expect(result).to_have_count(1)
        expect(result).to_have_attribute("data-patient", "patient_233")
        expect(result).to_have_attribute("data-eye", "OD")
        expect(result.locator(".initial-label")).to_have_text("无PM-CNV")
        expect(result.locator(".conclusion")).to_have_text("PM-CNV阴性")
        expect(result.locator(".disease-tag-text")).to_contain_text("参考结构帧")
        key = ("patient_233", "OD")
        trace = result.locator(".source-trace")
        trace.locator("summary").click()
        expect(trace.locator(".top-source")).to_have_text("彩照（CFP）")
        expect(trace.locator(".bottom-source")).to_have_text("独立 OCT")
        expect(trace.locator(".bottom-path")).to_have_text(all_rows[key]["下排默认影像路径"])
        expect(trace.locator(".frame-index")).to_have_text(str(all_rows[key]["下排默认原始帧号"]))
        self.assertEqual(self.research_download(), {key: all_rows[key]})

        self.page.locator("#status-filter").select_option("draft")
        self.page.locator("#choice-filter").select_option("disease_only")
        expect(result).to_have_count(1)
        expect(result).to_have_attribute("data-patient", "patient_310")
        expect(result).to_have_attribute("data-eye", "OD")
        key = ("patient_310", "OD")
        self.assertEqual(self.research_download(), {key: all_rows[key]})

        # Completing this task in another window changes this exact filtered result.
        download_link = self.page.locator("#export-results")
        export_url = download_link.evaluate("link => link.href")
        self.assertIn("snapshot", parse_qs(urlsplit(export_url).query))
        self.seed_review({"id": all_rows[key]["任务标识"]}, complete=True)
        self.assertEqual(self.api.get(export_url).status, 409)
        download_link.click()
        expect(self.page.locator("#research-error")).to_be_visible()
        self.page.locator("#retry-load").click()
        expect(self.page.locator("#result-count")).to_contain_text("共 0 眼")
        expect(result).to_have_count(0)
        self.assertEqual(self.research_download(), {})

    def test_stage4_readonly_review_preserves_filters_and_local_draft(self):
        self.visit("patient_260")
        eye = self.eye("OD")
        expect(self.page.locator("#research-link")).to_have_text("标注结果")
        self.confirm_text("OD", "右眼备注")
        # Open results in the same turn as the last confirmation to exercise the flush.
        self.fields("OD").first.evaluate("""field => {
            field.value = '服务器已保存';
            field.dispatchEvent(new Event('input', {bubbles: true}));
            field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            document.querySelector('#research-link').click();
        }""")
        expect(self.page.get_by_role("heading", level=1)).to_have_text("标注结果")
        expect(self.page.locator("#result-count")).to_contain_text("212")
        task_id = "BZK260824:patient_260:DR"
        endpoint = self.url + "/api/tasks/" + task_id
        persisted = self.api.get(endpoint).json()
        self.assertEqual(persisted["answers"]["OD"]["disease_tags"], ["右眼备注", "服务器已保存"])
        for field, value in (("disease", "DR"), ("status", "draft"), ("choice", "disease_only")):
            self.page.locator(f"#{field}-filter").select_option(value)
        result = self.page.locator("#result-rows .result-row")
        expect(result).to_have_count(1)
        expect(result.locator(".disease-tag-text")).to_contain_text("服务器已保存")
        filters = {"disease": ["DR"], "status": ["draft"], "choice": ["disease_only"]}
        link = result.locator(".task-review-link")
        link_params = parse_qs(urlsplit(link.get_attribute("href")).query)
        self.assertEqual(link_params, dict(filters, task=[task_id], mode=["research"]))

        # A tab may hold a newer unsent local answer. Read-only access must never
        # restore, write, or remove it, even if its revision is still current.
        cache_key = self.draft_key(task_id)
        cache = self.page.evaluate("""([key, task]) => {
            const pack = a => JSON.stringify(a);
            const local = structuredClone(task.answers);
            local.OD.disease_tags[0] = '本地尚未上传';
            const record = JSON.stringify({revision: task.revision, status: task.status,
                base: pack(task.answers), latest: pack(local), sent: []});
            sessionStorage.setItem(key, record);
            return record;
        }""", [cache_key, persisted])
        writes = []
        self.page.on("request", lambda req: writes.append(req.url) if req.method == "PUT" else None)
        link.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(self.page.get_by_text("阅片回看", exact=True)).to_be_visible()
        expect(eye.locator(".review-conclusion")).to_have_text("仅填写病种")
        expect(eye.locator(".review-disease-tags")).to_contain_text("右眼备注")
        expect(eye.locator(".review-disease-tags")).to_contain_text("服务器已保存")
        expect(eye.locator("input,textarea")).to_have_count(0)
        expect(self.page.locator("#complete-task")).to_be_hidden()
        expect(self.eye("OS")).to_have_count(0)
        expect(self.page.get_by_text("左眼（OS） · 无影像、未参与审核", exact=True)).to_have_count(0)
        self.check_image("OD", "bottom")
        self.slot("OD", "bottom").locator(".image-button").click()
        expect(self.page.locator("#viewer")).to_be_visible()
        self.page.keyboard.press("Escape")
        self.page.locator("#research-link").click()
        expect(result).to_have_count(1)
        for field, values in filters.items():
            expect(self.page.locator(f"#{field}-filter")).to_have_value(values[0])
        self.assertEqual(self.page.evaluate("key => sessionStorage.getItem(key)", cache_key), cache)
        self.assertEqual(writes, [])
        latest = self.api.get(endpoint).json()
        self.assertEqual((latest["revision"], latest["answers"]), (persisted["revision"], persisted["answers"]))


    def test_reviewed_export_matches_research_under_all_four_queue_filters(self):
        # Distinct populations exercise each queue filter; only two patients are completed.
        for patient, complete in [("patient_187", True), ("patient_260", True), ("patient_180", False)]:
            self.seed_review({"id": f"BZK260824:{patient}:DR"}, complete=complete)
        self.open_named_page("/research?status=done")
        expect(self.page.locator("#result-count")).to_contain_text("共 3 眼")
        columns, reference = self.download_workbook(self.page.locator("#export-results").click)
        self.assertEqual(set(reference), {("patient_187", "OD"), ("patient_187", "OS"), ("patient_260", "OD")})
        self.assertEqual({r["任务审核状态"] for r in reference.values()}, {"已标注"})

        self.visit("patient_187")
        select = self.page.locator("#status-filter")
        export = self.page.locator("button#export-reviewed")
        for label, queue_size, patient in [
            ("全部状态", 113, "patient_187"), ("未标注", 110, "patient_175"),
            ("标注中", 1, "patient_180"), ("已标注", 2, "patient_260"),
        ]:
            with self.subTest(queue=label):
                select.select_option(label=label)
                expect(self.page.locator(".task-row")).to_have_count(queue_size)
                expect(self.page.locator("#patient-id")).to_have_text(patient)
                original_url = self.page.url
                exported_columns, rows = self.download_workbook(export.click)
                self.assertEqual(exported_columns, columns)
                self.assertEqual(list(rows.items()), list(reference.items()))
                self.assertEqual(self.page.url, original_url)
                expect(self.page.locator("#patient-id")).to_have_text(patient)
                expect(select.locator("option:checked")).to_have_text(label)

    def test_reviewed_export_flushes_edits_blocks_on_error_and_retries(self):
        for patient in ("patient_187", "patient_260"):
            self.seed_review({"id": f"BZK260824:{patient}:DR"}, complete=True)
        export = self.page.locator("button#export-reviewed")
        select = self.page.locator("#status-filter")

        def edit_then_export(text):
            # Confirm the label and export within the same JS turn.
            self.fields("OD").first.evaluate("""(field, note) => {
                field.value = note;
                field.dispatchEvent(new Event('input', {bubbles: true}));
                field.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
                document.querySelector('#export-reviewed').click();
            }""", text)

        self.visit("patient_187")
        select.select_option(label="已标注")
        expect(self.page.locator(".task-row")).to_have_count(2)
        columns, rows = self.download_workbook(lambda: edit_then_export("导出前补记"))
        self.assertEqual(set(rows), {("patient_260", "OD")})
        expect(self.page.locator("#patient-id")).to_have_text("patient_187")
        expect(select.locator("option:checked")).to_have_text("已标注")
        first = self.api.get(self.url + "/api/tasks/BZK260824:patient_187:DR").json()
        self.assertEqual((first["status"], first["answers"]["OD"]["disease_tags"][0]), ("draft", "导出前补记"))

        self.page.locator(".task-row[data-patient=patient_260]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        attempted_exports, downloads = [], []
        self.page.on("request", lambda r: attempted_exports.append(r.url) if "/export.xlsx" in r.url else None)
        self.page.on("download", lambda d: downloads.append(d.suggested_filename))
        failed = "**/api/tasks/*/review"
        self.page.route(failed, lambda route: route.fulfill(status=503, body=""))
        edit_then_export("重试后保存")
        expect(self.page.locator("#save-state")).to_contain_text("保存失败")
        expect(self.page.locator("#export-feedback")).to_contain_text("保存失败")
        self.assertEqual((attempted_exports, downloads), ([], []))
        endpoint = self.url + "/api/tasks/BZK260824:patient_260:DR"
        self.assertEqual(self.api.get(endpoint).json()["status"], "done")
        self.page.unroute(failed)
        self.assertEqual(self.download_workbook(export.click), (columns, {}))
        second = self.api.get(endpoint).json()
        self.assertEqual((second["status"], second["answers"]["OD"]["disease_tags"][0]), ("draft", "重试后保存"))
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(select.locator("option:checked")).to_have_text("已标注")

        # Open an actually empty queue (rather than the just-edited task pinned at right).
        select.select_option(label="全部状态")
        expect(self.page.locator(".task-row")).to_have_count(113)
        select.select_option(label="已标注")
        expect(self.page.locator("#detail-empty")).to_be_visible()
        expect(self.page.locator(".task-row")).to_have_count(0)
        self.assertEqual(self.download_workbook(export.click), (columns, {}))
        expect(self.page.locator("#detail-empty")).to_be_visible()
        expect(select.locator("option:checked")).to_have_text("已标注")


if __name__ == "__main__":
    unittest.main(verbosity=2)
