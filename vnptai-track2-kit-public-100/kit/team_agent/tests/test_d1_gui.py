"""Offline screenshot-based voucher resolver regressions."""
import json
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
        self.actions = []
        self.x_shift = 0
        self.highlight = False
        self.page_size = 10
        self.page = 0
        self.input_selected = False
        self.typed_reason = ""

    def screenshot(self, path, *, with_grid):
        screen = Image.new("RGB", (820, 640), "white")
        draw = ImageDraw.Draw(screen)
        if self.view == "list":
            draw.text((95, 95), "Voucher approval policy", fill="#1945a7")
            visible = self.order[self.page * self.page_size:(self.page + 1) * self.page_size]
            for k, index in enumerate(visible):
                y = 135 + k * 65
                dx = self.x_shift
                if self.highlight and index == 0:
                    draw.rectangle((8, y - 1, 420, y + 16), fill="#e7edff")
                    draw.polygon([(390, y), (395, y + 2), (393, y + 8)], fill="#253457")
                draw.text((30 + dx, y), self.codes[index], fill="black")
                draw.text((140 + dx, y), self.dept[index], fill="black")
                draw.text((260 + dx, y), self.status[index], fill="black")
        elif self.view == "policy":
            draw.rectangle((0, 50, 820, 580), fill="#dfdfdf")
            draw.text((40, 100), "Policy: reject missing stamp (MISSING_STAMP)", fill="black")
        else:
            index = self.detail
            draw.rectangle((0, 52, 820, 80), fill="#dce4ff" if self.status[index] == "Pending" else "#bcdfba")
            draw.text((90, 470), "Voucher document", fill="black")
            draw.text((90, 500), "Stamp: present" if index != 1 else "Stamp: missing", fill="black")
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

    def _save_result(self, reason):
        self.writes.append(self.codes[self.detail])
        self.reason[self.detail] = reason
        self.status[self.detail] = "Rejected" if reason else "Approved"
        self.order = [*self.order[1:], self.order[0]]
        self.typed_reason = ""
        self.input_selected = False
        if self.interrupt:
            self.interrupt = False
            raise RuntimeError("transport interrupted after save")

    def dispatch(self, action):
        self.actions.append(action)
        if action["type"] == "key":
            key = action["keys"]
            if self.view == "list" and key == ["Page_Down"]:
                self.page = min(self.page + 1, (len(self.order) - 1) // self.page_size)
            elif self.view == "list" and key == ["Home"]:
                self.page = 0
            else:
                self.view = "list"
        elif action["type"] == "scroll":
            return
        elif action["type"] == "type":
            if not self.input_selected:
                raise ValueError("Typed outside the visible reason input")
            self.typed_reason = action["text"]
        elif self.view == "list":
            x, y = action["x"], action["y"]
            if 90 <= x <= 250 and 92 <= y <= 113:
                self.view = "policy"
            else:
                if not 28 + self.x_shift <= x <= 68 + self.x_shift:
                    raise ValueError("Click must be in the visible voucher link")
                self.detail = self.order[self.page * self.page_size + (y - 135) // 65]
                self.view = "detail"
        elif self.view == "confirm":
            if not 425 <= action["x"] <= 520 or not 255 <= action["y"] <= 280:
                raise ValueError("Click must be in the visible confirmation control")
            self.view = "detail"
            self._save_result(self.confirm_reason)
        else:
            y = action["y"]
            if not 425 <= action["x"] <= 505:
                raise ValueError("Click must be on a voucher control")
            if 380 <= y <= 396:
                self.input_selected = True
                return
            if 299 <= y <= 317:
                reason = ""
            elif 339 <= y <= 357 and self.typed_reason:
                reason = self.typed_reason
            else:
                raise ValueError("Click must be on the visible approve/reject control")
            if self.confirmation:
                self.confirmation = False
                self.view = "confirm"
                self.confirm_reason = reason
            else:
                self._save_result(reason)

    def act(self, actions, *, wait_after, with_grid=False, save_path=None):
        batch = actions if isinstance(actions, list) else [actions]
        for action in batch:
            self.dispatch(action)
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
        wrong = dict(roster["rows"][1], department="Funding", code="PC-303",
                     code_box=box(30, 265, "PC-303"), department_box=box(140, 265, "Operations"),
                     pending_box=box(260, 265, "Pending"), click=[55, 269])
        with self.assertRaisesRegex(ValueError, "learned pending target row"):
            gui.collect_voucher_evidence(dict(roster, rows=[roster["rows"][0], wrong]), **self.opts)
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


    def test_audit_finds_wrong_page_count_and_recovers_omitted_voucher(self):
        roster = self.discover_and_roster()
        first, second = self.decisions()
        gui.collect_voucher_evidence(dict(roster, rows=roster["rows"][:1], page_counts=[1]), **self.opts)
        gui.resolve_vouchers([first], reason_codes=["MISSING_STAMP"], **self.opts)
        result = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        self.assertTrue(result["pending_detected"], result)
        audit = gui._load(self.root)["audit"]
        approved, rejected = self.readback()
        false_clear = dict(audit_id=audit["id"], complete=True,
                           pages=[dict(page=i, pending=[]) for i in range(len(audit["pages"]))])
        result = gui.commit_and_verify_vouchers(readback=[approved], audit_readback=false_clear,
                                                answer_path=self.answer, **self.opts)
        self.assertTrue(result["pending_detected"])
        self.assertFalse(self.answer.exists())
        page = audit["pages"][0]
        current_index = self.desktop.order.index(1)
        row_id = f"R{current_index + 1}"
        self.assertIn(row_id, page["candidates"])
        gui.collect_voucher_evidence(dict(department="Funding", complete=True, audit_id=audit["id"],
                                         columns=dict(code_box="C1", department_box="C2", pending_box="C3"),
                                         rows=[dict(list_index=0, row_id=row_id, code="PC-202")]), **self.opts)
        gui.resolve_vouchers([second], reason_codes=["MISSING_STAMP"], **self.opts)
        gui.commit_and_verify_vouchers(**self.opts)
        result = gui.commit_and_verify_vouchers(readback=[rejected], answer_path=self.answer, **self.opts)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])
        self.assertEqual(json.loads(self.answer.read_text()), {
            "da_duyet": ["PC-101"], "tu_choi": {"PC-202": "MISSING_STAMP"}, "tong_tien_duyet": 1200,
        })
        self.assertEqual(set(gui._load(self.root)["verified"]), {"PC-101", "PC-202"})

    def test_amount_decision_and_readback_cannot_repeat_wrong_number(self):
        roster = self.discover_and_roster()
        gui.collect_voucher_evidence(roster, **self.opts)
        first, second = self.decisions()
        first["amount"] = 98765
        approved, _ = self.readback()
        approved["amount"] = 98765
        with self.assertRaisesRegex(ValueError, "independent screenshot"):
            gui.resolve_vouchers([first, second], reason_codes=["MISSING_STAMP"], **self.opts)
        self.assertFalse(self.desktop.writes)
        self.assertFalse(self.answer.exists())
        first["amount"] = 1200
        gui.resolve_vouchers([first, second], reason_codes=["MISSING_STAMP"], **self.opts)
        self.desktop.amounts = [98765, 2800, 3400]
        result = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        self.assertIn("amount", result["check"])
        self.assertFalse(self.desktop.writes)

    def test_shift_hover_and_close_codes_with_equal_amounts(self):
        self.desktop.codes = ["PC-101", "PC-102", "PC-303"]
        self.desktop.amounts = [1200, 1200, 3400]
        self.prepare()
        self.desktop.order = [1, 2, 0]
        self.desktop.x_shift = 47
        self.desktop.highlight = True
        result = gui.commit_and_verify_vouchers(**self.opts)
        self.assertEqual(result["pending_verification"], ["PC-101", "PC-102"], result)
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-102"])
        self.assertEqual(self.desktop.status, ["Approved", "Rejected", "Pending"])

    def test_missing_or_ambiguous_anchor_cannot_mutate(self):
        self.prepare()
        self.desktop.codes = ["PC-109", "PC-202", "PC-303"]
        self.assertEqual(gui.commit_and_verify_vouchers(**self.opts)["missing_pending_row"], "PC-101")
        self.desktop.codes = ["PC-101", "PC-101", "PC-303"]
        self.assertEqual(gui.commit_and_verify_vouchers(**self.opts)["missing_pending_row"], "PC-101")
        self.assertFalse(self.desktop.writes)

    def test_audit_checks_second_view_even_when_roster_has_one_entry(self):
        roster = self.discover_and_roster()
        gui.collect_voucher_evidence(dict(roster, rows=roster["rows"][:1], page_counts=[1]), **self.opts)
        gui.resolve_vouchers(self.decisions()[:1], reason_codes=["MISSING_STAMP"], **self.opts)
        self.desktop.page_size = 1
        result = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        self.assertTrue(result["pending_detected"], result)
        self.assertEqual(len(result["audit_screens"]), 3)
        self.assertFalse(self.answer.exists())

    def test_genuinely_empty_requires_fresh_independent_audit(self):
        self.desktop.dept = ["Other", "Other", "Operations"]
        roster = self.discover_and_roster()
        gui.collect_voucher_evidence(dict(roster, rows=[], page_counts=[0]), **self.opts)
        first = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        self.assertFalse(self.answer.exists())
        audit = dict(audit_id=first["audit_id"], complete=True, pages=[dict(page=0, pending=[])])
        done = gui.commit_and_verify_vouchers(audit_readback=audit, answer_path=self.answer, **self.opts)
        self.assertEqual(done, {"ok": True, "verified": 0, "total": 0})
        self.assertEqual(json.loads(self.answer.read_text()), {"da_duyet": [], "tu_choi": {}, "tong_tien_duyet": 0})

    def test_uncertain_amount_uses_separate_unlabelled_crops_before_and_after(self):
        roster = self.discover_and_roster()
        gui.collect_voucher_evidence(roster, **self.opts)
        decisions = self.decisions()
        approved, rejected = self.readback()
        with patch.object(gui, "verify_voucher_amount", return_value=None):
            result = gui.resolve_vouchers(decisions, reason_codes=["MISSING_STAMP"], **self.opts)
            self.assertEqual(len(result["amount_ids"]), 2)
            self.assertNotIn("1200", json.dumps(result))
            self.assertNotIn("2800", json.dumps(result))
            self.assertFalse(self.desktop.writes)
            before = dict(zip(result["amount_ids"], (1200, 2800)))
            gui.resolve_vouchers(decisions, reason_codes=["MISSING_STAMP"], amount_readings=before, **self.opts)
            gui.commit_and_verify_vouchers(**self.opts)
            result = gui.commit_and_verify_vouchers(readback=[approved, rejected], answer_path=self.answer, **self.opts)
            self.assertEqual(len(result["amount_ids"]), 2)
            self.assertFalse(self.answer.exists())
            self.assertTrue(set(before).isdisjoint(result["amount_ids"]))
            after = dict(zip(result["amount_ids"], (1200, 2800)))
            self.assertTrue(gui.commit_and_verify_vouchers(amount_readings=after, answer_path=self.answer,
                                                           **self.opts)["ok"])
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])

    def test_visual_amount_normalizes_vietnamese_format_in_both_themes(self):
        from PIL import ImageFont

        path = self.root / "amount.png"
        try:
            font = ImageFont.truetype("LiberationSans-Regular.ttf", 18)
        except OSError:
            self.skipTest("Liberation Sans is unavailable in this test environment")
        for bg, fg in (("white", "black"), ("#252730", "#e8e8e8")):
            for text in ("1.234.567 ₫", "1,234,567 VND", "1 234 567"):
                screen = Image.new("RGB", (350, 75), bg)
                draw = ImageDraw.Draw(screen)
                draw.text((20, 20), text, fg, font=font)
                left, top, right, bottom = draw.textbbox((20, 20), text, font=font)
                screen.save(path)
                self.assertEqual(gui.verify_voucher_amount(path, [left - 4, top - 4, right + 4, bottom + 4]),
                                 1234567, text)


    def test_shared_field_cache_rejects_moved_detail_control(self):
        reference = {}
        selected = dict(code="PC-101", identity_box=[20, 10, 43, 22],
                        submit_box=[30, 100, 64, 121], fields={})
        gui._confirm_shared_layout(selected, {"submit_box": "B1"}, reference, "approve")
        moved = dict(selected, code="PC-102", submit_box=[30, 150, 65, 171])
        with self.assertRaisesRegex(ValueError, "layout moved"):
            gui._confirm_shared_layout(moved, {"submit_box": "B1"}, reference, "approve")
        gui._confirm_shared_layout(dict(moved, fields={"submit_box": "B3"}),
                                   {"submit_box": "B1"}, reference, "approve")
