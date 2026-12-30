"""Offline unit and end-to-end tests for the fast Vision-JSON D1 GUI runner."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from harbor.environments.base import ExecResult

from team_agent import d1_gui, d1_gui_runner, d1_tools


class LocalExecEnv:
    async def upload_file(self, source, target):
        shutil.copyfile(source, target)

    async def download_file(self, source, target):
        shutil.copyfile(source, target)

    async def exec(self, command, timeout_sec=60):
        proc = await asyncio.create_subprocess_shell(
            command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout_sec)
        return ExecResult(stdout=out.decode(), stderr=err.decode(), return_code=proc.returncode)


class MockMultiPageDesktop:
    """Realistic 1280x720 desktop mock with dark sidebar, 2 pages, and 2-step confirmation modal."""

    def __init__(self, root: Path):
        self.root = root
        self.view = "list"
        self.page = 0
        self.page_size = 2
        self.rows = [
            {"code": "PC-4501", "dept": "Phòng Kỹ thuật", "amount": 8_000_000, "status": "Chờ duyệt",
             "reason": "", "head": True, "director": True, "stamp": True},
            {"code": "PC-4502", "dept": "Phòng Kỹ thuật", "amount": 12_000_000, "status": "Chờ duyệt",
             "reason": "", "head": True, "director": True, "stamp": True},
            {"code": "PC-4503", "dept": "Phòng Kế toán", "amount": 5_000_000, "status": "Chờ duyệt",
             "reason": "", "head": True, "director": True, "stamp": False},
            {"code": "PC-4504", "dept": "Phòng Kỹ thuật", "amount": 6_000_000, "status": "Chờ duyệt",
             "reason": "", "head": True, "director": True, "stamp": False},
        ]
        self.detail_code = None
        self.pending_confirm = None
        self.typed_reason = ""
        self.writes: list[str] = []
        self.actions: list[dict] = []

    def _row(self, code):
        return next(r for r in self.rows if r["code"] == code)

    def _visible(self):
        return self.rows[self.page * self.page_size:(self.page + 1) * self.page_size]

    def render_png(self) -> bytes:
        im = Image.new("RGB", (1280, 720), "#f8fafc")
        draw = ImageDraw.Draw(im)
        draw.rectangle((0, 0, 220, 720), fill="#1e293b")
        draw.text((24, 32), "Dong Do ERP", fill="#f8fafc")
        draw.text((24, 96), "Danh sach phieu chi", fill="#93c5fd")
        if self.view == "list":
            draw.text((250, 48), "Quy che duyet phieu chi (PDF)", fill="#1d4ed8")
            draw.text((250, 96), f"Trang {self.page + 1}/2", fill="#0f172a")
            for idx, r in enumerate(self._visible()):
                y = 160 + idx * 70
                draw.text((260, y), r["code"], fill="#1d4ed8")
                draw.text((400, y), r["dept"], fill="#0f172a")
                draw.text((620, y), f"{r['amount']:,}", fill="#0f172a")
                draw.text((800, y), r["status"], fill="#0f172a")
            if self.page == 0:
                draw.text((600, 420), "Trang sau >", fill="#1d4ed8")
        elif self.view == "policy":
            draw.rectangle((220, 0, 1280, 720), fill="#e5e7eb")
            draw.text((280, 80), "Han muc: 10.000.000 VND. Vuot: VUOT_HAN_MUC. Thieu dau: THIEU_DAU.", fill="#111827")
        elif self.view == "detail":
            r = self._row(self.detail_code)
            draw.text((260, 80), f"{r['code']} - {r['dept']} - {r['amount']:,}", fill="#0f172a")
            draw.text((260, 130), f"Trang thai: {r['status']} {r['reason']}", fill="#0f172a")
            if r["status"] == "Chờ duyệt":
                draw.rectangle((260, 220, 400, 260), fill="#15803d")
                draw.text((295, 232), "Duyet", fill="#ffffff")
                draw.rectangle((450, 220, 760, 260), outline="#64748b", fill="#ffffff")
                draw.text((465, 232), self.typed_reason or "Ma ly do", fill="#111827")
                draw.rectangle((790, 220, 930, 260), fill="#b91c1c")
                draw.text((825, 232), "Tu choi", fill="#ffffff")
        elif self.view == "confirm":
            action, code, reason = self.pending_confirm
            draw.rectangle((360, 180, 920, 460), fill="#ffffff", outline="#334155")
            draw.text((400, 220), f"Xac nhan {action} {code} {reason or ''}", fill="#0f172a")
            draw.rectangle((500, 340, 660, 385), fill="#1d4ed8")
            draw.text((540, 355), "Xac nhan", fill="#ffffff")
        out = self.root / "wire.png"
        im.save(out)
        return out.read_bytes()

    def dispatch(self, action: dict):
        self.actions.append(action)
        kind = action.get("type")
        if kind == "key":
            keys = action.get("keys") or []
            if self.view == "policy" and keys in (["ctrl", "w"], ["alt", "Left"]):
                self.view = "list"
            elif self.view in ("detail", "confirm") and keys == ["alt", "Left"]:
                self.view = "list"
                self.detail_code = None
                self.pending_confirm = None
            elif self.view == "list" and keys == ["Page_Down"] and self.page == 0:
                self.page = 1
        elif kind == "type" and self.view == "detail":
            self.typed_reason = str(action.get("text") or "")
        elif kind == "click":
            x, y = int(action["x"]), int(action["y"])
            if self.view == "list":
                if 240 <= x <= 520 and 35 <= y <= 75:
                    self.view = "policy"
                elif 580 <= x <= 720 and 400 <= y <= 450 and self.page == 0:
                    self.page = 1
                else:
                    for idx, r in enumerate(self._visible()):
                        ry = 160 + idx * 70
                        if 250 <= x <= 390 and ry - 10 <= y <= ry + 25:
                            self.view = "detail"
                            self.detail_code = r["code"]
                            self.typed_reason = ""
                            break
            elif self.view == "detail":
                r = self._row(self.detail_code)
                if 260 <= x <= 400 and 220 <= y <= 260 and r["status"] == "Chờ duyệt":
                    self.pending_confirm = ("approve", r["code"], None)
                    self.view = "confirm"
                elif 790 <= x <= 930 and 220 <= y <= 260 and r["status"] == "Chờ duyệt":
                    self.pending_confirm = ("reject", r["code"], self.typed_reason)
                    self.view = "confirm"
            elif self.view == "confirm" and 500 <= x <= 660 and 340 <= y <= 385:
                act, code, reason = self.pending_confirm
                r = self._row(code)
                self.writes.append(code)
                r["status"] = "Đã duyệt" if act == "approve" else "Từ chối"
                r["reason"] = reason or ""
                self.pending_confirm = None
                self.view = "detail"


class D1GuiRunnerTests(unittest.IsolatedAsyncioTestCase):
    def test_mislabeled_buttons_use_complete_dropdown_on_one_view(self):
        info = dict(ui_mode="buttons", action_on_bottom=True, status_select_point="K4",
                    reason_input_point="K5", save_point="K2", reject_point=None)
        det = dict(scrolled=True, links={"K2": [60, 142]},
                   bottom_links={"K2": [66, 534], "K4": [59, 604], "K5": [444, 604]})
        actions, bottom = d1_gui_runner._voucher_actions(info, det, "reject", "MISSING")
        self.assertTrue(bottom)
        self.assertEqual([(a["x"], a["y"]) for a in actions if a["type"] == "click"],
                         [(59, 604), (444, 604), (66, 534)])
        self.assertEqual(actions[1]["keys"], ["End"])
        self.assertEqual(actions[-2]["text"], "MISSING")
        info["action_on_bottom"] = False
        actions, bottom = d1_gui_runner._voucher_actions(info, det, "approve", None)
        self.assertTrue(bottom)
        self.assertEqual(actions[1]["keys"], ["Down"])
        self.assertEqual(actions[-1]["y"], 534)
        del det["bottom_links"]["K2"]
        with self.assertRaisesRegex(RuntimeError, "one viewport"):
            d1_gui_runner._voucher_actions(info, det, "reject", "MISSING")

    def test_mislabeled_dropdown_uses_distinct_buttons(self):
        info = dict(ui_mode="dropdown", status_select_point="K1", save_point="K1",
                    reject_point="K3", reason_input_point="K2")
        det = dict(links={"K1": [120, 180], "K2": [240, 180], "K3": [300, 180]})
        actions, bottom = d1_gui_runner._voucher_actions(info, det, "reject", "LIMIT")
        self.assertFalse(bottom)
        self.assertEqual(actions[-1], {"type": "click", "x": 300, "y": 180})
        self.assertNotIn(["End"], [a.get("keys") for a in actions])

    def test_compute_voucher_decision_rules_and_priority(self):
        policy = {
            "limit": 10_000_000,
            "limit_inclusive": True,
            "reasons": {
                "over_limit": "VUOT_HAN_MUC",
                "missing_head": "THIEU_CHU_KY_TP",
                "missing_director": "THIEU_CHU_KY_GD",
                "missing_stamp": "THIEU_DAU",
            },
            "priority": ["over_limit", "missing_head", "missing_director", "missing_stamp"],
            "valid_codes": ["VUOT_HAN_MUC", "THIEU_CHU_KY_TP", "THIEU_CHU_KY_GD", "THIEU_DAU", "SAI_NOI_DUNG"],
            "director_required_above": 5_000_000,
        }
        self.assertEqual(
            d1_gui_runner.compute_voucher_decision(
                {"amount": 10_000_000, "has_head_signature": True, "has_director_signature": True, "has_director_stamp": True},
                policy,
            ),
            ("approve", None),
        )
        # Over-limit beats missing stamp under priority order.
        self.assertEqual(
            d1_gui_runner.compute_voucher_decision(
                {"amount": 12_000_000, "has_head_signature": True, "has_director_signature": False, "has_director_stamp": False},
                policy,
            ),
            ("reject", "VUOT_HAN_MUC"),
        )
        # Amount below director_required_above does not require director signature/stamp.
        self.assertEqual(
            d1_gui_runner.compute_voucher_decision(
                {"amount": 4_000_000, "has_head_signature": True, "has_director_signature": False, "has_director_stamp": False},
                policy,
            ),
            ("approve", None),
        )
        # Missing stamp above threshold triggers THIEU_DAU.
        self.assertEqual(
            d1_gui_runner.compute_voucher_decision(
                {"amount": 6_000_000, "has_head_signature": True, "has_director_signature": True, "has_director_stamp": False},
                policy,
            ),
            ("reject", "THIEU_DAU"),
        )
        # Extra violation validated against valid_codes.
        self.assertEqual(
            d1_gui_runner.compute_voucher_decision(
                {"amount": 1_000_000, "has_head_signature": True, "extra_violation": "SAI_NOI_DUNG"},
                policy,
            ),
            ("reject", "SAI_NOI_DUNG"),
        )
        with self.assertRaises(ValueError):
            d1_gui_runner.compute_voucher_decision(
                {"amount": 1_000_000, "has_head_signature": True, "extra_violation": "UNKNOWN_CODE"},
                policy,
            )

    async def test_vision_workflow_end_to_end_multipage_and_confirm_modal(self):
        await self._run_desktop()

    async def test_intermediate_history_view_reordered_and_missed_second_row(self):
        await self._run_desktop(intermediate=True)

    async def _run_desktop(self, intermediate=False):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            token = root / ".gui_token"
            token.write_text("test-token")
            work = root / "gui_work"
            answer_path = root / "answer.json"
            desk = MockMultiPageDesktop(root)
            if intermediate:
                # After saving, back traverses a different page before returning to the
                # list. No second list read identifies the remaining voucher.
                dispatch = desk.dispatch

                def through_history(action):
                    if action.get("keys") == ["alt", "Left"] and desk.writes == ["PC-4501"]:
                        if desk.view == "detail":
                            desk.view = "intermediate"
                            return
                        if desk.view == "intermediate":
                            desk.rows[:2] = reversed(desk.rows[:2])
                            desk.view = "list"
                            return
                    dispatch(action)

                desk.dispatch = through_history

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    if self.path != "/v1/screenshot":
                        self.send_error(404)
                        return
                    data = desk.render_png()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def do_POST(self):
                    if self.path != "/v1/action":
                        self.send_error(404)
                        return
                    action = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    desk.dispatch(action)
                    self.send_response(204)
                    self.end_headers()

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{server.server_address[1]}"

            async def fake_tool(name, args):
                if name == "execute":
                    import io
                    from contextlib import redirect_stdout
                    buf = io.StringIO()
                    snippet = args["code"].replace("import json, d1_gui\n", "")
                    with redirect_stdout(buf):
                        exec(snippet, {"d1_gui": d1_gui, "json": json})
                    return f"exit_code: 0\nstdout:\n{buf.getvalue()}\nstderr:\n", None
                if name == "view_image":
                    return "ok", "data:image/png;base64,fake"
                raise AssertionError(name)

            llm_calls = 0

            async def fake_read_screen(content):
                nonlocal llm_calls
                llm_calls += 1
                prompt = content[0]["text"]
                if "Đọc KỸ toàn bộ" in prompt:
                    return json.dumps({
                        "limit": 10_000_000,
                        "limit_inclusive": True,
                        "reasons": {
                            "over_limit": "VUOT_HAN_MUC",
                            "missing_head": "THIEU_CHU_KY",
                            "missing_director": "THIEU_CHU_KY",
                            "missing_stamp": "THIEU_DAU",
                        },
                        "priority": ["over_limit", "missing_head", "missing_director", "missing_stamp"],
                        "valid_codes": ["VUOT_HAN_MUC", "THIEU_CHU_KY", "THIEU_DAU"],
                        "rules_summary": "Limit 10M; reject VUOT_HAN_MUC or THIEU_DAU",
                    })
                if "Đây là trang danh sách" in prompt:
                    if intermediate and desk.page == 0 and desk.writes:
                        self.assertEqual(desk.view, "list")
                        return json.dumps({"vouchers": [], "next_page": [640, 428], "has_more": True})
                    if desk.page == 0:
                        vouchers = [
                            {"code": r["code"], "link": [300, 168 + i * 70]}
                            for i, r in enumerate(desk._visible())
                            if r["dept"] == "Phòng Kỹ thuật" and r["status"] == "Chờ duyệt"
                        ]
                        out = {"policy_link": [320, 55], "vouchers": vouchers,
                               "next_page": [640, 428], "has_more": True}
                    else:
                        vouchers = [
                            {"code": r["code"], "link": [300, 168 + i * 70]}
                            for i, r in enumerate(desk._visible())
                            if r["dept"] == "Phòng Kỹ thuật" and r["status"] == "Chờ duyệt"
                        ]
                        out = {"policy_link": [320, 55], "vouchers": vouchers,
                               "next_page": None, "has_more": False}
                    return json.dumps(out)
                if "Đọc chi tiết phiếu chi" in prompt:
                    r = desk._row(desk.detail_code)
                    return json.dumps({
                        "code": r["code"], "department": r["dept"], "status": r["status"],
                        "amount": r["amount"], "doc_amount": r["amount"],
                        "has_head_signature": r["head"], "has_director_signature": r["director"],
                        "has_director_stamp": r["stamp"], "extra_violation": None,
                        "ui_mode": "buttons", "action_on_bottom": False,
                        "approve_point": [330, 240], "reject_point": [860, 240],
                        "reason_input_point": [550, 240],
                    })
                if "Kiểm tra màn hình sau khi bấm" in prompt:
                    if desk.view == "confirm":
                        act, code, reason = desk.pending_confirm
                        return json.dumps({
                            "needs_confirm": True, "confirm_point": [580, 362],
                            "confirm_action": act, "code": code,
                            "status": "Chờ duyệt", "reason": reason,
                        })
                    r = desk._row(desk.detail_code)
                    return json.dumps({"needs_confirm": False, "code": r["code"],
                                       "status": r["status"], "reason": r["reason"] or None})
                if "Đọc lại kết quả đã lưu" in prompt:
                    r = desk._row(desk.detail_code)
                    return json.dumps({"code": r["code"], "status": r["status"], "reason": r["reason"] or None})
                raise AssertionError(f"Unexpected prompt: {prompt[:120]}")

            try:
                ok = await d1_gui_runner.run_vision_workflow(
                    "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
                    str(root),
                    fake_tool,
                    fake_read_screen,
                    work_dir=str(work),
                    answer_path=str(answer_path),
                    base_url=base_url,
                    token_file=str(token),
                )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)

            self.assertTrue(ok)
            self.assertEqual(json.loads(answer_path.read_text(encoding="utf-8")), {
                "da_duyet": ["PC-4501"],
                "tu_choi": {"PC-4502": "VUOT_HAN_MUC", "PC-4504": "THIEU_DAU"},
                "tong_tien_duyet": 8_000_000,
            })
            # Other department (PC-4503) must remain untouched; no duplicate writes.
            self.assertEqual(desk._row("PC-4503")["status"], "Chờ duyệt")
            self.assertEqual(desk.writes, ["PC-4501", "PC-4502", "PC-4504"])
            self.assertLessEqual(llm_calls, 18)

    async def test_vision_workflow_fallback_before_write_and_stop_on_unconfirmed_write(self):
        async def failing_tool(name, args):
            return "exit_code: 1\nstderr:\nConnection refused", None

        async def never_read(_):
            raise AssertionError("Should not call LLM before initial screenshot succeeds")

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
            "/tmp",
            failing_tool,
            never_read,
        )
        self.assertFalse(ok)

        # Simulate post-write verification still showing Pending -> must raise RuntimeError (no double-write).
        writes = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", "data:image/png;base64,fake"
            code = args["code"]
            if "prepare_gui_screen(label='list_0'" in code or "label='list_p0_r'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/a.png", "annotated": "/tmp/a.png", "sha256": "h1",
                    "viewport_changed": True, "links": {"L1": [300, 50, 250, 40, 350, 60],
                                                        "L2": [300, 170, 250, 160, 350, 180]},
                    "scrolled": False, "bottom_annotated": None, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "PC-1_after" in code or "PC-1_retry" in code:
                writes.append("PC-1")
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/b.png", "annotated": "/tmp/b.png", "sha256": "h1",
                "viewport_changed": True, "links": {}, "scrolled": False,
                "bottom_annotated": None, "doc_zoom": None,
            }), None

        async def read_pending(content):
            text = content[0]["text"]
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 10_000_000, "reasons": {"over_limit": "VUOT_HAN_MUC"},
                    "valid_codes": ["VUOT_HAN_MUC"],
                })
            if "Đây là trang danh sách" in text:
                return json.dumps({"policy_link": "L1", "vouchers": [{"code": "PC-1", "link": "L2"}], "next_page": None})
            if "Đọc chi tiết phiếu chi" in text:
                return json.dumps({
                    "code": "PC-1", "department": "Phòng Kỹ thuật", "status": "Chờ duyệt",
                    "amount": 5_000_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                    "approve_point": [300, 240],
                })
            if "VẪN đang 'Chờ duyệt'" in text:
                return json.dumps({"action_point": [300, 240], "reason_already_filled": True})
            return json.dumps({"needs_confirm": False, "code": "PC-1", "status": "Chờ duyệt", "reason": None})

        with self.assertRaisesRegex(RuntimeError, "Unconfirmed write for PC-1"):
            await d1_gui_runner.run_vision_workflow(
                "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
                "/tmp",
                fake_tool,
                read_pending,
            )
        # Exactly 1 initial attempt + 1 bounded retry when status explicitly stayed pending.
        self.assertEqual(writes, ["PC-1", "PC-1"])

    def test_detect_form_controls_colored_input_and_native_gray_button(self):
        from team_agent import d1_visual as visual

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "controls.png"
            im = Image.new("RGB", (1280, 720), "#f8fafc")
            draw = ImageDraw.Draw(im)
            # Dark left sidebar
            draw.rectangle((0, 0, 220, 720), fill="#1e293b")
            # Green Approve button
            draw.rectangle((260, 220, 390, 256), fill="#15803d")
            draw.text((295, 232), "Duyet", fill="#ffffff")
            # Bordered white <input> box
            draw.rectangle((430, 220, 720, 256), fill="#ffffff", outline="#94a3b8", width=1)
            draw.text((442, 232), "Ma ly do", fill="#64748b")
            # Red Reject button
            draw.rectangle((750, 220, 880, 256), fill="#b91c1c")
            draw.text((785, 232), "Tu choi", fill="#ffffff")
            # Native light-gray HTML <button>
            draw.rectangle((260, 300, 380, 334), fill="#efefef", outline="#767676", width=1)
            draw.text((290, 311), "Quay lai", fill="#111827")
            im.save(path)

            controls = visual.detect_form_controls(path)
            centers = [((b[0] + b[2]) // 2, (b[1] + b[3]) // 2) for b in controls.values()]
            self.assertTrue(any(260 <= cx <= 390 and 220 <= cy <= 256 for cx, cy in centers), controls)
            self.assertTrue(any(430 <= cx <= 720 and 220 <= cy <= 256 for cx, cy in centers), controls)
            self.assertTrue(any(750 <= cx <= 880 and 220 <= cy <= 256 for cx, cy in centers), controls)
            self.assertTrue(any(260 <= cx <= 380 and 300 <= cy <= 334 for cx, cy in centers), controls)

    async def test_vision_workflow_reuses_same_view_and_safe_single_retry_on_pending(self):
        events = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", "data:image/png;base64,fake"
            code = args["code"]
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 50, 250, 40, 350, 60], "L2": [300, 170, 250, 160, 350, 180]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='list_p0_r'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0r.png", "annotated": "/tmp/l0r.png", "sha256": "h0_minor",
                    "viewport_changed": False, "same_view": True,
                    "links": {"L1": [300, 50, 250, 40, 350, 60], "L2": [300, 170, 250, 160, 350, 180]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "_det" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d.png", "annotated": "/tmp/d.png", "sha256": "hd",
                    "viewport_changed": True, "same_view": None,
                    "links": {"K1": [325, 240, 260, 220, 390, 260]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "_after'" in code:
                events.append("first_click")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/a1.png", "annotated": "/tmp/a1.png", "sha256": "ha1",
                    "viewport_changed": False, "same_view": None,
                    "links": {"K1": [325, 240, 260, 220, 390, 260]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "_retry'" in code:
                events.append("retry_click")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/a2.png", "annotated": "/tmp/a2.png", "sha256": "ha2",
                    "viewport_changed": True, "same_view": None,
                    "links": {"K1": [580, 360, 500, 340, 660, 380]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "_p2_conf'" in code:
                events.append("confirm_click")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/ac.png", "annotated": "/tmp/ac.png", "sha256": "hac",
                    "viewport_changed": True, "same_view": None,
                    "links": {}, "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "finalize_gui_report" in code:
                events.append("finalized")
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            if "_recheck_pre'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/r1.png", "annotated": "/tmp/r1.png", "sha256": "ha1",
                    "viewport_changed": False, "same_view": True,
                    "links": {"K1": [325, 240]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/x.png", "annotated": "/tmp/x.png", "sha256": "h0",
                "viewport_changed": False, "same_view": True,
                "links": {}, "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        list_reads = 0

        async def read_fn(content):
            nonlocal list_reads
            text = content[0]["text"]
            if "Đây là trang danh sách" in text:
                list_reads += 1
                vouchers = [{"code": "PC-99", "link": "L2"}] if list_reads == 1 else []
                return json.dumps({"policy_link": "L1", "vouchers": vouchers, "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 10_000_000, "reasons": {"over_limit": "VUOT_HAN_MUC"},
                    "valid_codes": ["VUOT_HAN_MUC"],
                })
            if "Đọc chi tiết phiếu chi" in text:
                return json.dumps({
                    "code": "PC-99", "department": "Phòng Kỹ thuật", "status": "Chờ duyệt",
                    "amount": 5_000_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                    "approve_point": "K1",
                })
            if "VẪN đang 'Chờ duyệt'" in text:
                return json.dumps({"action_point": "K1", "reason_already_filled": True})
            if "Kiểm tra màn hình sau khi bấm" in text:
                if "retry_click" in events:
                    return json.dumps({"needs_confirm": True, "confirm_point": "K1",
                                       "confirm_action": "approve", "code": "PC-99", "status": "Chờ duyệt"})
                return json.dumps({"needs_confirm": False, "code": "PC-99", "status": "Chờ duyệt"})
            if "Kiểm tra lại trạng thái hiện tại" in text:
                return json.dumps({"code": "PC-99", "status": "Chờ duyệt", "reason": None, "form_still_editable": True})
            if "Đọc lại kết quả đã lưu" in text:
                return json.dumps({"code": "PC-99", "status": "Đã duyệt", "reason": None})
            raise AssertionError(text[:120])

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
            "/tmp",
            fake_tool,
            read_fn,
        )
        self.assertTrue(ok)
        self.assertEqual(events, ["first_click", "retry_click", "confirm_click", "finalized"])
        # 1 initial list read (reused after PDF via same_view=True) + 1 post-page audit read.
        self.assertEqual(list_reads, 2)

    def test_clean_reason_and_status_matches_normalization(self):
        self.assertEqual(d1_gui_runner._clean_reason("VUOT HAN MUC"), "VUOT_HAN_MUC")
        self.assertEqual(d1_gui_runner._clean_reason("vuot-han-muc"), "VUOT_HAN_MUC")
        self.assertEqual(d1_gui_runner._clean_reason("  VUOT_HAN_MUC.  "), "VUOT_HAN_MUC")
        self.assertIsNone(d1_gui_runner._clean_reason("VUOT_HAN_MUC | THIEU_DAU"))
        self.assertTrue(d1_gui_runner._status_matches("rejected", "VUOT HAN MUC", "reject", "VUOT_HAN_MUC"))
        self.assertTrue(d1_gui_runner._status_matches("rejected", "vuot-han-muc.", "reject", "VUOT_HAN_MUC"))
        self.assertFalse(d1_gui_runner._status_matches("rejected", "WRONG REASON", "reject", "VUOT_HAN_MUC"))
        self.assertFalse(d1_gui_runner._status_matches("rejected", "VUOT_HAN_MUC | THIEU_DAU", "reject", "VUOT_HAN_MUC"))

    async def test_call_helper_recovers_from_truncated_stdout_preview(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            huge_links = {f"L{i}": [100 + i, 200] for i in range(1, 220)}
            full_payload = {
                "path": str(root / "l0.png"),
                "annotated": str(root / "l0.png"),
                "sha256": "h_big",
                "viewport_changed": True,
                "same_view": None,
                "links": huge_links,
                "scrolled": False,
                "bottom_annotated": None,
                "bottom_links": {},
                "doc_zoom": None,
                "padding": "x" * 2000,
            }
            full_json = json.dumps(full_payload, ensure_ascii=False, separators=(",", ":"))
            self.assertGreater(len(full_json), 3500)
            stdout_file = root / "full.stdout"
            stdout_file.write_text(full_json + "\n", encoding="utf-8")

            chunk_reads = 0

            async def fake_tool(name, args):
                nonlocal chunk_reads
                if name == "view_image":
                    return "ok", "data:image/png;base64,fake"
                code = args["code"]
                if "with open(" in code and "_f.seek(" in code:
                    chunk_reads += 1
                    import io
                    from contextlib import redirect_stdout
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        exec(code, {})
                    return f"exit_code: 0\nstdout:\n{buf.getvalue()}\nstderr:\n", None
                if "label='list_0'" in code:
                    preview = full_json[:1300]
                    return (
                        f"exit_code: 0\nstdout:\n{preview}\n"
                        f"[Preview only. Full stdout: {stdout_file}. Aggregate locally and verify coverage.]\nstderr:\n",
                        None,
                    )
                if "open_policy_pdf_pages" in code:
                    return "exit_code: 0\nstdout:\n" + json.dumps({
                        "opened_visually": True, "page_paths": [str(root / "p1.png")], "warnings": [],
                    }), None
                if "finalize_gui_report" in code:
                    return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": str(root / "l0r.png"), "annotated": str(root / "l0r.png"), "sha256": "h_big",
                    "viewport_changed": False, "same_view": True, "links": {},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None

            async def read_fn(content):
                text = content[0]["text"]
                if "Đây là trang danh sách" in text:
                    return json.dumps({"policy_link": "L1", "vouchers": [], "next_page": None})
                if "Đọc KỸ toàn bộ" in text:
                    return json.dumps({
                        "limit": 10_000_000, "reasons": {"over_limit": "VUOT_HAN_MUC"},
                        "valid_codes": ["VUOT_HAN_MUC"],
                    })
                raise AssertionError(text[:120])

            ok = await d1_gui_runner.run_vision_workflow(
                "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
                str(root),
                fake_tool,
                read_fn,
            )
            self.assertTrue(ok)
            self.assertGreaterEqual(chunk_reads, 2)

    async def test_prepare_gui_screen_compact_links_and_same_view_tolerance(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            token = root / ".gui_token"
            token.write_text("test-token")
            work = root / "gui_work"
            state = {"mode": "base"}

            def render():
                im = Image.new("RGB", (1280, 720), "#f8fafc")
                draw = ImageDraw.Draw(im)
                draw.rectangle((0, 0, 220, 720), fill="#1e293b")
                draw.text((260, 180), "PC-4501", fill="#1d4ed8")
                draw.text((260, 250), "PC-4502", fill="#1d4ed8")
                if state["mode"] == "chrome_and_visited":
                    # Top Chrome bar change (y < 92) + tiny visited link tint (< 1.5% body change)
                    draw.rectangle((0, 0, 1280, 88), fill="#cbd5e1")
                    draw.rectangle((260, 180, 320, 194), fill="#6b21a8")
                elif state["mode"] == "body_changed":
                    # Major body content change
                    draw.rectangle((250, 160, 1200, 620), fill="#111827")
                out = root / "shot.png"
                im.save(out)
                return out.read_bytes()

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    data = render()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def do_POST(self):
                    self.rfile.read(int(self.headers.get("Content-Length", "0")))
                    self.send_response(204)
                    self.end_headers()

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                base = d1_gui.prepare_gui_screen(
                    label="base", with_links=True, with_grid=False,
                    work_dir=work, base_url=base_url, token_file=token,
                )
                self.assertTrue(base["links"])
                for coords in base["links"].values():
                    self.assertEqual(len(coords), 2)
                    self.assertTrue(all(type(v) is int for v in coords))

                state["mode"] = "chrome_and_visited"
                minor = d1_gui.prepare_gui_screen(
                    label="minor", with_links=True, with_grid=False,
                    compare_to=base["path"], work_dir=work, base_url=base_url, token_file=token,
                )
                self.assertTrue(minor["same_view"])

                state["mode"] = "body_changed"
                major = d1_gui.prepare_gui_screen(
                    label="major", with_links=False, with_grid=False,
                    compare_to=base["path"], work_dir=work, base_url=base_url, token_file=token,
                )
                self.assertFalse(major["same_view"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)

    async def test_same_view_preserves_turn1_links_without_rereading_list(self):
        events = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", "data:image/png;base64,fake"
            code = args["code"]
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 50], "L2": [310, 175]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='list_p0_r'" in code:
                # Deliberately shift links in refreshed response: same_view=True must keep Turn 1's [310, 175].
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0r.png", "annotated": "/tmp/l0r.png", "sha256": "h0_minor",
                    "viewport_changed": False, "same_view": True,
                    "links": {"L1": [300, 50], "L2": [999, 699]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "_det" in code:
                events.append(code)
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d.png", "annotated": "/tmp/d.png", "sha256": "hd",
                    "viewport_changed": True, "same_view": None,
                    "links": {"K1": [325, 240]},
                    "scrolled": False, "bottom_annotated": None, "bottom_links": {},
                    "doc_zoom": "/tmp/doc.png",
                    "doc_red_ink": {"red_ink_px": 0, "stamp_like": False},
                }), None
            if "finalize_gui_report" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/x.png", "annotated": "/tmp/x.png", "sha256": "hx",
                "viewport_changed": True, "same_view": None,
                "links": {}, "scrolled": False, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        list_reads = 0

        async def read_fn(content):
            nonlocal list_reads
            text = content[0]["text"]
            if "Đây là trang danh sách" in text:
                list_reads += 1
                vouchers = [{"code": "PC-7", "link": "L2"}] if list_reads == 1 else []
                return json.dumps({"policy_link": "L1", "vouchers": vouchers, "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 10_000_000, "reasons": {"over_limit": "VUOT_HAN_MUC"},
                    "valid_codes": ["VUOT_HAN_MUC"],
                })
            if "Đọc chi tiết phiếu chi" in text:
                self.assertIn("gần như KHÔNG thấy pixel mực đỏ", text)
                return json.dumps({
                    "code": "PC-7", "department": "Phòng Kỹ thuật", "status": "Chờ duyệt",
                    "amount": 5_000_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                    "approve_point": "K1",
                })
            return json.dumps({"needs_confirm": False, "code": "PC-7", "status": "Đã duyệt", "reason": None})

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
            "/tmp",
            fake_tool,
            read_fn,
        )
        self.assertTrue(ok)
        self.assertEqual(list_reads, 2)
        self.assertTrue(any("'x': 310, 'y': 175" in c for c in events), events)

    def test_detect_doc_red_ink(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Stamp-like red circular ring in interior.
            p_stamp = root / "stamp.png"
            im = Image.new("RGB", (600, 320), "#ffffff")
            draw = ImageDraw.Draw(im)
            draw.ellipse((240, 100, 350, 210), outline="#c81e1e", width=4)
            draw.ellipse((254, 114, 336, 196), outline="#c81e1e", width=2)
            draw.text((272, 148), "DA KY", fill="#c81e1e")
            im.save(p_stamp)
            res_stamp = d1_gui._detect_doc_red_ink(p_stamp)
            self.assertTrue(res_stamp["stamp_like"], res_stamp)

            # 2) Blank / black text only.
            p_blank = root / "blank.png"
            im = Image.new("RGB", (600, 320), "#ffffff")
            draw = ImageDraw.Draw(im)
            draw.text((80, 120), "Phieu chi so PC-100 - 5.000.000 VND", fill="#111827")
            im.save(p_blank)
            res_blank = d1_gui._detect_doc_red_ink(p_blank)
            self.assertIs(res_blank["stamp_like"], False, res_blank)

            # 3) Red outer border frame only (cropped out by 5%..95% interior).
            p_border = root / "border.png"
            im = Image.new("RGB", (600, 320), "#ffffff")
            draw = ImageDraw.Draw(im)
            draw.rectangle((4, 4, 595, 315), outline="#dc2626", width=6)
            im.save(p_border)
            res_border = d1_gui._detect_doc_red_ink(p_border)
            self.assertIs(res_border["stamp_like"], False, res_border)

            # 4) Solid red rectangular button only (filtered out by 20x20 block density > 0.72).
            p_btn = root / "button.png"
            im = Image.new("RGB", (600, 320), "#ffffff")
            draw = ImageDraw.Draw(im)
            draw.rectangle((200, 120, 340, 180), fill="#dc2626")
            im.save(p_btn)
            res_btn = d1_gui._detect_doc_red_ink(p_btn)
            self.assertIs(res_btn["stamp_like"], False, res_btn)

    def test_chrome_toolbar_filter_and_table_row_dedupe(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1) Chromium-like 1280x720 screenshot with address bar + 8 multi-column blue rows.
            p_chrome = root / "chrome_list.png"
            im = Image.new("RGB", (1280, 720), "#f8fafc")
            draw = ImageDraw.Draw(im)
            # Chrome tab strip + light address bar + separator edge around y=84
            draw.rectangle((0, 0, 1280, 42), fill="#dee1e6")
            draw.rectangle((0, 42, 1280, 84), fill="#ffffff")
            draw.line((0, 85, 1280, 85), fill="#cbd5e1", width=2)
            draw.text((260, 56), "gui.local:8000/vouchers", fill="#1d4ed8")
            # Policy link below toolbar (must be preserved)
            draw.text((40, 120), "Quy che PDF", fill="#1d4ed8")
            # 8 voucher rows, each with 5 blue text runs across columns
            for r in range(8):
                y = 200 + r * 36
                for x in (40, 220, 420, 640, 860):
                    draw.text((x, y), f"PC-450{r}", fill="#1d4ed8")
            # Non-table pager link (aligned at x=600, not repeating col x=40)
            draw.text((600, 560), "Next page", fill="#1d4ed8")
            im.save(p_chrome)

            self.assertTrue(d1_gui._has_browser_chrome(p_chrome))
            _, links = d1_gui._annotate_screen(
                p_chrome, root / "chrome_list_ann.png",
                with_grid=False, with_links=True, dedupe_rows=True, max_links=50,
            )
            pts = list(links.values())
            # URL bar link (y < 86) must be dropped.
            self.assertFalse(any(y < 86 for _, y in pts), links)
            # Policy link near y=120 preserved.
            self.assertTrue(any(110 <= y <= 140 for _, y in pts), links)
            # Exactly 1 leftmost link per table row (x around 40..90).
            row_pts = [(x, y) for x, y in pts if 190 <= y <= 490]
            self.assertEqual(len(row_pts), 8, links)
            self.assertTrue(all(x < 120 for x, _ in row_pts), row_pts)
            # Pager link preserved.
            self.assertTrue(any(550 <= y <= 580 for _, y in pts), links)

            # 2) Frameless mock screenshot must NOT trigger chrome filter (preserves y=60 policy link < 86).
            p_mock = root / "frameless.png"
            im = Image.new("RGB", (1280, 720), "#f8fafc")
            draw = ImageDraw.Draw(im)
            draw.rectangle((0, 0, 220, 720), fill="#1e293b")
            draw.text((250, 60), "Quy che duyet phieu chi (PDF)", fill="#1d4ed8")
            im.save(p_mock)
            self.assertFalse(d1_gui._has_browser_chrome(p_mock))
            _, mock_links = d1_gui._annotate_screen(
                p_mock, root / "frameless_ann.png",
                with_grid=False, with_links=True, dedupe_rows=True, max_links=50,
            )
            self.assertTrue(any(y < 86 for _, y in mock_links.values()), mock_links)

    async def test_return_to_list_recovers_from_noop_back_click_and_finishes_second_voucher(self):
        events = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", "data:image/png;base64,fake"
            code = args["code"]
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 120], "L2": [300, 200], "L3": [300, 250], "L4": [100, 140]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='list_p0_r'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": False, "same_view": True,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4441_back'" in code:
                events.append("back_noop")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d1_after.png", "annotated": "/tmp/d1_after.png", "sha256": "hd1a",
                    "viewport_changed": False, "same_view": True,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4441_back_nav'" in code:
                events.append("back_nav_ok")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0_after1.png", "annotated": "/tmp/l0_after1.png", "sha256": "hl1",
                    "viewport_changed": True, "same_view": False,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='list_p0_1'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0_after1.png", "annotated": "/tmp/l0_after1.png", "sha256": "hl1",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L3": [300, 250]}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4441_det'" in code:
                events.append("open_1")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d1.png", "annotated": "/tmp/d1.png", "sha256": "hd1",
                    "viewport_changed": True, "same_view": False,
                    "links": {"K1": [300, 400]}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4442_det'" in code:
                events.append("open_2")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d2.png", "annotated": "/tmp/d2.png", "sha256": "hd2",
                    "viewport_changed": True, "same_view": False,
                    "links": {"K1": [300, 400]}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "finalize_gui_report" in code:
                events.append("final:" + code)
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/after.png", "annotated": "/tmp/after.png", "sha256": "ha",
                "viewport_changed": True, "same_view": False,
                "links": {"L9": [50, 50]}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        active = {"code": None}
        list_calls = 0

        async def read_fn(content):
            nonlocal list_calls
            text = content[0]["text"]
            if "Đây là trang danh sách" in text:
                list_calls += 1
                if list_calls == 1:
                    return json.dumps({
                        "policy_link": "L1", "back_to_list": "L4",
                        "vouchers": [{"code": "PC-4441", "link": "L2"}, {"code": "PC-4442", "link": "L3"}],
                        "next_page": None,
                    })
                if list_calls == 2:
                    return json.dumps({"vouchers": [{"code": "PC-4442", "link": "L3"}], "next_page": None})
                return json.dumps({"vouchers": [], "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 15_000_000, "reasons": {"over_limit": "VUOT_HAN_MUC"},
                    "valid_codes": ["VUOT_HAN_MUC"],
                })
            if "Đọc chi tiết phiếu chi" in text:
                code = "PC-4441" if "PC-4441" in text else "PC-4442"
                active["code"] = code
                return json.dumps({
                    "code": code, "department": "Phòng Kinh doanh", "status": "Chờ duyệt",
                    "amount": 13_000_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                    "approve_point": "K1",
                })
            return json.dumps({
                "needs_confirm": False, "code": active["code"], "status": "Đã duyệt",
                "reason": None, "back_to_list_point": "L9",
            })

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kinh doanh** đang chờ duyệt.",
            "/tmp",
            fake_tool,
            read_fn,
        )
        self.assertTrue(ok)
        self.assertIn("back_noop", events)
        self.assertIn("back_nav_ok", events)
        self.assertIn("open_2", events)
        final_evt = next(e for e in events if e.startswith("final:"))
        self.assertIn("PC-4441", final_evt)
        self.assertIn("PC-4442", final_evt)

    async def test_clean_raw_recheck_prevents_false_retry_and_unconfirmed_write(self):
        events = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", f"data:image/png;base64,{args['path']}"
            code = args["code"]
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0_ann.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 120], "L2": [300, 200]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='PC-4526_after'" in code:
                events.append("write_once")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/after_raw.png", "annotated": "/tmp/after_ann.png", "sha256": "ha",
                    "viewport_changed": True, "same_view": False,
                    "links": {"K1": [60, 534]}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4526_retry'" in code:
                events.append("unexpected_retry")
            if "label='PC-4526_recheck_pre'" in code:
                events.append("recheck_pre")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/rec_top.png", "annotated": "/tmp/rec_top_ann.png", "sha256": "hr",
                    "viewport_changed": True, "same_view": False,
                    "links": {}, "scrolled": True, "bottom_path": "/tmp/rec_bot.png",
                    "bottom_annotated": "/tmp/rec_bot_ann.png", "bottom_links": {}, "doc_zoom": None,
                }), None
            if "finalize_gui_report" in code:
                events.append("finalized")
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/x.png", "annotated": "/tmp/x_ann.png", "sha256": "h0",
                "viewport_changed": False, "same_view": True,
                "links": {"K1": [60, 534], "K2": [59, 604], "K3": [444, 604]},
                "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        list_calls = 0

        async def read_fn(content):
            nonlocal list_calls
            text = content[0]["text"]
            img_urls = [c["image_url"]["url"] for c in content if c.get("type") == "image_url"]
            if "Đây là trang danh sách" in text:
                list_calls += 1
                vouchers = [{"code": "PC-4526", "link": "L2"}] if list_calls == 1 else []
                return json.dumps({"policy_link": "L1", "vouchers": vouchers, "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 20_000_000,
                    "reasons": {
                        "over_limit": "VUOT_HAN_MUC",
                        "missing_director": "THIEU_DUYET_GD",
                        "missing_stamp": "THIEU_DUYET_GD",
                    },
                    "valid_codes": ["VUOT_HAN_MUC", "THIEU_DUYET_GD"],
                })
            if "Đọc chi tiết phiếu chi" in text:
                return json.dumps({
                    "code": "PC-4526", "department": "Phòng Kế toán", "status": "Chờ duyệt",
                    "amount": 12_500_000, "has_head_signature": True, "has_director_signature": False,
                    "has_director_stamp": False, "ui_mode": "dropdown", "action_on_bottom": False,
                    "status_select_point": "K2", "reason_input_point": "K3", "save_point": "K1",
                })
            if "Kiểm tra màn hình sau khi bấm" in text:
                # Clean raw image must come FIRST before annotated overlay.
                self.assertEqual(img_urls, ["data:image/png;base64,/tmp/after_raw.png", "data:image/png;base64,/tmp/after_ann.png"])
                # Simulate initial read mistakenly reporting Chờ duyệt due to navbar/overlay.
                return json.dumps({"needs_confirm": False, "code": "PC-4526", "status": "Chờ duyệt", "reason": None})
            if "Kiểm tra lại trạng thái hiện tại" in text:
                # Clean raw top + bottom images must be supplied (no _ann overlay).
                self.assertEqual(img_urls, ["data:image/png;base64,/tmp/rec_top.png", "data:image/png;base64,/tmp/rec_bot.png"])
                return json.dumps({"code": "PC-4526", "status": "Từ chối", "reason": "THIEU_DUYET_GD", "form_still_editable": False})
            raise AssertionError(text[:120])

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kế toán** đang chờ duyệt.",
            "/tmp",
            fake_tool,
            read_fn,
        )
        self.assertTrue(ok)
        self.assertEqual(events, ["write_once", "recheck_pre", "finalized"])

    async def test_wrong_voucher_same_view_does_not_press_alt_left(self):
        events = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", "data:image/png;base64,fake"
            code = args["code"]
            if "label='PC-4509_skip'" in code:
                events.append("unexpected_alt_left")
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 120], "L2": [300, 200]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='PC-4509_det'" in code:
                events.append("det_same_view")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": False, "same_view": True,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "finalize_gui_report" in code:
                events.append("finalized")
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/x.png", "annotated": "/tmp/x.png", "sha256": "h0",
                "viewport_changed": False, "same_view": True,
                "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        async def read_fn(content):
            text = content[0]["text"]
            if "Đây là trang danh sách" in text:
                return json.dumps({"policy_link": "L1", "vouchers": [{"code": "PC-4509", "link": "L2"}], "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({"limit": 10_000_000, "reasons": {"over_limit": "VUOT_HAN_MUC"}, "valid_codes": ["VUOT_HAN_MUC"]})
            if "Đọc chi tiết phiếu chi" in text:
                return json.dumps({"code": "PC-OTHER", "department": "Phòng Kỹ thuật", "status": "Chờ duyệt", "amount": 1_000_000})
            raise AssertionError(text[:120])

        # A click that never entered the detail must not count as an audited empty roster.
        with self.assertRaisesRegex(RuntimeError, "unresolved=.*PC-4509"):
            await d1_gui_runner.run_vision_workflow(
                "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
                "/tmp", fake_tool, read_fn,
            )
        self.assertNotIn("unexpected_alt_left", events)
        self.assertNotIn("finalized", events)

    def test_finalization_compares_against_independent_roster(self):
        with TemporaryDirectory() as tmp:
            answer = Path(tmp) / "answer.json"
            with self.assertRaisesRegex(ValueError, "roster"):
                d1_gui.finalize_gui_report(
                    {"PC-101": {"decision": "approve", "amount": 103}},
                    expected_codes=["PC-101", "PC-102"], answer_path=answer,
                )
            self.assertFalse(answer.exists())

    async def test_return_to_list_scrolls_home_after_recheck_scroll(self):
        back_calls = []
        opened = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", f"data:image/png;base64,{args['path']}"
            code = args["code"]
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 120], "L2": [300, 200], "L3": [300, 250]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='list_p0_r'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": False, "same_view": True,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4526_det'" in code:
                opened.append("PC-4526")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d1.png", "annotated": "/tmp/d1.png", "sha256": "hd1",
                    "viewport_changed": True, "same_view": False,
                    "links": {"K1": [60, 534], "K2": [59, 604], "K3": [444, 604]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4526_after'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/a1.png", "annotated": "/tmp/a1.png", "sha256": "ha1",
                    "viewport_changed": True, "same_view": False,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4526_recheck_pre'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/r1_top.png", "annotated": "/tmp/r1_ann.png", "sha256": "hr1",
                    "viewport_changed": True, "same_view": False,
                    "links": {}, "scrolled": True, "bottom_path": "/tmp/r1_bot.png",
                    "bottom_annotated": "/tmp/r1_bot_ann.png", "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4526_back'" in code:
                back_calls.append(code)
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l1.png", "annotated": "/tmp/l1.png", "sha256": "hl1",
                    "viewport_changed": True, "same_view": False, "on_list": True,
                    "row_points": {"PC-4527": [300, 250]},
                    "links": {"L3": [300, 250]}, "scrolled": False,
                    "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4527_det'" in code:
                opened.append("PC-4527")
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d2.png", "annotated": "/tmp/d2.png", "sha256": "hd2",
                    "viewport_changed": True, "same_view": False,
                    "links": {"K1": [300, 400]}, "scrolled": False,
                    "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "finalize_gui_report" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/x.png", "annotated": "/tmp/x.png", "sha256": "hx",
                "viewport_changed": True, "same_view": False, "on_list": True,
                "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        list_calls = 0

        async def read_fn(content):
            nonlocal list_calls
            text = content[0]["text"]
            if "Đây là trang danh sách" in text:
                list_calls += 1
                if list_calls == 1:
                    return json.dumps({
                        "policy_link": "L1",
                        "vouchers": [{"code": "PC-4526", "link": "L2"}, {"code": "PC-4527", "link": "L3"}],
                        "next_page": None,
                    })
                return json.dumps({"vouchers": [], "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 20_000_000,
                    "reasons": {
                        "over_limit": "VUOT_HAN_MUC",
                        "missing_director": "THIEU_DUYET_GD",
                        "missing_stamp": "THIEU_DUYET_GD",
                    },
                    "valid_codes": ["VUOT_HAN_MUC", "THIEU_DUYET_GD"],
                })
            if "Đọc chi tiết phiếu chi PC-4526" in text:
                return json.dumps({
                    "code": "PC-4526", "department": "Phòng Kế toán", "status": "Chờ duyệt",
                    "amount": 12_500_000, "has_head_signature": True, "has_director_signature": False,
                    "has_director_stamp": False, "ui_mode": "dropdown", "action_on_bottom": False,
                    "status_select_point": "K2", "reason_input_point": "K3", "save_point": "K1",
                })
            if "Đọc chi tiết phiếu chi PC-4527" in text:
                return json.dumps({
                    "code": "PC-4527", "department": "Phòng Kế toán", "status": "Chờ duyệt",
                    "amount": 10_000_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                    "approve_point": "K1",
                })
            if "Kiểm tra màn hình sau khi bấm" in text:
                if "PC-4526" in text:
                    return json.dumps({"needs_confirm": False, "code": "PC-4526", "status": "Chờ duyệt", "reason": None})
                return json.dumps({"needs_confirm": False, "code": "PC-4527", "status": "Đã duyệt", "reason": None})
            if "Kiểm tra lại trạng thái hiện tại" in text:
                return json.dumps({
                    "code": "PC-4526", "status": "Từ chối", "reason": "THIEU_DUYET_GD",
                    "form_still_editable": False, "back_to_list_point": [52, 268],
                })
            raise AssertionError(text[:120])

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kế toán** đang chờ duyệt.",
            "/tmp", fake_tool, read_fn,
        )
        self.assertTrue(ok)
        self.assertEqual(opened, ["PC-4526", "PC-4527"])
        self.assertEqual(len(back_calls), 1)
        self.assertIn("[{'type': 'key', 'keys': ['Home']}, {'type': 'click', 'x': 52, 'y': 268}]", back_calls[0])

    async def test_policy_free_status_recheck_prevents_skipping_pending_voucher(self):
        status_checks = []
        final_calls = []
        skipped_already = []

        async def fake_tool(name, args):
            if name == "view_image":
                return "ok", f"data:image/png;base64,{args['path']}"
            code = args["code"]
            if "label='list_0'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": True, "same_view": None,
                    "links": {"L1": [300, 120], "L2": [300, 200], "L3": [300, 250]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "open_policy_pdf_pages" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "opened_visually": True, "page_paths": ["/tmp/p1.png"], "warnings": [],
                }), None
            if "label='list_p0_r'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l0.png", "annotated": "/tmp/l0.png", "sha256": "h0",
                    "viewport_changed": False, "same_view": True,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4441_det'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d4441.png", "annotated": "/tmp/d4441_ann.png", "sha256": "hd1",
                    "viewport_changed": True, "same_view": False,
                    "links": {"K3": [624, 266], "K4": [295, 304]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='list_p0_1'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/l1.png", "annotated": "/tmp/l1.png", "sha256": "hl1",
                    "viewport_changed": True, "same_view": False,
                    "links": {"L3": [300, 250]},
                    "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "label='PC-4449_det'" in code:
                return "exit_code: 0\nstdout:\n" + json.dumps({
                    "path": "/tmp/d4449.png", "annotated": "/tmp/d4449_ann.png", "sha256": "hd2",
                    "viewport_changed": True, "same_view": False,
                    "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
                }), None
            if "_already'" in code:
                skipped_already.append(code)
            if "finalize_gui_report" in code:
                final_calls.append(code)
                return "exit_code: 0\nstdout:\n" + json.dumps({"ok": True, "report": {}}), None
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/x.png", "annotated": "/tmp/x.png", "sha256": "hx",
                "viewport_changed": True, "same_view": False, "on_list": True,
                "links": {}, "scrolled": False, "bottom_path": None, "bottom_annotated": None, "bottom_links": {}, "doc_zoom": None,
            }), None

        list_calls = 0

        async def read_fn(content):
            nonlocal list_calls
            text = content[0]["text"]
            img_urls = [c["image_url"]["url"] for c in content if c.get("type") == "image_url"]
            if "Đây là trang danh sách" in text:
                list_calls += 1
                if list_calls == 1:
                    return json.dumps({
                        "policy_link": "L1",
                        "vouchers": [{"code": "PC-4441", "link": "L2"}, {"code": "PC-4449", "link": "L3"}],
                        "next_page": None,
                    })
                if list_calls == 2:
                    return json.dumps({
                        "vouchers": [{"code": "PC-4449", "link": "L3"}],
                        "next_page": None,
                    })
                return json.dumps({"vouchers": [], "next_page": None})
            if "Đọc KỸ toàn bộ" in text:
                return json.dumps({
                    "limit": 15_000_000,
                    "reasons": {"over_limit": "VUOT_HAN_MUC"},
                    "valid_codes": ["VUOT_HAN_MUC"],
                })
            if "Chỉ đọc nguyên văn TRẠNG THÁI HIỆN TẠI" in text:
                status_checks.append((text, img_urls))
                self.assertNotIn("VUOT_HAN_MUC", text)
                if "PC-4441" in text:
                    self.assertEqual(img_urls, ["data:image/png;base64,/tmp/d4441.png"])
                    return json.dumps({"status": "Chờ duyệt"})
                self.assertEqual(img_urls, ["data:image/png;base64,/tmp/d4449.png"])
                return json.dumps({"status": "Đã duyệt"})
            if "Đọc chi tiết phiếu chi PC-4441" in text:
                return json.dumps({
                    "code": "PC-4441", "department": "Phòng Kinh doanh", "status": "Từ chối",
                    "amount": 16_500_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                    "reason_input_point": "K3", "reject_point": "K4",
                })
            if "Đọc chi tiết phiếu chi PC-4449" in text:
                return json.dumps({
                    "code": "PC-4449", "department": "Phòng Kinh doanh", "status": "Đã duyệt",
                    "amount": 5_000_000, "has_head_signature": True, "has_director_signature": True,
                    "has_director_stamp": True, "ui_mode": "buttons", "action_on_bottom": False,
                })
            if "Kiểm tra màn hình sau khi bấm" in text:
                return json.dumps({"needs_confirm": False, "code": "PC-4441", "status": "Từ chối", "reason": "VUOT_HAN_MUC"})
            raise AssertionError(text[:120])

        ok = await d1_gui_runner.run_vision_workflow(
            "Hãy xử lý **tất cả phiếu chi của Phòng Kinh doanh** đang chờ duyệt.",
            "/tmp", fake_tool, read_fn,
        )
        self.assertTrue(ok)
        self.assertEqual(len(status_checks), 2)
        self.assertEqual(len(skipped_already), 1)
        self.assertIn("PC-4449_already", skipped_already[0])
        self.assertEqual(len(final_calls), 1)
        self.assertIn("'PC-4441': {'decision': 'reject', 'amount': 16500000, 'reason': 'VUOT_HAN_MUC'}", final_calls[0])
        self.assertNotIn("PC-4449", final_calls[0])


if __name__ == "__main__":
    unittest.main()
