"""Browser acceptance for the reading workstation. Uses an isolated SQLite file."""

import os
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
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
NOTICE = "以下初步标注和备注由魏奇杰提供，并非金标准，仅供参考"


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
                env={**os.environ, "BZK_REVIEW_DB": str(cls.test_db)},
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
                    expect(eye.locator(".reference").get_by_text("初步标注", exact=True)).to_be_visible()
                    for field in eye.locator(".reference-hint, .reference-fields dt:visible, .reference-fields dd:visible").all():
                        expect(field).to_have_css("font-size", "16px")
                        expect(field).to_have_css("line-height", "24px")
                self.assertNotIn("QiJie 参考", self.page.locator("#eyes").inner_text())
                self.assertNotIn("激光术后", self.page.locator("#eyes").inner_text())

    def test_pm_cnv_display_across_source_spellings(self):
        tasks = self.page.request.get(self.url + "/api/tasks").json()["tasks"]
        sources = [task for task in tasks if task["id"].endswith((":CNV", ":PM-CNV"))]
        self.assertEqual(len(sources), 41)
        self.assertEqual({task["disease"] for task in sources}, {"PM-CNV"})
        for patient, right, left in [
            ("patient_305", "无PM-CNV", "PM-CNV"),
            ("patient_233", "无PM-CNV", "PM-CNV"),
            ("patient_282", "PM-CNV：不确定", "PM-CNV"),
        ]:
            with self.subTest(patient=patient):
                self.visit(patient)
                expect(self.page.locator("#target-disease")).to_have_text("PM-CNV")
                for side, label in [("OD", right), ("OS", left)]:
                    eye = self.eye(side)
                    expect(eye.locator(".reference-label")).to_have_text(label)
                    expect(eye.locator(".choice-label")).to_have_text(["PM-CNV阳性", "PM-CNV阴性", "其他"])

    def test_optional_eye_notes_autosave_reload_and_review(self):
        self.visit("patient_187")
        od, os_eye = self.eye("OD"), self.eye("OS")
        complete = self.page.locator("#complete-task")
        save_state = self.page.locator("#save-state")
        endpoint = self.url + "/api/tasks/BZK260824:patient_187:DR"
        for eye, text in [(od, "复查时对照右眼"), (os_eye, "请比较左眼上次影像")]:
            expect(eye.locator(".doctor-note")).to_be_hidden()
            eye.get_by_text("备注（选填）", exact=True).click()
            eye.locator(".doctor-note").fill(text)
        expect(save_state).to_have_text("草稿已保存")
        expect(complete).to_be_disabled()
        persisted = self.page.request.get(endpoint).json()
        self.assertEqual(persisted["status"], "draft")
        self.assertEqual(persisted["answers"], {
            "OD": {"choice": None, "note": "", "doctor_note": "复查时对照右眼"},
            "OS": {"choice": None, "note": "", "doctor_note": "请比较左眼上次影像"},
        })

        self.page.reload()
        expect(od.locator(".doctor-note")).to_have_value("复查时对照右眼")
        expect(os_eye.locator(".doctor-note")).to_have_value("请比较左眼上次影像")
        expect(os_eye.locator(".reference-note")).to_have_text("前膜")
        od.get_by_text("DR阳性", exact=True).click()
        os_eye.get_by_text("DR阴性", exact=True).click()
        expect(complete).to_be_enabled()
        od.get_by_text("其他", exact=True).click()
        expect(od.locator(".doctor-note")).to_have_value("复查时对照右眼")
        for explanation in ["", "　 "]:
            od.locator(".other-note").fill(explanation)
            expect(complete).to_be_disabled()
            expect(save_state).to_have_text("草稿已保存")
            draft = self.page.request.get(endpoint).json()
            response = self.page.request.put(endpoint + "/review", data={
                "complete": True, "answers": draft["answers"], "revision": draft["revision"],
            })
            self.assertEqual(response.status, 422)

        od.locator(".other-note").fill("未见异常")
        os_eye.locator(".doctor-note").fill("")
        expect(complete).to_be_enabled()
        complete.click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_188")
        self.page.locator(".task-row[data-patient=patient_187]").click()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(od.locator(".other-note")).to_have_value("未见异常")
        expect(od.locator(".doctor-note")).to_have_value("复查时对照右眼")
        self.assertEqual(self.page.request.get(endpoint).json()["answers"]["OS"]["doctor_note"], "")
        expect(os_eye.locator(".reference-note")).to_have_text("前膜")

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


    def test_stage3_bilateral_answers_and_missing_image(self):
        self.visit("patient_180")
        complete = self.page.locator("#complete-task")
        expect(self.slot("OS", "bottom").locator(".slot-message")).to_contain_text("缺少 OCT")
        for side in ("OD", "OS"):
            eye = self.eye(side)
            expect(eye.locator(".reference-label")).to_have_text("DR")
            expect(eye.locator("input:checked")).to_have_count(0)
        expect(complete).to_be_disabled()

        od, os_eye = self.eye("OD"), self.eye("OS")
        od.locator("label:has(input[value=negative])").click()
        expect(od.locator(".reference-label")).to_have_text("DR")
        expect(complete).to_be_disabled()

        os_eye.locator("label:has(input[value=other])").click()
        expect(complete).to_be_disabled()
        os_eye.locator(".other-note").fill("　\n ")
        expect(complete).to_be_disabled()
        os_eye.locator(".other-note").fill("未见异常")
        expect(complete).to_be_enabled()

        od.locator("label:has(input[value=other])").click()
        expect(complete).to_be_disabled()
        od.locator(".other-note").fill(" \t ")
        expect(complete).to_be_disabled()
        od.locator(".other-note").fill("前膜")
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
        od = self.eye("OD")
        od.locator("label:has(input[value=other])").click()
        expect(self.page.locator("#complete-task")).to_be_disabled()
        od.locator(".other-note").fill("未见异常")
        expect(self.page.locator("#complete-task")).to_be_enabled()

    def test_stage3_unsent_edit_survives_reload_and_navigation(self):
        self.visit("patient_199")
        od = self.eye("OD")
        od.locator("label:has(input[value=other])").click()
        note = od.locator(".other-note")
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
        self.eye("OS").locator("label:has(input[value=negative])").click()
        self.page.wait_for_function("window.heldWrites === 1")
        self.page.on("dialog", lambda dialog: dialog.accept())

        od.locator(".doctor-note-entry summary").click()
        od.locator(".doctor-note").fill("右眼补记")
        # Enter the last characters and reload in the same event-loop turn,
        # before the text debounce can fire and while an older write is pending.
        with self.page.expect_navigation(wait_until="domcontentloaded"):
            note.evaluate("""field => {
                field.value = '刷新前最后一笔';
                field.dispatchEvent(new Event('input', {bubbles: true}));
                location.reload();
            }""")
        expect(self.page.locator("#patient-id")).to_have_text("patient_199")
        expect(self.eye("OD").locator("input[value=other]")).to_be_checked()
        expect(self.eye("OD").locator(".other-note")).to_have_value("刷新前最后一笔")
        expect(od.locator(".doctor-note")).to_be_visible()
        expect(od.locator(".doctor-note")).to_have_value("右眼补记")
        expect(self.eye("OS").locator("input[value=negative]")).to_be_checked()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        task_id = self.page.locator(".task-row[aria-current=true]").get_attribute("data-task")
        detail_url = self.url + "/api/tasks/" + task_id
        persisted = self.page.request.get(detail_url).json()
        self.assertEqual(persisted["status"], "draft")
        self.assertEqual(persisted["answers"]["OD"], {"choice": "other", "note": "刷新前最后一笔", "doctor_note": "右眼补记"})
        self.assertEqual(persisted["answers"]["OS"], {"choice": "negative", "note": "", "doctor_note": ""})

        note.fill("切换前补记")
        self.page.locator(".task-row[data-patient=patient_200]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_200")
        self.page.locator(".task-row[data-patient=patient_199]").click()
        expect(self.page.locator("#patient-id")).to_have_text("patient_199")
        expect(note).to_have_value("切换前补记")
        expect(self.eye("OS").locator("input[value=negative]")).to_be_checked()
        self.assertEqual(self.page.request.get(detail_url).json()["answers"]["OD"]["note"], "切换前补记")

    def seed_review(self, task, *, complete):
        endpoint = f"{self.url}/api/tasks/{task['id']}"
        data = self.page.request.get(endpoint).json()
        answers = {side: {"choice": "negative", "note": ""} for side in data["eyes"]}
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
        self.page.route(endpoint, lambda route: route.fulfill(status=503, body=""), times=1)
        self.page.locator("#complete-task").click()
        expect(self.page.locator("#save-state")).to_contain_text("保存失败")
        expect(self.page.locator("#patient-id")).to_have_text(tasks[-1]["patient_id"])
        expect(self.page.locator("#task-status")).to_have_text("标注中")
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
        expect(self.eye("OD").locator("input[value=negative]")).to_be_checked()

    def test_stage3_reload_preserves_newer_server_review(self):
        self.visit("patient_260")
        endpoint = f"{self.url}/api/tasks/BZK260824:patient_260:DR"
        self.page.route("**/api/tasks/*/review", lambda route: route.abort("failed"))
        self.eye("OD").get_by_text("DR阳性", exact=True).click()
        expect(self.page.locator("#save-state")).to_contain_text("保存失败")
        self.page.unroute("**/api/tasks/*/review")
        remote = {"OD": {"choice": "negative", "note": "", "doctor_note": "另一窗口的备注"}}
        result = self.page.request.put(endpoint + "/review", data={
            "answers": remote, "revision": 0, "complete": True,
        })
        self.assertTrue(result.ok)
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.reload()
        expect(self.page.locator("#task-status")).to_have_text("已标注")
        expect(self.eye("OD").locator("input[value=negative]")).to_be_checked()
        expect(self.page.locator("#save-state")).to_contain_text("阳性")
        self.assertEqual(self.page.request.get(endpoint).json()["answers"], remote)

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
        expect(self.eye("OD").locator("input[value=positive]")).to_be_checked()
        expect(self.page.locator("#save-state")).to_have_text("草稿已保存")
        draft = self.page.request.get(endpoint).json()
        self.assertEqual(draft["answers"]["OD"]["doctor_note"], "")

        set_legacy_cache(draft["revision"], "draft", "positive", "negative")
        remote = {"OD": {"choice": "negative", "note": "", "doctor_note": "另一窗口的备注"}}
        response = self.page.request.put(endpoint + "/review", data={
            "answers": remote, "revision": draft["revision"], "complete": False,
        })
        self.assertTrue(response.ok)
        self.page.reload()
        expect(self.eye("OD").locator(".doctor-note")).to_have_value("另一窗口的备注")
        expect(self.page.locator("#save-state")).to_contain_text("核对")
        self.assertEqual(self.page.request.get(endpoint).json()["answers"], remote)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
