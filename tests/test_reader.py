"""Browser acceptance for the reading workstation. Uses an isolated SQLite file."""

import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
NOTICE = "以下初标和备注由魏奇杰提供，并非金标准，仅供医生参考。"


class ReadingWorkstation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            cls.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", "uvicorn", "review_app:app",
                 "--fd", str(listener.fileno()), "--log-level", "warning"],
                cwd=ROOT,
                env={**os.environ, "BZK_REVIEW_DB": str(Path(temp.name) / "test.sqlite3")},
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
        expect(self.eye("OD").locator("input[type=radio]")).to_have_count(3)

    def test_02_reference(self):
        for patient, expected in [
            ("patient_176", {"OD": None, "OS": None}),
            ("patient_187", {"OD": None, "OS": "前膜"}),
            ("patient_206", {"OD": "PM", "OS": "PM?"}),
        ]:
            with self.subTest(patient=patient):
                self.visit(patient)
                for side, note in expected.items():
                    eye = self.eye(side)
                    expect(eye.get_by_text(NOTICE, exact=True)).to_be_visible()
                    expect(eye.locator(".reference-label")).to_be_visible()
                    rendered = eye.locator(".reference-note")
                    if note is None:
                        expect(eye.locator(".reference-note-row")).to_be_hidden()
                    else:
                        expect(rendered).to_have_text(note)
                self.assertNotIn("激光术后", self.page.locator("#eyes").inner_text())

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
        self.eye("OD").locator("label").filter(has=self.page.locator("input[value=other]")).click()
        expect(self.page.locator("#complete-task")).to_be_disabled()
        self.eye("OD").locator(".other-note").fill("未见异常")
        # Immediate navigation must flush the final keystrokes as well as the choice.
        self.page.locator("#prev-task").click()
        expect(self.page.locator("#patient-id")).not_to_have_text("patient_260")
        self.page.locator("#status-filter").select_option(label="标注中")
        expect(self.page.locator(".task-row")).to_have_count(1)
        self.page.locator(".task-row").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_260")
        expect(self.page.locator("#task-number")).to_have_text(number)
        expect(self.eye("OD").locator(".other-note")).to_have_value("未见异常")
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
        expect(self.eye("OD").locator(".other-note")).to_have_value("未见异常")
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



if __name__ == "__main__":
    unittest.main(verbosity=2)
