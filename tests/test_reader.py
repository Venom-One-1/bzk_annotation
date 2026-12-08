"""Browser acceptance for the reading workstation. Uses an isolated SQLite file."""

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, build_opener

from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


class ReadingWorkstation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.test_db = Path(temp.name) / "test.sqlite3"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            cls.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", "uvicorn", "review_app:app",
                 "--fd", str(listener.fileno()), "--log-level", "warning"],
                cwd=ROOT,
                env={**os.environ, "BZK_REVIEW_DB": str(cls.test_db), "BZK_MANIFEST_DIR": str(ROOT / "data/BZK260824")},
                pass_fds=(listener.fileno(),),
            )
        def stop_server():
            process.terminate()
            process.wait(timeout=15)
        cls.addClassCleanup(stop_server)
        http = build_opener(ProxyHandler({}))
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError(f"Uvicorn exited with code {process.returncode}")
            try:
                with http.open(cls.url + "/api/tasks", timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, TimeoutError):
                time.sleep(.1)
        else:
            raise RuntimeError("Uvicorn did not start")
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(
            executable_path=os.environ.get("BZK_TEST_CHROMIUM"), headless=True
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("DELETE FROM reviews")
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.addCleanup(self.page.close)
        self.page_errors = []
        self.page.on("pageerror", lambda err: self.page_errors.append(str(err)))

    def tearDown(self):
        self.assertEqual(self.page_errors, [])

    def visit(self, patient):
        self.page.goto(f"{self.url}/?patient={patient}", wait_until="domcontentloaded")
        expect(self.page.locator("#patient-id")).to_have_text(patient)

    def eye(self, side):
        return self.page.locator(f".eye-card[data-eye='{side}']")

    def slot(self, side, slot):
        return self.eye(side).locator(f".image-slot[data-slot='{slot}']")

    def check_image(self, side, slot):
        locator = self.slot(side, slot).locator("img.slot-image")
        expect(locator).to_be_visible()
        locator.evaluate("img => img.decode()")
        self.assertGreater(locator.evaluate("img => img.naturalWidth"), 0)

    def test_01_case_images(self):
        self.visit("patient_305")
        expect(self.page.locator(".task-row")).to_have_count(138)
        for side in ("OD", "OS"):
            expect(self.slot(side, "top")).to_contain_text("缺少彩照或 SLO")
            expect(self.slot(side, "bottom").locator(".source-name")).to_contain_text("OCTA")
            self.check_image(side, "bottom")
        self.visit("patient_245")
        for side in ("OD", "OS"):
            self.check_image(side, "top")
            expect(self.slot(side, "bottom")).to_contain_text("缺少 OCT 及 OCTA 结构 B 扫描")
        self.visit("patient_260")
        expect(self.eye("OS")).to_have_count(0)
        self.check_image("OD", "top")
        self.check_image("OD", "bottom")
        expect(self.slot("OD", "bottom").locator(".source-name")).to_contain_text("独立 OCT")
        expect(self.fields("OD")).to_have_count(3)

    def fields(self, side):
        return self.eye(side).locator("input[type=text][role=combobox]")

    def toggle(self, side, label):
        return self.eye(side).get_by_role("button", name=label, exact=True)

    def test_annotations_start_with_clinician_verification(self):
        for patient in ("patient_176", "patient_187", "patient_206"):
            self.visit(patient)
            for side in ("OD", "OS"):
                eye = self.eye(side)
                expect(eye.locator("legend")).to_have_text("人工核验")
                expect(eye.locator("textarea, .reference, .recommendations")).to_have_count(0)
                expect(eye.get_by_text("其他", exact=True)).to_have_count(0)
                expect(eye).not_to_contain_text("初步标注")
                expect(self.fields(side)).to_have_count(3)
        patient = self.page.locator("#patient-id")
        disease = self.page.locator("#target-disease")
        expect(disease).to_have_css("font-size", patient.evaluate("el => getComputedStyle(el).fontSize"))
        self.assertNotEqual(disease.evaluate("el => getComputedStyle(el).color"),
                            patient.evaluate("el => getComputedStyle(el).color"))

    def test_pm_cnv_display_across_source_spellings(self):
        tasks = self.page.request.get(self.url + "/api/tasks").json()["tasks"]
        sources = [task for task in tasks if task["id"].endswith((":CNV", ":PM-CNV"))]
        self.assertEqual(len(sources), 41)
        self.assertEqual({task["disease"] for task in sources}, {"PM-CNV"})
        for patient in ("patient_305", "patient_233", "patient_282"):
            self.visit(patient)
            expect(self.page.locator("#target-disease")).to_have_text("PM-CNV")
            for side in ("OD", "OS"):
                for label in ("PM-CNV阳性", "PM-CNV阴性"):
                    expect(self.toggle(side, label)).to_be_visible()

    def test_choice_buttons_and_disease_names_fit_at_all_widths(self):
        self.visit("patient_175")
        for width, height in ((2560, 1231), (1440, 960), (780, 960), (390, 844)):
            self.page.set_viewport_size({"width": width, "height": height})
            for side in ("OD", "OS"):
                with self.subTest(width=width, side=side):
                    card = self.eye(side).bounding_box()
                    for control in [self.toggle(side, "DR阳性"), self.toggle(side, "DR阴性"), *self.fields(side).all()]:
                        expect(control).to_be_visible()
                        box = control.bounding_box()
                        self.assertGreaterEqual(box["x"], max(0, card["x"]) - 1)
                        self.assertLessEqual(box["x"] + box["width"], min(width, card["x"] + card["width"]) + 1)

    def test_patient_176_verification_marks_and_heading_sizes(self):
        self.visit("patient_176")
        ink_colors = {"BRVO阳性": "rgb(134, 47, 48)", "BRVO阴性": "rgb(29, 99, 68)"}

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
            condition = self.eye(side).locator(".doctor-note-condition")
            expect(condition).to_have_text("（选填）" if selected else "（未选阳性或阴性时至少填一个病种）")
            expect(condition).to_have_css("font-size", "18px")

        for side in ("OD", "OS"):
            eye = self.eye(side)
            expect(eye.locator("legend")).to_have_css("font-size", "18px")
            expect(eye.locator(".doctor-note-title")).to_have_css("font-size", "18px")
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
        left = self.fields("OS").nth(2)
        left.fill(free_text)
        expect(complete).to_be_enabled()
        self.page.reload()
        expect(self.toggle("OD", "AMD阳性")).to_have_attribute("aria-pressed", "true")
        for label in ("AMD阳性", "AMD阴性"):
            expect(self.toggle("OS", label)).to_have_attribute("aria-pressed", "false")
        expect(left).to_have_value(free_text)
        for field in self.fields("OD").all():
            expect(field).to_have_value("")
        for value in ("", "　 "):
            left.fill(value)
            expect(complete).to_be_disabled()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        endpoint = self.url + "/api/tasks/BZK260824:patient_181:AMD"
        draft = self.page.request.get(endpoint).json()
        rejected = self.page.request.put(endpoint + "/review", data={
            "revision": draft["revision"], "answers": draft["answers"], "complete": True,
        })
        self.assertEqual(rejected.status, 422)
        left.fill(free_text)
        complete.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_182")
        stored = self.page.request.get(endpoint).json()
        self.assertEqual(stored["status"], "done")
        self.assertEqual(stored["answers"]["OS"]["disease_tags"], ["", "", free_text])
        self.assertIsNone(stored["answers"]["OS"]["choice"])

    def test_autocomplete_slots_and_single_line_entry(self):
        self.visit("patient_181")
        od, os_eye = self.eye("OD"), self.eye("OS")
        vocabulary = self.page.request.get(self.url + "/api/tasks").json()["disease_vocabulary"]
        self.assertEqual(vocabulary, (ROOT / "docs/concepts.linyan59.txt").read_text().splitlines())
        for side in ("OD", "OS"):
            expect(self.fields(side)).to_have_count(3)
            for field in self.fields(side).all():
                expect(field).to_be_visible()
                expect(field).to_have_css("font-size", "18px")
        first, second, third = self.fields("OD").all()
        for query in ("e", "E"):
            first.fill(query)
            option = od.get_by_role("option", name=re.compile("ERM.*macular epiretinal membrane", re.I))
            expect(option).to_be_visible()
            visible = option.evaluate("""el => {
                const item = el.getBoundingClientRect(), list = el.parentElement.getBoundingClientRect();
                return item.top >= list.top && item.bottom <= list.bottom;
            }""")
            self.assertTrue(visible, "ERM 应在滚动候选列表前就可见")
            expect(option).to_have_css("font-size", "18px")
            option.click()
            expect(first).to_have_value(re.compile("ERM"))
        second.fill("edem")
        od.get_by_role("option", name=re.compile("macular[_ ]edema", re.I)).click()
        third.fill("Rare clinician-entered disease")
        third.press("Enter")
        expect(third).to_have_value("Rare clinician-entered disease")
        expect(os_eye.locator(".assessment").get_by_role("option")).to_have_count(0)
        self.toggle("OS", "AMD阴性").click()
        expect(self.page.locator("#complete-task")).to_be_enabled()
        third.press("Enter")
        expect(self.page.locator("#patient-id")).to_have_text("patient_181")
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        self.page.reload()
        expect(first).to_have_value(re.compile("ERM"))
        expect(second).to_have_value(re.compile("macular[_ ]edema", re.I))
        expect(third).to_have_value("Rare clinician-entered disease")
        endpoint = self.url + "/api/tasks/BZK260824:patient_181:AMD"
        draft = self.page.request.get(endpoint).json()
        self.assertEqual(draft["answers"]["OD"]["disease_tags"], [
            "macular_epiretinal_membrane", "macular_edema", "Rare clinician-entered disease",
        ])
        self.assertEqual(draft["answers"]["OS"]["disease_tags"], ["", "", ""])
        self.assertEqual(draft["status"], "draft")

    def test_single_eye_disease_only_review(self):
        self.visit("patient_260")
        expect(self.eye("OS")).to_have_count(0)
        expect(self.fields("OD")).to_have_count(3)
        complete = self.page.locator("#complete-task")
        expect(complete).to_be_disabled()
        self.fields("OD").nth(1).fill("右眼词表外病种")
        expect(complete).to_be_enabled()
        complete.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
        self.visit("patient_260")
        expect(self.fields("OD").nth(1)).to_have_value("右眼词表外病种")
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        saved = self.page.request.get(self.url + "/api/tasks/BZK260824:patient_260:DR").json()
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

    def test_03_candidate_switch_and_zoom(self):
        self.visit("patient_175")
        bottom = self.slot("OD", "bottom")
        expect(bottom.locator(".source-name")).to_contain_text("独立 OCT")
        bottom.locator(".candidate-select").select_option(index=1)
        expect(bottom.locator(".source-name")).to_contain_text("OCTA")
        self.check_image("OD", "bottom")
        bottom.locator(".image-button").click()
        expect(self.page.locator("#viewer")).to_be_visible()
        self.page.locator("#viewer-image").evaluate("img => img.decode()")
        self.page.locator("#zoom-original").click()
        expect(self.page.locator("#zoom-level")).to_have_text("100%")
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#viewer")).to_be_hidden()
        expect(self.page.locator("#task-status")).to_have_text("未标注")

    def test_04_filter_and_review(self):
        self.visit("patient_175")
        expect(self.page.locator("#prev-task")).to_be_disabled()
        self.page.locator("#next-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_176")
        self.visit("patient_260")
        number = self.page.locator("#task-number").inner_text()
        expect(self.page.locator("#complete-task")).to_be_disabled()
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.fields("OD").first.fill("未见异常")
        # Immediate navigation must flush the final keystrokes as well as the choice.
        self.page.locator("#prev-task").click()
        expect(self.page.locator("#patient-id")).not_to_have_text("patient_260")
        self.page.locator("#status-filter").select_option(label="标注中")
        expect(self.page.locator(".task-row")).to_have_count(1)
        self.page.locator(".task-row").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(self.page.locator("#task-number")).to_have_text(number)
        expect(self.fields("OD").first).to_have_value("未见异常")
        expect(self.page.locator("#prev-task")).to_be_disabled()
        expect(self.page.locator("#next-task")).to_be_disabled()
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
        self.page.locator("#status-filter").select_option(label="已标注")
        expect(self.page.locator(".task-row")).to_have_count(1)
        self.page.locator(".task-row").click()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        self.page.reload()
        self.visit("patient_260")
        expect(self.fields("OD").first).to_have_value("未见异常")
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


    def test_stage3_bilateral_answers_and_missing_image(self):
        self.visit("patient_180")
        complete = self.page.locator("#complete-task")
        expect(self.slot("OS", "bottom").locator(".slot-message")).to_contain_text("缺少 OCT")
        expect(complete).to_be_disabled()
        self.toggle("OD", "DR阴性").click()
        expect(complete).to_be_disabled()
        self.fields("OS").first.fill("　 ")
        expect(complete).to_be_disabled()
        self.fields("OS").first.fill("未见异常")
        expect(complete).to_be_enabled()
        self.toggle("OD", "DR阴性").click()
        expect(complete).to_be_disabled()
        self.fields("OD").first.fill("前膜")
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
        self.fields("OD").first.fill("未见异常")
        expect(self.page.locator("#complete-task")).to_be_enabled()

    def test_stage3_unsent_edit_survives_reload_and_navigation(self):
        self.visit("patient_199")
        note = self.fields("OD").first
        note.fill("原草稿")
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

        self.fields("OD").nth(1).fill("右眼补记")
        # Enter the last characters and reload in the same event-loop turn,
        # before the text debounce can fire and while an older write is pending.
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            note.evaluate("""field => {
                field.value = '刷新前最后一笔';
                field.dispatchEvent(new Event('input', {bubbles: true}));
                location.reload();
            }""")
        expect(self.page.locator("#patient-id")).to_have_text("patient_199")
        expect(self.eye("OD").locator("button[aria-pressed=true]")).to_have_count(0)
        expect(self.fields("OD").first).to_have_value("刷新前最后一笔")
        expect(self.fields("OD").nth(1)).to_be_visible()
        expect(self.fields("OD").nth(1)).to_have_value("右眼补记")
        expect(self.eye("OS").get_by_role("button", name=re.compile("阴性$"))).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        task_id = self.page.locator(".task-row[aria-current=true]").get_attribute("data-task")
        detail_url = self.url + "/api/tasks/" + task_id
        persisted = self.page.request.get(detail_url).json()
        self.assertEqual(persisted["status"], "draft")
        self.assertEqual(persisted["answers"]["OD"]["disease_tags"], ["刷新前最后一笔", "右眼补记", ""])
        self.assertEqual(persisted["answers"]["OS"]["choice"], "negative")

        note.fill("切换前补记")
        self.page.locator(".task-row[data-patient=patient_200]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_200")
        self.page.locator(".task-row[data-patient=patient_199]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_199")
        expect(note).to_have_value("切换前补记")
        expect(self.eye("OS").get_by_role("button", name=re.compile("阴性$"))).to_have_attribute("aria-pressed", "true")
        self.assertEqual(self.page.request.get(detail_url).json()["answers"]["OD"]["disease_tags"][0], "切换前补记")

    def seed_review(self, task, *, complete):
        endpoint = f"{self.url}/api/tasks/{task['id']}"
        data = self.page.request.get(endpoint).json()
        answers = {side: {"choice": "negative", "disease_tags": ["", "", ""]} for side in data["eyes"]}
        response = self.page.request.put(endpoint + "/review", data={
            "answers": answers, "complete": complete, "revision": data["revision"],
        })
        self.assertEqual(response.status, 200)

    def test_stage3_advance_after_save(self):
        # Last task wraps to the start, where a draft and a completed task precede the next new task.
        tasks = self.page.request.get(self.url + "/api/tasks").json()["tasks"]
        self.seed_review(tasks[0], complete=False)
        self.seed_review(tasks[1], complete=True)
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
        expect(self.page.locator("#patient-id")).to_have_text(tasks[2]["patient_id"])
        expect(self.page.locator("#count-completed")).to_have_text("2")
        stored = self.page.request.get(f"{self.url}/api/tasks/{tasks[-1]['id']}").json()
        self.assertEqual(stored["status"], "done")
        self.assertTrue(all(answer["choice"] == "negative" for answer in stored["answers"].values()))

    def test_stage3_lost_completion_acknowledgement(self):
        self.visit("patient_260")
        self.eye("OD").get_by_text("DR阴性", exact=True).click()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")

        def lose_reply(route):
            self.assertTrue(route.request.post_data_json["complete"])
            self.assertTrue(route.fetch().ok)
            route.abort("failed")

        self.page.route("**/api/tasks/*/review", lose_reply, times=1)
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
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
        result = self.page.request.put(endpoint + "/review", data={
            "answers": remote, "revision": 0, "complete": True,
        })
        self.assertTrue(result.ok)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.reload()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.toggle("OD", "DR阴性")).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#save-state")).to_contain_text("阳性")
        self.assertEqual(self.page.request.get(endpoint).json()["answers"]["OD"]["disease_tags"], remote["OD"]["disease_tags"])

    def test_pre_upgrade_tab_recovers_draft_without_erasing_newer_note(self):
        self.visit("patient_260")
        task_id = "BZK260824:patient_260:DR"
        endpoint = self.url + "/api/tasks/" + task_id
        cache_key = "bzk-review:draft:" + task_id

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
        draft = self.page.request.get(endpoint).json()
        self.assertEqual(draft["answers"]["OD"]["doctor_note"], "")

        set_legacy_cache(draft["revision"], "draft", "positive", "negative")
        remote = {"OD": {"choice": "negative", "disease_tags": ["另一窗口的病种", "", ""]}}
        response = self.page.request.put(endpoint + "/review", data={
            "answers": remote, "revision": draft["revision"], "complete": False,
        })
        self.assertTrue(response.ok)
        self.page.reload()
        expect(self.fields("OD").first).to_have_value("另一窗口的病种")
        expect(self.page.locator("#save-state")).to_contain_text("核对")
        self.assertEqual(self.page.request.get(endpoint).json()["answers"]["OD"]["disease_tags"], remote["OD"]["disease_tags"])

    def test_stage3_finish_remaining_draft(self):
        tasks = self.page.request.get(self.url + "/api/tasks").json()["tasks"]
        for task in tasks[:-1]:
            self.seed_review(task, complete=(task != tasks[0]))
        self.visit(tasks[-1]["patient_id"])
        for side in ("OD", "OS"):
            self.eye(side).get_by_text("PM-CNV阴性", exact=True).click()
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text(tasks[0]["patient_id"])
        expect(self.page.locator("#task-status")).to_have_text("标注中")
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#save-state")).to_have_text("全部任务已审核完成")
        expect(self.page.locator("#count-completed")).to_have_text(str(len(tasks)))
        expect(self.page.locator("#complete-task")).to_be_disabled()

    def download_workbook(self, trigger):
        with self.page.expect_download() as pending:
            trigger()
        download = pending.value
        self.assertTrue(download.suggested_filename.endswith(".xlsx"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.xlsx"
            download.save_as(path)
            book = load_workbook(path, data_only=False, read_only=True)
            try:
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
        return columns, dict(zip(keys, records))

    def research_download(self):
        _, rows = self.download_workbook(self.page.locator("#export-results").click)
        return rows

    def test_legacy_other_preserved_after_new_clinician_review(self):
        task_id = "BZK260824:patient_260:DR"
        old = {"OD": {"choice": "other", "note": "原其他说明", "doctor_note": "原医生备注",
                      "selected_labels": ["旧推荐标签"]}}
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(task_id, revision, status, answers) VALUES(?, 1, 'done', ?)",
                       (task_id, json.dumps(old)))
        self.visit("patient_260")
        for field in self.fields("OD").all():
            expect(field).to_have_value("")
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.fields("OD").nth(2).fill("新病种")
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_261")
        self.page.goto(self.url + "/research?choice=disease_only&status=done")
        result = self.page.locator("#result-rows .result-row")
        expect(result).to_have_count(1)
        expect(result.locator(".conclusion")).to_have_text("仅填写病种")
        _, rows = self.download_workbook(self.page.locator("#export-results").click)
        row = rows["patient_260", "OD"]
        self.assertEqual(row["医生结论"], "仅填写病种")
        self.assertEqual(row["病种标签3"], "新病种")
        self.assertEqual(row["医生备注"], "原医生备注")
        result.locator(".task-review-link").click()
        eye = self.eye("OD")
        expect(eye.locator(".review-conclusion")).to_have_text("仅填写病种")
        expect(eye.locator(".review-disease-tags span")).to_have_text(["—", "—", "新病种"])
        expect(eye.locator(".review-legacy-choice")).to_have_text("其他")
        expect(eye.locator(".review-other-note")).to_have_text("原其他说明")
        expect(eye.locator(".review-doctor-note")).to_have_text("原医生备注")
        expect(eye.locator(".review-selected-labels")).to_have_text("旧推荐标签")

    def test_stage4_trials_filters_and_downloaded_workbook(self):
        legacy = {"OD": {"choice": "positive", "note": "", "doctor_note": "=对照\n上次影像"},
                  "OS": {"choice": "other", "note": "前膜", "doctor_note": "左眼随访"}}
        with closing(sqlite3.connect(self.test_db)) as db, db:
            db.execute("INSERT INTO reviews(task_id, revision, status, answers) VALUES(?, 1, 'done', ?)",
                       ("BZK260824:patient_187:DR", json.dumps(legacy)))
        cases = {
            "patient_187": ("已标注", {"OD": ("positive", []), "OS": ("other", [])}),
            "patient_245": ("标注中", {"OD": ("negative", ["下排缺图"]), "OS": (None, [])}),
            "patient_260": ("已标注", {"OD": (None, ["", "=词表外病种"])}),
            "patient_305": ("已标注", {"OD": ("negative", ["参考结构帧"]), "OS": ("positive", [])}),
            "patient_310": ("标注中", {"OD": (None, ["下次复查"])}),
        }
        for patient, (status, answers) in cases.items():
            with self.subTest(patient=patient):
                self.visit(patient)
                expect(self.page.locator(".eye-card")).to_have_count(len(answers))
                for side, (choice, tags) in answers.items():
                    for slot in ("top", "bottom"):
                        if (patient, slot) in {("patient_305", "top"), ("patient_245", "bottom")}:
                            expect(self.slot(side, slot).locator(".slot-message")).to_contain_text("缺少")
                        else:
                            self.check_image(side, slot)
                    if patient == "patient_187":
                        continue
                    if choice:
                        label = "阳性" if choice == "positive" else "阴性"
                        self.eye(side).get_by_role("button", name=re.compile(label + "$")).click()
                    for index, tag in enumerate(tags):
                        self.fields(side).nth(index).fill(tag)
                if patient == "patient_187":
                    continue
                if status == "已标注":
                    self.page.locator("#complete-task").click()
                    expect(self.page.locator("#patient-id")).not_to_have_text(patient)
                else:
                    expect(self.page.locator("#save-state")).to_have_text("草稿已保存")

        self.page.locator("#research-link").click()
        expect(self.page.locator("#result-count")).to_contain_text("276")
        reviewed = self.page.locator(".result-row[data-patient=patient_187][data-eye=OS]")
        expect(reviewed.locator("td[data-col='其他说明']")).to_have_text("前膜")
        expect(reviewed.locator("td[data-col='医生备注']")).to_have_text("左眼随访")
        all_rows = self.research_download()

        directory = ROOT / "data/BZK260824"
        tasks = json.loads((directory / "tasks.json").read_text())["tasks"]
        sources = json.loads((directory / "eye_images.json").read_text())["eyes"]
        eyes = {(entry["task_id"], entry["eye"]): entry for entry in sources}
        self.assertEqual(len(all_rows), 276)
        self.assertEqual(len(eyes), 276)
        titles = {"positive": "阳性", "negative": "阴性"}
        modalities = {"CFP": "彩照（CFP）", "SLO": "SLO", "OCT": "独立 OCT", "OCTA": "OCTA 结构 B 扫描"}
        for number, task in enumerate(tasks, 1):
            patient = task["patient_id"]
            status, answers = cases.get(patient, ("未标注", {}))
            disease = "PM-CNV" if task["target_disease"] == "CNV" else task["target_disease"]
            for side, reference in task["eyes"].items():
                with self.subTest(exported_patient=patient, eye=side):
                    row = all_rows[patient, side]
                    self.assertEqual(row["任务标识"], task["task_id"])
                    self.assertEqual(row["任务序号"], number)
                    self.assertEqual(row["目标疾病"], disease)
                    self.assertEqual(row["魏奇杰初步标注"], re.sub(r"(?<!PM-)CNV", "PM-CNV", reference["qijie_label"]))
                    self.assertEqual(row["任务审核状态"], status)
                    participation = "参与审核" if reference["visible"] else "无影像、未参与审核"
                    self.assertEqual(row["审核参与情况"], participation)
                    choice, tags = answers.get(side, (None, []))
                    if choice in titles:
                        conclusion = disease + titles[choice]
                    elif choice == "other":
                        conclusion = "其他"
                    else:
                        conclusion = "仅填写病种" if any(tags) else None
                    self.assertEqual(row["医生结论"], conclusion)
                    historic = legacy[side] if patient == "patient_187" else {}
                    self.assertEqual(row["其他说明"] or "", historic.get("note", ""))
                    self.assertEqual(row["医生备注"] or "", historic.get("doctor_note", ""))
                    for index in range(3):
                        expected = tags[index] if index < len(tags) else ""
                        self.assertEqual(row[f"病种标签{index + 1}"] or "", expected)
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
        expect(result).to_have_attribute("data-patient", "patient_305")
        expect(result).to_have_attribute("data-eye", "OD")
        expect(result.locator(".initial-label")).to_have_text("无PM-CNV")
        expect(result.locator(".conclusion")).to_have_text("PM-CNV阴性")
        expect(result.locator(".disease-tag-text")).to_contain_text("参考结构帧")
        key = ("patient_305", "OD")
        trace = result.locator(".source-trace")
        trace.locator("summary").click()
        expect(trace.locator(".top-source")).to_have_text("缺少彩照或 SLO")
        expect(trace.locator(".bottom-source")).to_have_text("OCTA 结构 B 扫描")
        expect(trace.locator(".bottom-path")).to_have_text(all_rows[key]["下排默认影像路径"])
        expect(trace.locator(".frame-index")).to_have_text(str(all_rows[key]["下排默认原始帧号"]))
        self.assertEqual(self.research_download(), {key: all_rows[key]})

        self.page.locator("#status-filter").select_option("draft")
        self.page.locator("#choice-filter").select_option("disease_only")
        expect(result).to_have_count(1)
        expect(result).to_have_attribute("data-patient", "patient_310")
        expect(result).to_have_attribute("data-eye", "OD")
        self.page.locator("#choice-filter").select_option("excluded")
        expect(result).to_have_attribute("data-eye", "OS")
        expect(result.locator(".participation")).to_have_text("无影像、未参与审核")
        key = ("patient_310", "OS")
        self.assertEqual(self.research_download(), {key: all_rows[key]})

        # Completing this task in another window changes this exact filtered result.
        download_link = self.page.locator("#export-results")
        export_url = download_link.evaluate("link => link.href")
        self.assertIn("snapshot", parse_qs(urlsplit(export_url).query))
        self.seed_review({"id": all_rows[key]["任务标识"]}, complete=True)
        self.assertEqual(self.page.request.get(export_url).status, 409)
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
        self.fields("OD").nth(2).fill("未见异常")
        # Open results before the text debounce to exercise the last-edit flush.
        self.fields("OD").first.evaluate("""field => {
            field.value = '服务器已保存';
            field.dispatchEvent(new Event('input', {bubbles: true}));
            document.querySelector('#research-link').click();
        }""")
        expect(self.page.get_by_role("heading", level=1)).to_have_text("标注结果")
        expect(self.page.locator("#result-count")).to_contain_text("276")
        task_id = "BZK260824:patient_260:DR"
        endpoint = self.url + "/api/tasks/" + task_id
        persisted = self.page.request.get(endpoint).json()
        self.assertEqual(persisted["answers"]["OD"]["disease_tags"], ["服务器已保存", "", "未见异常"])
        for field, value in (("disease", "DR"), ("status", "draft"), ("choice", "disease_only")):
            self.page.locator(f"#{field}-filter").select_option(value)
        result = self.page.locator("#result-rows .result-row")
        expect(result).to_have_count(1)
        expect(result.locator("td[data-col=医生备注]")).to_contain_text("服务器已保存")
        filters = {"disease": ["DR"], "status": ["draft"], "choice": ["disease_only"]}
        link = result.locator(".task-review-link")
        link_params = parse_qs(urlsplit(link.get_attribute("href")).query)
        self.assertEqual(link_params, dict(filters, task=[task_id], mode=["research"]))

        # A tab may hold a newer unsent local answer. Read-only access must never
        # restore, write, or remove it, even if its revision is still current.
        cache_key = "bzk-review:draft:" + task_id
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
        expect(eye.locator(".review-disease-tags")).to_contain_text("未见异常")
        expect(eye.locator(".review-disease-tags")).to_contain_text("服务器已保存")
        expect(eye.locator("input,textarea")).to_have_count(0)
        expect(self.page.locator("#complete-task")).to_be_hidden()
        expect(self.page.get_by_text("左眼（OS） · 无影像、未参与审核", exact=True)).to_be_visible()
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
        latest = self.page.request.get(endpoint).json()
        self.assertEqual((latest["revision"], latest["answers"]), (persisted["revision"], persisted["answers"]))


    def test_reviewed_export_matches_research_under_all_four_queue_filters(self):
        # Distinct populations exercise each queue filter; only two patients are completed.
        for patient, complete in [("patient_187", True), ("patient_260", True), ("patient_245", False)]:
            self.seed_review({"id": f"BZK260824:{patient}:DR"}, complete=complete)
        self.page.goto(self.url + "/research?status=done")
        expect(self.page.locator("#result-count")).to_contain_text("共 4 眼")
        columns, reference = self.download_workbook(self.page.locator("#export-results").click)
        self.assertEqual(set(reference), {(p, eye) for p in ("patient_187", "patient_260")
                                          for eye in ("OD", "OS")})
        hidden = reference["patient_260", "OS"]
        self.assertEqual(hidden["审核参与情况"], "无影像、未参与审核")
        self.assertFalse(hidden["医生结论"])
        self.assertEqual({r["任务审核状态"] for r in reference.values()}, {"已标注"})

        self.visit("patient_187")
        select = self.page.locator("#status-filter")
        export = self.page.locator("button#export-reviewed")
        for label, queue_size, patient in [
            ("全部状态", 138, "patient_187"), ("未标注", 135, "patient_175"),
            ("标注中", 1, "patient_245"), ("已标注", 2, "patient_187"),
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
            # Fire both events in the same JS turn, before the 300 ms debounce.
            self.fields("OD").first.evaluate("""(field, note) => {
                field.value = note;
                field.dispatchEvent(new Event('input', {bubbles: true}));
                document.querySelector('#export-reviewed').click();
            }""", text)

        self.visit("patient_187")
        select.select_option(label="已标注")
        expect(self.page.locator(".task-row")).to_have_count(2)
        columns, rows = self.download_workbook(lambda: edit_then_export("导出前补记"))
        self.assertEqual(set(rows), {("patient_260", "OD"), ("patient_260", "OS")})
        expect(self.page.locator("#patient-id")).to_have_text("patient_187")
        expect(select.locator("option:checked")).to_have_text("已标注")
        first = self.page.request.get(self.url + "/api/tasks/BZK260824:patient_187:DR").json()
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
        self.assertEqual(self.page.request.get(endpoint).json()["status"], "done")
        self.page.unroute(failed)
        self.assertEqual(self.download_workbook(export.click), (columns, {}))
        second = self.page.request.get(endpoint).json()
        self.assertEqual((second["status"], second["answers"]["OD"]["disease_tags"][0]), ("draft", "重试后保存"))
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(select.locator("option:checked")).to_have_text("已标注")

        # Open an actually empty queue (rather than the just-edited task pinned at right).
        select.select_option(label="全部状态")
        expect(self.page.locator(".task-row")).to_have_count(138)
        select.select_option(label="已标注")
        expect(self.page.locator("#detail-empty")).to_be_visible()
        expect(self.page.locator(".task-row")).to_have_count(0)
        self.assertEqual(self.download_workbook(export.click), (columns, {}))
        expect(self.page.locator("#detail-empty")).to_be_visible()
        expect(select.locator("option:checked")).to_have_text("已标注")


if __name__ == "__main__":
    unittest.main(verbosity=2)
