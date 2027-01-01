"""Browser → real HTTP API → CPU ONNX → simulated relay; no physical webcam required."""

import json
import os
import socket
import threading
import time

import cv2
import numpy as np
import pytest
import uvicorn
from smartdoor.server import create_app
from smartdoor.setup import provision
from smartdoor.simulator import Simulator
from smartdoor.storage import Store, data_directory
from smartdoor.vision import Vision
from smartdoor_drawings import drawing


def test_three_access_attempts_in_browser(tmp_path, request):
    if not request.config.getoption("--run-door-browser"):
        pytest.skip("Run with --run-door-browser after installing Chromium and both ONNX models")
    from playwright.sync_api import expect, sync_playwright

    store = Store(tmp_path)
    provision(store, "admin", "only-for-test")
    app = create_app(tmp_path)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        client = None
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.02)
            app.state.vision = Vision(data_directory() / "models")
            # Production loads models at startup (server.create_app); the
            # replacement Vision must do the same or the first scan pays
            # model-load time inside the 2 s simulated deadline.
            app.state.vision.load()
            url = f"http://127.0.0.1:{listener.getsockname()[1]}"
            client = Simulator(url, json.loads((tmp_path / "simulator.json").read_text(encoding="utf-8")))
            empty = cv2.imencode(".jpg", np.full((320, 320, 3), 140, np.uint8))[1].tobytes()

            def scan(frame):
                return client.scan(frame, time.monotonic())[:2]

            def expect_no_face():
                # Empty-frame scans are idempotent; retry only a transient
                # processing_timeout from a loaded CI runner. A persistent
                # error still fails the final assertion.
                for _ in range(3):
                    result = scan(empty)
                    if result == ("DENIED", "no_face"):
                        return
                    assert result == ("ERROR", "processing_timeout"), result
                    time.sleep(0.3)
                assert scan(empty) == ("DENIED", "no_face")

            def leave():
                expect_no_face()
                time.sleep(1.1)
                expect_no_face()

            with sync_playwright() as runtime:
                browser = runtime.chromium.launch(executable_path=os.getenv("DOOR_CHROMIUM"))
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.goto(url)
                page.locator("#username").fill("admin")
                page.locator("#password").fill("only-for-test")
                page.get_by_role("button", name="Đăng nhập").click()
                page.get_by_role("button", name="Bản đầy đủ (demo)").click()
                page.locator("#device").select_option("webcam-demo")
                page.locator("#code").fill("ART-1")
                page.locator("#name").fill("Mẫu vẽ A")
                page.locator("#consent").check()
                page.get_by_role("button", name="Thêm người dùng").click()
                page.get_by_role("button", name="Cho Mẫu vẽ A vào cửa", exact=True).click()
                expect(page.locator("#people")).to_contain_text("Được phép")
                page.get_by_role("button", name="Camera và đăng ký khuôn mặt").click()
                page.locator("#enrollForm details").evaluate("element => element.open = true")
                page.locator("#enrollMode").select_option("manual")
                page.locator("#count").fill("5")
                page.get_by_role("button", name="Bắt đầu thu", exact=True).click()
                expect(page.locator("#progress")).to_contain_text("0/5")
                for i, x in enumerate([-10, -8, -6, -4, -2]):
                    expected = "enrollment_complete" if i == 4 else "sample_collected"
                    assert scan(drawing(0, x)) == ("DENIED", expected)
                leave()
                assert scan(drawing(0, -2)) == ("DENIED", "confirm_face")
                assert scan(drawing(0, 0)) == ("GRANTED", "authorized")
                after_pulse = time.monotonic()
                assert scan(drawing(0, -10)) == ("DENIED", "pulse_active")
                assert scan(drawing(0, 0)) == ("DENIED", "duplicate_frame")
                time.sleep(4.25)
                client.acks.join()
                leave()
                assert scan(drawing(1, -1)) == ("DENIED", "unknown")
                page.get_by_role("button", name="Người dùng và quyền").click()
                page.get_by_role("button", name="Không cho Mẫu vẽ A vào cửa").click()
                expect(page.locator("#people")).to_contain_text("Chưa cấp")
                assert scan(drawing(0, 0)) == ("DENIED", "permission_denied")
                page.get_by_role("button", name="Lịch sử truy cập").click()
                expect(page.locator("#events")).to_contain_text("Thiết bị báo đã ngắt")
                expect(page.locator("#events")).to_contain_text("Đã nhận diện · chưa có quyền")
                expect(page.locator("#events")).to_contain_text("Không đủ độ tin cậy")
                # Same HTTP server and ONNX models, with two procedural drawings in one JPEG.
                pair = cv2.imencode(".jpg", np.hstack([
                    cv2.imdecode(np.frombuffer(drawing(i), np.uint8), cv2.IMREAD_COLOR)
                    for i in (1, 0)
                ]))[1].tobytes()
                page.locator('[data-page="users"]').click()
                page.get_by_role("button", name="Đổi tên Mẫu vẽ A", exact=True).click()
                expect(page.locator("#consent")).to_be_checked()
                page.locator("#name").fill("Hình A")
                page.locator("#save").click()
                expect(page.locator("#people")).to_contain_text("Hình A")
                page.get_by_role("button", name="Cho Hình A vào cửa", exact=True).click()
                expect(page.locator("#people")).to_contain_text("Được phép")
                page.locator("#code").fill("ART-2")
                page.locator("#name").fill("Hình B")
                page.locator("#consent").check()
                page.locator("#save").click()
                page.get_by_role("button", name="Cho Hình B vào cửa", exact=True).click()
                expect(page.get_by_role("button", name="Không cho Hình A vào cửa", exact=True)).to_have_count(1)
                page.locator('[data-page="faces"]').click()
                page.locator("#subject").select_option(label="Hình B · ART-2")
                # Enrollment is blocked for five seconds after a grant.
                time.sleep(max(0, after_pulse + 10.3 - time.monotonic()))
                page.locator("#enrollForm details").evaluate("element => element.open = true")
                page.locator("#enrollMode").select_option("manual")
                page.locator("#count").fill("5")
                page.locator("#startSession").click()
                expect(page.locator("#progress")).to_contain_text("0/5")
                assert scan(pair) == ("DENIED", "multiple_faces")
                expect(page.locator("#feedback")).to_contain_text("Không lưu mẫu")
                for i, x in enumerate([-5, -4, -1, 0, 1]):
                    expected = "enrollment_complete" if i == 4 else "sample_collected"
                    assert scan(drawing(1, x)) == ("DENIED", expected)
                assert scan(pair) == ("DENIED", "confirm_face")
                expect(page.locator("#frameStatus")).to_contain_text("2 mặt · Backend")
                expect(page.locator("#faceList")).to_contain_text("Hình A (ART-1) · Có quyền")
                expect(page.locator("#faceList")).to_contain_text("Hình B (ART-2) · Có quyền")
                expect(page.locator("#preview")).to_be_visible()
                page.locator('[data-page="history"]').click()
                page.locator("#filterPerson").select_option(label="Hình B · ART-2")
                page.get_by_role("button", name="Lọc", exact=True).click()
                expect(page.locator("#events tr").first).to_contain_text("Hình B")
                expect(page.locator("#events")).to_contain_text("Hình B")
                expect(page.locator("#events")).to_contain_text("Không cấp lệnh")
                # At a 640px detection cap, downscaling this wide scene hid both
                # glasses drawings, leaving only one apparent authorized subject.
                group = cv2.imencode(".jpg", np.hstack([
                    cv2.imdecode(np.frombuffer(drawing(i), np.uint8), cv2.IMREAD_COLOR)
                    for i in (0, 1, 1)
                ]))[1].tobytes()
                leave()
                assert scan(drawing(0, -8)) == ("DENIED", "confirm_face")
                assert scan(group) == ("GRANTED", "authorized")
                page.locator("#filterPerson").select_option(label="Tất cả")
                page.get_by_role("button", name="Lọc", exact=True).click()
                page.locator('[data-category="success"]').click()
                expect(page.locator("#events tr").first).to_contain_text("Đã mở cửa")
                expect(page.locator("#events tr").first).to_contain_text("3. ")
                page.locator('[data-page="faces"]').click()
                expect(page.locator("#faceList li")).to_have_count(3)
                assert scan(drawing(0, -6)) == ("DENIED", "pulse_active")
                time.sleep(4.25)
                client.acks.join()
                assert scan(drawing(0, -4)) == ("DENIED", "cooldown")
                assert scan(drawing(0, -3)) == ("DENIED", "cooldown")
                expect(page.locator("#visit")).to_contain_text("Đã giữ lượt")
                for _ in range(5):
                    time.sleep(1)
                    decision, reason = scan(empty)
                    if decision == "GRANTED":
                        break
                if decision != "GRANTED":
                    time.sleep(1.1)
                    decision, reason = scan(empty)
                assert (decision, reason) == ("GRANTED", "authorized_wait")
                assert scan(empty) == ("DENIED", "no_face")
                expect(page.locator("#frameStatus")).to_contain_text("Dừng cấp block")
                expect(page.locator("#frameStatus")).to_contain_text("Ảnh cũ", timeout=6500)
                expect(page.locator("#visit")).to_contain_text("Chưa thể xác thực")
                expect(page.locator("#preview")).to_be_visible()
                expect(page.locator("#connection")).to_contain_text("chậm", timeout=4000)
                expect(page.locator("#manual")).to_be_disabled()
                assert scan(empty) == ("DENIED", "no_face")
                expect(page.locator("#frameStatus")).to_contain_text("Dừng cấp block")
                page.context.set_offline(True)
                expect(page.locator("#network")).to_be_visible(timeout=8000)
                expect(page.locator("#preview")).to_be_hidden()
                expect(page.locator("#relayStatus")).to_contain_text("chưa rõ trạng thái relay")
                time.sleep(3.6)
                page.context.set_offline(False)
                expect(page.locator("#network")).to_be_hidden(timeout=8000)
                expect(page.locator("#relayStatus")).to_contain_text("Không có ảnh mới")
                expect(page.locator("#preview")).to_be_hidden()
                client.acks.join()
                assert scan(empty) == ("DENIED", "no_face")
                expect(page.locator("#relayStatus")).to_contain_text("đã ngắt")
                expect(page.locator("#mode")).to_contain_text("Giả lập")
                page.get_by_role("button", name="Đăng xuất").click()
                expect(page.locator("#login")).to_be_visible()
                expect(page.locator("#preview")).to_be_hidden()
                assert not errors
                browser.close()
        finally:
            if client:
                client.close()
            server.should_exit = True
            thread.join(10)
