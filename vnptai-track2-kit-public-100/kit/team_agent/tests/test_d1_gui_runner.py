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
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            token = root / ".gui_token"
            token.write_text("test-token")
            work = root / "gui_work"
            answer_path = root / "answer.json"
            desk = MockMultiPageDesktop(root)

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
                if "Đọc toàn bộ quy chế" in prompt:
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
            if "PC-1_after" in code:
                writes.append("PC-1")
            return "exit_code: 0\nstdout:\n" + json.dumps({
                "path": "/tmp/b.png", "annotated": "/tmp/b.png", "sha256": "h1",
                "viewport_changed": True, "links": {}, "scrolled": False,
                "bottom_annotated": None, "doc_zoom": None,
            }), None

        async def read_pending(content):
            text = content[0]["text"]
            if "Đọc toàn bộ quy chế" in text:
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
            return json.dumps({"needs_confirm": False, "code": "PC-1", "status": "Chờ duyệt", "reason": None})

        with self.assertRaisesRegex(RuntimeError, "Unconfirmed write for PC-1"):
            await d1_gui_runner.run_vision_workflow(
                "Hãy xử lý **tất cả phiếu chi của Phòng Kỹ thuật** đang chờ duyệt.",
                "/tmp",
                fake_tool,
                read_pending,
            )
        self.assertEqual(writes, ["PC-1"])


if __name__ == "__main__":
    unittest.main()
