"""Offline screenshot-based voucher resolver regressions."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from team_agent import d1_gui as gui, d1_tools as tools


class ScreenshotDesktop:
    codes = ["PC-101", "PC-202", "PC-303"]
    dept = ["Funding", "Funding", "Operations"]
    amounts = [1200, 2800, 3400]

    def __init__(self, root):
        self.root = root
        self.view = "list"
        self.order = [0, 1, 2]
        self.status = ["Pending", "Pending", "Pending"]
        self.reason = ["", "", ""]
        self.detail = None
        self.writes = []
        self.pdf_read = False
        self.interrupt = False
        self.confirmation = False

    def screenshot(self, path, *, with_grid):
        screen = Image.new("RGB", (820, 640), "white")
        draw = ImageDraw.Draw(screen)
        if self.view == "list":
            for k, index in enumerate(self.order):
                y = 135 + k * 65
                draw.text((30, y), self.codes[index], fill="black")
                draw.text((140, y), self.dept[index], fill="black")
                draw.text((260, y), self.status[index], fill="black")
        elif self.view == "policy":
            draw.text((40, 100), "Policy: MISSING_STAMP", fill="black")
        else:
            index = self.detail
            for y, label in ((100, self.codes[index]), (140, self.dept[index]),
                             (180, str(self.amounts[index])), (220, self.status[index])):
                draw.text((90, y), label, fill="black")
            if self.view == "confirm":
                draw.text((430, 260), "Confirm change", fill="black")
            elif self.status[index] == "Pending":
                draw.text((430, 300), "Approve now", fill="black")
                draw.text((430, 340), "Reject now", fill="black")
                draw.text((430, 380), "Type reason", fill="black")
            elif self.reason[index]:
                draw.text((90, 260), self.reason[index], fill="black")
        screen.save(path)
        return {"path": str(path), "grid_path": str(path)}

    def open_pdf(self, *point, scroll_pages):
        self.view = "policy"
        path = self.root / "policy.png"
        self.screenshot(path, with_grid=True)
        return {"opened_visually": True, "page_paths": [str(path)]}

    def mark_pdf_opened(self, evidence, pages_read):
        self.pdf_read = bool(evidence and pages_read == 1)

    def require_pdf_opened(self):
        if not self.pdf_read:
            raise RuntimeError("Read PDF first")

    def close_pdf_tab(self):
        self.view = "list"
        return {"viewport_changed": True}

    def crop_voucher_regions(self, path, *, regions, prefix, scale):
        return tools.crop_image_regions(path, regions, self.root, prefix=prefix, scale=scale)

    def _save_result(self, action):
        self.writes.append(self.codes[self.detail])
        self.reason[self.detail] = action[-2]["text"] if len(action) > 1 else ""
        self.status[self.detail] = "Rejected" if self.reason[self.detail] else "Approved"
        self.order = [self.order[1], self.order[2], self.order[0]]
        if self.interrupt:
            self.interrupt = False
            raise RuntimeError("transport interrupted after save")

    def act(self, actions, *, wait_after, with_grid, save_path=None):
        batch = actions if isinstance(actions, list) else [actions]
        last = batch[-1]
        if last["type"] == "key":
            self.view = "list"
        elif self.view == "list":
            self.detail = self.order[(last["y"] - 135) // 65]
            self.view = "detail"
        elif self.view == "confirm":
            self.view = "detail"
            self._save_result(self.confirm_batch)
        elif self.confirmation:
            self.confirmation = False
            self.view = "confirm"
            self.confirm_batch = batch
        else:
            self._save_result(batch)
        path = save_path or self.root / "live.png"
        result = self.screenshot(path, with_grid=True)
        return {**result, "screenshot_path": str(path), "viewport_changed": True}


def box(x, y, text):
    # Match full glyphs including a one-pixel margin.
    bounds = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((x, y), text)
    return [bounds[0] - 1, bounds[1] - 1, bounds[2] + 1, bounds[3] + 1]


class VoucherWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.desktop = ScreenshotDesktop(self.root)
        self.addCleanup(patch.stopall)
        patch.object(tools, "gui_client", return_value=self.desktop).start()
        self.opts = {"work_dir": self.root}
        self.answer = self.root / "answer.json"

    def discover_and_roster(self):
        first = gui.discover_gui_task(instruction="Hãy xử lý **tất cả phiếu chi của Funding** đang chờ duyệt.",
                                      **self.opts)
        self.assertEqual(first["department"], "Funding")
        saved = gui.discover_gui_task(policy_link=[100, 100], **self.opts)
        self.assertEqual(gui.discover_gui_task(**self.opts), saved)
        with self.assertRaisesRegex(ValueError, "every saved policy"):
            gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=2, **self.opts)
        listing = gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=1, **self.opts)
        rows = []
        for i, code in enumerate(self.desktop.codes[:2]):
            y = 135 + i * 65
            rows.append(dict(code=code, department="Funding", status="pending", list_index=listing["list_index"],
                             code_box=box(30, y, code), department_box=box(140, y, "Funding"),
                             pending_box=box(260, y, "Pending"), click=[55, y + 4]))
        return dict(department="Funding", complete=True, page_counts=[2], rows=rows)

    def decisions(self):
        out = []
        for i, code in enumerate(self.desktop.codes[:2]):
            out.append(dict(code=code, department="Funding", status="pending", amount=self.desktop.amounts[i],
                            decision="approve" if i == 0 else "reject", identity_box=box(90, 100, code),
                            department_box=box(90, 140, "Funding"), pending_box=box(90, 220, "Pending"),
                            amount_box=box(90, 180, str(self.desktop.amounts[i])),
                            submit_box=box(430, 300, "Approve now") if i == 0 else box(430, 340, "Reject now")))
        out[1].update(reason="MISSING_STAMP", reason_box=box(430, 380, "Type reason"))
        return out

    def readback(self):
        approved = dict(code="PC-101", department="Funding", status="approved", amount=1200,
                        identity_box=box(90, 100, "PC-101"), status_box=box(90, 220, "Approved"),
                        department_box=box(90, 140, "Funding"), amount_box=box(90, 180, "1200"))
        rejected = dict(code="PC-202", department="Funding", status="rejected", reason="MISSING_STAMP",
                        identity_box=box(90, 100, "PC-202"), status_box=box(90, 220, "Rejected"),
                        department_box=box(90, 140, "Funding"), reason_box=box(90, 260, "MISSING_STAMP"))
        return approved, rejected

    def prepare(self):
        roster = self.discover_and_roster()
        result = gui.collect_voucher_evidence(roster, **self.opts)
        self.assertTrue(result["contact_sheets"], result)
        decisions = self.decisions()
        gui.resolve_vouchers(decisions, reason_codes=["MISSING_STAMP"], **self.opts)

    def test_reordered_list_batch_and_complete_report(self):
        self.prepare()
        self.desktop.order = [2, 1, 0]
        result = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        self.assertEqual(result["pending_verification"], ["PC-101", "PC-202"])
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])
        approved, rejected = self.readback()
        with self.assertRaisesRegex(ValueError, "amount disagrees"):
            gui.commit_and_verify_vouchers(readback=[dict(approved, amount=999)], **self.opts)
        result = gui.commit_and_verify_vouchers(readback=[approved], answer_path=self.answer, **self.opts)
        self.assertEqual(result["pending_verification"], ["PC-202"])
        self.assertFalse(self.answer.exists())
        result = gui.commit_and_verify_vouchers(readback=[rejected], verify_only=True,
                                                answer_path=self.answer, **self.opts)
        self.assertEqual(result, {"ok": True, "verified": 2, "total": 1200})
        self.assertEqual(gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts), result)
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])

    def test_missing_or_wrong_department_is_rejected_before_actions(self):
        roster = self.discover_and_roster()
        with self.assertRaisesRegex(ValueError, "counts"):
            gui.collect_voucher_evidence(dict(roster, rows=roster["rows"][:1]), **self.opts)
        roster["rows"][1]["department"] = "Operations"
        with self.assertRaisesRegex(ValueError, "outside"):
            gui.collect_voucher_evidence(roster, **self.opts)
        self.assertEqual(self.desktop.writes, [])
        with self.assertRaises(ValueError):
            tools.voucher_report({}, {})

    def test_recover_after_transport_error_without_duplicate_click(self):
        self.prepare()
        self.desktop.interrupt = True
        result = gui.commit_and_verify_vouchers(**self.opts)
        self.assertIn("transport interrupted", result["check"])
        self.assertEqual(gui.commit_and_verify_vouchers(**self.opts)["recovery_code"], "PC-101")
        self.assertEqual(self.desktop.writes, ["PC-101"])
        recovery = dict(code="PC-101", department="Funding", status="approved")
        result = gui.commit_and_verify_vouchers(recovery=recovery, **self.opts)
        self.assertEqual(result["pending_verification"], ["PC-101", "PC-202"])
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])

    def test_confirmation_gate(self):
        self.prepare()
        self.desktop.confirmation = True
        result = gui.commit_and_verify_vouchers(**self.opts)
        self.assertEqual(result["recovery_code"], "PC-101")
        self.assertEqual(self.desktop.writes, [])
        result = gui.commit_and_verify_vouchers(recovery={
            "code": "PC-101", "department": "Funding", "status": "confirmation",
            "identity_box": box(90, 100, "PC-101"), "confirm_box": box(430, 260, "Confirm change"),
        }, **self.opts)
        self.assertEqual(result["recovered"], "PC-101")
        self.assertEqual(self.desktop.writes, ["PC-101"])
