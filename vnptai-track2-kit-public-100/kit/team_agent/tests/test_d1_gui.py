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

    def __init__(self, root, *, codes=None, dept=None, amounts=None, page_size=10, show_pager=False):
        self.root = root
        self.view = "list"
        self.codes = list(codes) if codes is not None else list(type(self).codes)
        self.dept = list(dept) if dept is not None else list(type(self).dept)
        self.amounts = list(amounts) if amounts is not None else list(type(self).amounts)
        self.order = list(range(len(self.codes)))
        self.status = ["Pending"] * len(self.codes)
        self.reason = [""] * len(self.codes)
        self.detail = None
        self.writes = []
        self.pdf_read = False
        self.interrupt = False
        self.confirmation = False
        self.actions = []
        self.x_shift = 0
        self.highlight = False
        self.page_size = page_size
        self.show_pager = show_pager
        self.page = 0
        self.input_selected = False
        self.typed_reason = ""
        self.missing_stamp_indices = {1}

    def row_pitch(self):
        return 65 if len(self.codes) <= 6 else 44

    def has_next_page(self):
        return (self.page + 1) * self.page_size < len(self.order)

    def pager_box(self):
        return box(340, 595, "Next page")

    def screenshot(self, path, *, with_grid):
        screen = Image.new("RGB", (820, 640), "white")
        draw = ImageDraw.Draw(screen)
        if self.view == "list":
            draw.text((95, 95), "Voucher approval policy", fill="#1945a7")
            visible = self.order[self.page * self.page_size:(self.page + 1) * self.page_size]
            pitch = self.row_pitch()
            for k, index in enumerate(visible):
                y = 135 + k * pitch
                dx = self.x_shift
                if self.highlight and index == 0:
                    draw.rectangle((8, y - 1, 420, y + 16), fill="#e7edff")
                    draw.polygon([(390, y), (395, y + 2), (393, y + 8)], fill="#253457")
                draw.text((30 + dx, y), self.codes[index], fill="black")
                draw.text((140 + dx, y), self.dept[index], fill="black")
                draw.text((260 + dx, y), self.status[index], fill="black")
            if self.show_pager and self.has_next_page():
                draw.text((340, 595), "Next page", fill="#1945a7")
        elif self.view == "policy":
            draw.rectangle((0, 50, 820, 580), fill="#dfdfdf")
            draw.text((40, 100), "Policy: reject missing stamp (MISSING_STAMP)", fill="black")
        else:
            index = self.detail
            draw.rectangle((0, 52, 820, 80), fill="#dce4ff" if self.status[index] == "Pending" else "#bcdfba")
            draw.text((90, 470), "Voucher document", fill="black")
            draw.text((90, 500), "Stamp: missing" if index in self.missing_stamp_indices else "Stamp: present", fill="black")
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
                if not self.show_pager:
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
            elif self.show_pager and self.has_next_page() and 335 <= x <= 425 and 590 <= y <= 615:
                self.page += 1
            else:
                if not 28 + self.x_shift <= x <= 78 + self.x_shift:
                    raise ValueError("Click must be in the visible voucher link")
                pos = self.page * self.page_size + (y - 135) // self.row_pitch()
                self.detail = self.order[pos]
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

    # ------------------------------------------------------------------
    # P0: Independent status & rejection reason verification regressions
    # ------------------------------------------------------------------

    def test_p0_wrong_reason_mismatch_blocked(self):
        """Reproduces GPT finding: actual WRONG_REASON while readback claims MISSING_STAMP."""
        self.prepare()
        save = self.desktop._save_result
        self.desktop._save_result = lambda reason: save("WRONG_REASON" if reason else reason)
        result = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        self.assertEqual(result["pending_verification"], ["PC-101", "PC-202"])
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])
        approved, rejected = self.readback()
        rejected["reason_box"] = box(90, 260, "WRONG_REASON")
        out = gui.commit_and_verify_vouchers(
            readback=[approved, rejected], verify_only=True, answer_path=self.answer, **self.opts
        )
        self.assertFalse(out.get("ok", True), out)
        self.assertEqual(out["error"], "readback_mismatch")
        self.assertEqual(out["mismatch"]["code"], "PC-202")
        self.assertEqual(out["mismatch"]["field"], "reason")
        self.assertEqual(out["mismatch"]["observed"], "UNKNOWN")
        self.assertFalse(self.answer.exists())
        # Must NOT retry mutation or allow repeating the false readback to pass.
        out2 = gui.commit_and_verify_vouchers(
            readback=[rejected], verify_only=True, answer_path=self.answer, **self.opts
        )
        self.assertFalse(out2.get("ok", True), out2)
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])
        self.assertFalse(self.answer.exists())
        saved_state = gui._load(self.root)
        self.assertIn("PC-202", saved_state["mismatches"])

    def test_p0_wrong_status_rejected_vs_approved_blocked(self):
        self.prepare()
        save = self.desktop._save_result
        self.desktop._save_result = lambda reason: save("MISSING_STAMP")
        gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        approved, _ = self.readback()
        approved["status_box"] = box(90, 220, "Rejected")
        out = gui.commit_and_verify_vouchers(
            readback=[approved], verify_only=True, answer_path=self.answer, **self.opts
        )
        self.assertEqual(out["error"], "readback_mismatch")
        self.assertEqual(out["mismatch"]["code"], "PC-101")
        self.assertEqual(out["mismatch"]["field"], "status")
        self.assertEqual(out["mismatch"]["observed"], "rejected")
        self.assertFalse(self.answer.exists())
        self.assertEqual(self.desktop.writes, ["PC-101", "PC-202"])

    def test_p0_still_pending_status_blocked(self):
        self.prepare()
        gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        # Simulate screenshot still showing Pending inside status_box even though commit finished.
        self.desktop.status[0] = "Pending"
        pending_shot = self.root / "PC-101_result.png"
        self.desktop.detail = 0
        self.desktop.view = "detail"
        self.desktop.screenshot(pending_shot, with_grid=False)
        approved, _ = self.readback()
        approved["status_box"] = box(90, 220, "Pending")
        out = gui.commit_and_verify_vouchers(
            readback=[approved], verify_only=True, answer_path=self.answer, **self.opts
        )
        self.assertEqual(out["error"], "readback_mismatch")
        self.assertEqual(out["mismatch"]["field"], "status")
        self.assertEqual(out["mismatch"]["observed"], "pending")
        self.assertEqual(out["mismatch"]["source"], "live_anchor")
        self.assertFalse(self.answer.exists())

    def test_p0_reason_outside_policy_codes_not_force_matched(self):
        path = self.root / "reason_check.png"
        im = Image.new("RGB", (360, 60), "white")
        draw = ImageDraw.Draw(im)
        draw.text((20, 15), "OUTSIDE_CODE", fill="black")
        bb = draw.textbbox((20, 15), "OUTSIDE_CODE")
        im.save(path)
        res = gui.verify_voucher_reason(path, [bb[0] - 1, bb[1] - 1, bb[2] + 1, bb[3] + 1],
                                        ["THIEU_CHU_KY", "QUA_HAN_MUC"])
        self.assertEqual(res["status"], "unknown")
        self.assertIsNone(res["value"])

    def test_p0_close_reason_codes_and_blind_fallback_challenge(self):
        path = self.root / "close_reason.png"
        im = Image.new("RGB", (360, 60), "white")
        draw = ImageDraw.Draw(im)
        draw.text((20, 15), "THIEU_CHU_KY_B", fill="black")
        bb = draw.textbbox((20, 15), "THIEU_CHU_KY_B")
        im.save(path)
        rbox = [bb[0] - 1, bb[1] - 1, bb[2] + 1, bb[3] + 1]
        res = gui.verify_voucher_reason(path, rbox, ["THIEU_CHU_KY_A", "THIEU_CHU_KY_B"])
        self.assertEqual(res["status"], "uncertain")
        self.assertIsNone(res["value"])

        # End-to-end blind fallback challenge: no expected value leaked, repeating wrong value fails.
        self.prepare()
        gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        approved, rejected = self.readback()
        with patch.object(
            gui, "verify_voucher_reason",
            return_value={"status": "uncertain", "value": None, "source": "uncertain"},
        ):
            out = gui.commit_and_verify_vouchers(
                readback=[approved, rejected], verify_only=True, answer_path=self.answer, **self.opts
            )
            self.assertEqual(len(out["field_ids"]), 1)
            self.assertEqual(out["field_kinds"][out["field_ids"][0]], "reason")
            self.assertNotIn("MISSING_STAMP", json.dumps(out))
            self.assertFalse(self.answer.exists())
            # Matching blind reading succeeds.
            done = gui.commit_and_verify_vouchers(
                field_readings={out["field_ids"][0]: "MISSING_STAMP"},
                verify_only=True, answer_path=self.answer, **self.opts,
            )
            self.assertTrue(done["ok"], done)

        # Even if blind reading repeats expected value, strong visual contradiction blocks finalization.
        with TemporaryDirectory() as tmp2:
            root2 = Path(tmp2)
            desk2 = ScreenshotDesktop(root2)
            save2 = desk2._save_result
            desk2._save_result = lambda reason: save2("WRONG_REASON" if reason else reason)
            with patch.object(tools, "gui_client", return_value=desk2):
                opts2 = {"work_dir": root2}
                ans2 = root2 / "answer.json"
                first = gui.discover_gui_task(
                    instruction="Hãy xử lý **tất cả phiếu chi của Funding** đang chờ duyệt.", **opts2
                )
                gui.discover_gui_task(policy_link=[100, 100], **opts2)
                listing = gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=1, **opts2)
                rows = [
                    dict(code=c, department="Funding", status="pending", list_index=listing["list_index"],
                         code_box=box(30, 135 + i * 65, c), department_box=box(140, 135 + i * 65, "Funding"),
                         pending_box=box(260, 135 + i * 65, "Pending"), click=[55, 139 + i * 65])
                    for i, c in enumerate(desk2.codes[:2])
                ]
                gui.collect_voucher_evidence(dict(department="Funding", complete=True, page_counts=[1] if False else [2], rows=rows), **opts2)
                gui.resolve_vouchers(self.decisions(), reason_codes=["MISSING_STAMP"], **opts2)
                gui.commit_and_verify_vouchers(answer_path=ans2, **opts2)
                app2, rej2 = self.readback()
                rej2["reason_box"] = box(90, 260, "WRONG_REASON")
                with patch.object(
                    gui, "verify_voucher_reason",
                    return_value={"status": "uncertain", "value": None, "source": "uncertain"},
                ):
                    chal = gui.commit_and_verify_vouchers(
                        readback=[app2, rej2], verify_only=True, answer_path=ans2, **opts2
                    )
                    self.assertEqual(len(chal["field_ids"]), 1)
                    blocked = gui.commit_and_verify_vouchers(
                        field_readings={chal["field_ids"][0]: "MISSING_STAMP"},
                        verify_only=True, answer_path=ans2, **opts2,
                    )
                self.assertEqual(blocked["error"], "readback_mismatch")
                self.assertEqual(blocked["mismatch"]["source"], "blind_crop_contradicted")
                self.assertFalse(ans2.exists())

    # ------------------------------------------------------------------
    # P1a: Strict final audit coverage & pagination regressions
    # ------------------------------------------------------------------

    def test_p1_audit_complete_cannot_override_incomplete_navigation(self):
        self.prepare()
        gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        approved, rejected = self.readback()
        # Force an interrupted audit state.
        state = gui._load(self.root)
        state["audit"] = {
            "id": "A99",
            "pages": [{"screen": str(self.root / "PC-101_result.png"), "marked": str(self.root / "PC-101_result.png"),
                       "candidates": {}, "found": False, "comparable": False, "has_pager": False,
                       "pager_resolved": False, "confirmed": False}],
            "found": False,
            "pending_detected": False,
            "reached_end": False,
            "all_known_pages_visited": False,
            "has_unresolved_pager": False,
            "navigation_interrupted": True,
            "unresolved_views": [0],
            "pass": False,
        }
        gui._save(self.root, state)
        out = gui.commit_and_verify_vouchers(
            readback=[approved, rejected],
            audit_readback={"audit_id": "A99", "complete": True, "pages": [{"page": 0, "pending": []}]},
            verify_only=True,
            answer_path=self.answer,
            **self.opts,
        )
        self.assertTrue(out.get("resume_audit"), out)
        self.assertFalse(out["coverage"]["reached_end"])
        self.assertTrue(out["coverage"]["navigation_interrupted"])
        self.assertFalse(self.answer.exists())

    def test_p1_audit_pager_not_satisfied_by_unchanged_pagedown(self):
        self.desktop = ScreenshotDesktop(
            self.root,
            codes=["PC-101", "PC-202", "PC-303", "PC-404"],
            dept=["Funding", "Funding", "Operations", "Operations"],
            amounts=[1200, 2800, 3400, 4100],
            page_size=2,
            show_pager=True,
        )
        with patch.object(tools, "gui_client", return_value=self.desktop):
            self.prepare()
            out = gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
            self.assertTrue(out.get("has_unresolved_pager"), out)
            self.assertFalse(out["coverage"]["reached_end"])
            self.assertFalse(out["coverage"]["all_known_pages_visited"])
            # Trying complete=True before clicking Next page must NOT pass.
            audit_id = out["audit_id"]
            approved, rejected = self.readback()
            still = gui.commit_and_verify_vouchers(
                readback=[approved, rejected],
                audit_readback={"audit_id": audit_id, "complete": True, "pages": [{"page": 0, "pending": []}]},
                verify_only=True,
                answer_path=self.answer,
                **self.opts,
            )
            self.assertTrue(still.get("has_unresolved_pager"), still)
            self.assertFalse(self.answer.exists())
            # Navigating with Next page resolves page 0 pager and visits page 1 (no more pager).
            after_next = gui.audit_pending_vouchers(next_page={"box": self.desktop.pager_box()}, **self.opts)
            self.assertEqual(after_next, {"audit_complete": True}, after_next)
            done = gui.commit_and_verify_vouchers(
                verify_only=True,
                answer_path=self.answer,
                **self.opts,
            )
            self.assertTrue(done["ok"], done)
            self.assertTrue(self.answer.exists())

    def test_p1_audit_timeout_resume_and_stale_evidence(self):
        self.prepare()
        gui.commit_and_verify_vouchers(answer_path=self.answer, **self.opts)
        approved, rejected = self.readback()
        # Trigger deadline=0 so navigation is interrupted cleanly with resume_audit.
        interrupted = gui.audit_pending_vouchers(refresh=True, deadline_sec=0, **self.opts)
        self.assertTrue(interrupted.get("resume_audit"), interrupted)
        self.assertTrue(interrupted["coverage"]["navigation_interrupted"])
        old_id = interrupted["audit_id"]
        # Resume finishes navigation and bumps audit_id (or completes cleanly).
        resumed = gui.audit_pending_vouchers(**self.opts)
        self.assertEqual(resumed, {"audit_complete": True}, resumed)
        # Stale audit_id must be rejected.
        with self.assertRaisesRegex(ValueError, "fresh audit images"):
            gui.audit_pending_vouchers(
                readback={"audit_id": old_id, "complete": True, "pages": [{"page": 0, "pending": []}]},
                **self.opts,
            )
        done = gui.commit_and_verify_vouchers(readback=[approved, rejected], verify_only=True,
                                                answer_path=self.answer, **self.opts)
        self.assertTrue(done["ok"], done)

    # ------------------------------------------------------------------
    # P1b: Scalability 5 & 10 target vouchers (multipage, reorder, dupes)
    # ------------------------------------------------------------------

    def _run_scale_scenario(self, target_count, *, page_size=10, show_pager=False, test_recovery=False):
        from time import perf_counter, process_time

        codes, depts, amounts, missing = [], [], [], set()
        expected_approved, expected_rejected = {}, {}
        t_idx = 0
        for slot in range(target_count + max(2, target_count // 2)):
            is_target = (slot % 3 != 2) and (t_idx < target_count)
            if is_target:
                code = f"PC-{101 + t_idx}"  # close codes: PC-101..PC-110
                amt = 1200 if t_idx % 3 == 0 else (1500 + (t_idx // 2) * 100)
                is_reject = (t_idx % 2 == 1)
                idx = len(codes)
                if is_reject:
                    missing.add(idx)
                    expected_rejected[code] = "MISSING_STAMP"
                else:
                    expected_approved[code] = amt
                codes.append(code)
                depts.append("Funding")
                amounts.append(amt)
                t_idx += 1
            else:
                codes.append(f"PC-{900 + slot}")
                depts.append("Operations")
                amounts.append(3400 + slot)
        while t_idx < target_count:
            code = f"PC-{101 + t_idx}"
            amt = 1200 if t_idx % 3 == 0 else 2500
            idx = len(codes)
            if t_idx % 2 == 1:
                missing.add(idx)
                expected_rejected[code] = "MISSING_STAMP"
            else:
                expected_approved[code] = amt
            codes.append(code)
            depts.append("Funding")
            amounts.append(amt)
            t_idx += 1

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        desk = ScreenshotDesktop(root, codes=codes, dept=depts, amounts=amounts,
                                 page_size=page_size, show_pager=show_pager)
        desk.missing_stamp_indices = missing
        ans = root / "answer.json"
        opts = {"work_dir": root}
        exec_times = []
        t0_wall, t0_cpu = perf_counter(), process_time()

        def timed(fn, *a, **kw):
            s = perf_counter()
            res = fn(*a, **kw)
            exec_times.append(perf_counter() - s)
            return res

        with patch.object(tools, "gui_client", return_value=desk):
            timed(gui.discover_gui_task,
                  instruction="Hãy xử lý **tất cả phiếu chi của Funding** đang chờ duyệt.", **opts)
            timed(gui.discover_gui_task, policy_link=[100, 100], **opts)
            listing = timed(gui.discover_gui_task, policy_evidence="MISSING_STAMP", pages_read=1, **opts)
            list_screens = [listing]
            if show_pager:
                while desk.has_next_page():
                    listing = timed(gui.discover_gui_task,
                                    list_navigation=[{"type": "click", "x": 360, "y": 600}], **opts)
                    list_screens.append(listing)
            else:
                while desk.has_next_page():
                    listing = timed(gui.discover_gui_task,
                                    list_navigation=[{"type": "key", "keys": ["Page_Down"]}], **opts)
                    list_screens.append(listing)
            rows = []
            page_counts = []
            pitch = desk.row_pitch()
            for li, linfo in enumerate(list_screens):
                cnt = 0
                visible = desk.order[li * page_size:(li + 1) * page_size]
                for k, orig_idx in enumerate(visible):
                    if depts[orig_idx] != "Funding":
                        continue
                    y = 135 + k * pitch
                    c = codes[orig_idx]
                    rows.append(dict(code=c, department="Funding", status="pending", list_index=li,
                                     code_box=box(30, y, c), department_box=box(140, y, "Funding"),
                                     pending_box=box(260, y, "Pending"), click=[55, y + 4]))
                    cnt += 1
                page_counts.append(cnt)

            desk.page = 0
            col = timed(gui.collect_voucher_evidence,
                        dict(department="Funding", complete=True, page_counts=page_counts, rows=rows),
                        seek_actions=[{"type": "key", "keys": ["Home"]}] + [{"type": "key", "keys": ["Page_Down"]}] * 2 if not show_pager else [],
                        **opts)
            while col.get("resume_collection"):
                col = timed(gui.collect_voucher_evidence, **opts)
            self.assertTrue(col.get("contact_sheets"), col)

            decisions = []
            for idx, c in enumerate(codes):
                if depts[idx] != "Funding":
                    continue
                rej = idx in missing
                d = dict(code=c, department="Funding", status="pending", amount=amounts[idx],
                         decision="reject" if rej else "approve",
                         identity_box=box(90, 100, c), department_box=box(90, 140, "Funding"),
                         pending_box=box(90, 220, "Pending"), amount_box=box(90, 180, str(amounts[idx])),
                         submit_box=box(430, 340, "Reject now") if rej else box(430, 300, "Approve now"))
                if rej:
                    d.update(reason="MISSING_STAMP", reason_box=box(430, 380, "Type reason"))
                decisions.append(d)
            r_res = timed(gui.resolve_vouchers, decisions, reason_codes=["MISSING_STAMP"], **opts)
            self.assertTrue(r_res["ok"], r_res)

            if test_recovery:
                desk.interrupt = True
                c_res = timed(gui.commit_and_verify_vouchers, answer_path=ans, **opts)
                self.assertIn("transport interrupted", c_res.get("check", ""), c_res)
                c_res = timed(gui.commit_and_verify_vouchers,
                              recovery={"code": decisions[0]["code"], "department": "Funding", "status": "approved"},
                              answer_path=ans, **opts)
                self.assertIn("pending_verification", c_res, c_res)
            else:
                c_res = timed(gui.commit_and_verify_vouchers, answer_path=ans, **opts)
            while c_res.get("resume_commit"):
                c_res = timed(gui.commit_and_verify_vouchers, answer_path=ans, **opts)

            # Build readbacks for all verified targets.
            rb = []
            for d in decisions:
                c = d["code"]
                if d["decision"] == "approve":
                    rb.append(dict(code=c, department="Funding", status="approved", amount=d["amount"],
                                   identity_box=box(90, 100, c), status_box=box(90, 220, "Approved"),
                                   department_box=box(90, 140, "Funding"), amount_box=box(90, 180, str(d["amount"]))))
                else:
                    rb.append(dict(code=c, department="Funding", status="rejected", reason="MISSING_STAMP",
                                   identity_box=box(90, 100, c), status_box=box(90, 220, "Rejected"),
                                   department_box=box(90, 140, "Funding"), reason_box=box(90, 260, "MISSING_STAMP")))
            final = timed(gui.commit_and_verify_vouchers, readback=rb, verify_only=True,
                          answer_path=ans, **opts)
            while final.get("audit_screens") and not final.get("ok"):
                audit_rb = {
                    "audit_id": final["audit_id"],
                    "complete": True,
                    "pages": [{"page": i, "pending": []} for i in range(len(final["audit_screens"]))],
                }
                final = timed(gui.commit_and_verify_vouchers, audit_readback=audit_rb, verify_only=True,
                              answer_path=ans, **opts)

        wall = perf_counter() - t0_wall
        cpu = process_time() - t0_cpu
        self.assertTrue(final.get("ok"), final)
        self.assertEqual(len(desk.writes), target_count)
        self.assertEqual(len(set(desk.writes)), target_count)
        for i, d in enumerate(depts):
            if d != "Funding":
                self.assertEqual(desk.status[i], "Pending")
                self.assertNotIn(codes[i], desk.writes)
        report = json.loads(ans.read_text(encoding="utf-8"))
        self.assertEqual(set(report["da_duyet"]), set(expected_approved))
        self.assertEqual(report["tu_choi"], expected_rejected)
        self.assertEqual(report["tong_tien_duyet"], sum(expected_approved.values()))
        self.assertLess(max(exec_times), 60.0)
        return {
            "targets": target_count,
            "gui_actions": len(desk.actions),
            "exec_calls": len(exec_times),
            "detail_sheets": len(col["contact_sheets"]),
            "result_sheets": len(c_res.get("result_sheets", [])),
            "wall_s": round(wall, 3),
            "cpu_s": round(cpu, 3),
            "max_exec_s": round(max(exec_times), 3),
        }

    def test_p1_scalability_5_vouchers_with_reorder_and_recovery(self):
        m = self._run_scale_scenario(5, page_size=8, show_pager=False, test_recovery=True)
        print("SCALE_5:", m)
        self.assertEqual(m["detail_sheets"], 2)

    def test_p1_scalability_10_vouchers_multipage_reorder_and_close_codes(self):
        m = self._run_scale_scenario(10, page_size=8, show_pager=False, test_recovery=False)
        print("SCALE_10:", m)
        self.assertEqual(m["detail_sheets"], 3)

    def test_detect_layout_sidebar_and_bordered_table_listing(self):
        from team_agent import d1_visual as visual

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sidebar_list.png"
            im = Image.new("RGB", (1280, 720), "#f8fafc")
            draw = ImageDraw.Draw(im)
            # Dark left sidebar + top bar simulating live desktop theme
            draw.rectangle((0, 0, 220, 720), fill="#1e293b")
            draw.text((24, 30), "Menu", fill="#f8fafc")
            draw.text((24, 80), "Vouchers", fill="#cbd5e1")
            draw.text((24, 120), "Reports", fill="#cbd5e1")
            # Outer card border + bordered multi-row voucher table
            table_x0, table_y0, table_x1, table_y1 = 248, 96, 1240, 326
            draw.rectangle((table_x0, table_y0, table_x1, table_y1), outline="#64748b", width=1)
            for cx in (380, 560, 760, 960):
                draw.line((cx, table_y0, cx, table_y1), fill="#64748b", width=1)
            row_ys = [100, 146, 192, 238, 284]
            for ry in row_ys:
                draw.line((table_x0, ry + 42, table_x1, ry + 42), fill="#94a3b8", width=1)
            headers = ("Code", "Dept", "Amount", "Status", "Action")
            for x, label in zip((260, 395, 575, 775, 975), headers):
                draw.text((x, row_ys[0] + 12), label, fill="#0f172a")
            sample_rows = [
                ("PC-4501", "Sales", "1.200.000", "Pending", "Open"),
                ("PC-4502", "Tech", "2.500.000", "Pending", "Open"),
                ("PC-4503", "Sales", "3.100.000", "Approved", "View"),
                ("PC-4504", "Ops", "950.000", "Pending", "Open"),
            ]
            for ry, cols in zip(row_ys[1:], sample_rows):
                for x, text in zip((260, 395, 575, 775, 975), cols):
                    fill = "#1d4ed8" if text in ("Open", "View") else "#111827"
                    draw.text((x, ry + 12), text, fill=fill)
            im.save(path)

            layout = visual.detect_layout(path, listing=True)
            self.assertGreaterEqual(len(layout), 5, layout)
            for rid, cols in layout.items():
                self.assertGreaterEqual(len(cols), 4, (rid, cols))

    def test_detect_layout_sidebar_and_bordered_detail_fields(self):
        from team_agent import d1_visual as visual

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sidebar_detail.png"
            im = Image.new("RGB", (1280, 720), "#f8fafc")
            draw = ImageDraw.Draw(im)
            draw.rectangle((0, 0, 220, 720), fill="#1e293b")
            draw.text((24, 30), "Menu", fill="#f8fafc")
            draw.rectangle((250, 80, 1220, 560), fill="#ffffff", outline="#64748b", width=1)
            draw.text((280, 110), "PC-4501", fill="#0f172a")
            draw.text((280, 150), "Sales", fill="#0f172a")
            draw.text((280, 190), "1.200.000", fill="#0f172a")
            draw.rectangle((280, 250, 420, 286), fill="#15803d")
            draw.text((312, 262), "Approve", fill="#ffffff")
            draw.rectangle((450, 250, 590, 286), fill="#b91c1c")
            draw.text((488, 262), "Reject", fill="#ffffff")
            im.save(path)

            fields = visual.detect_layout(path, listing=False)
            self.assertTrue(any(k.startswith("F") for k in fields), fields)
            self.assertTrue(any(k.startswith("B") for k in fields), fields)

    def test_discover_returns_rows_and_clear_errors_for_bad_row_id_and_unconfirmed_pdf(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            desk = ScreenshotDesktop(root)
            opts = {"work_dir": root}
            with patch.object(tools, "gui_client", return_value=desk):
                first = gui.discover_gui_task(
                    instruction="Hãy xử lý **tất cả phiếu chi của Funding** đang chờ duyệt.", **opts
                )
                self.assertIn("rows", first)
                self.assertIsInstance(first["rows"], dict)
                self.assertTrue(first["rows"], first)
                gui.discover_gui_task(policy_link=[100, 100], **opts)
                with self.assertRaisesRegex(ValueError, "Do NOT call g\\.mark_pdf_opened"):
                    gui.collect_voucher_evidence(**opts)
                listing = gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=1, **opts)
                self.assertTrue(listing["rows"], listing)
                bad_roster = {
                    "department": "Funding",
                    "complete": True,
                    "columns": {"code_box": "C1", "department_box": "C2", "pending_box": "C3"},
                    "rows": [{"code": "PC-101", "row_id": "L14", "list_index": listing["list_index"]}],
                }
                with self.assertRaisesRegex(ValueError, "unknown row_id 'L14'.*available rows"):
                    gui.collect_voucher_evidence(bad_roster, **opts)

    def test_visual_find_ignores_dark_sidebar_solid_region(self):
        from team_agent import d1_visual as visual

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "dark_sidebar.png"
            im = Image.new("RGB", (1280, 720), "#f8fafc")
            draw = ImageDraw.Draw(im)
            draw.rectangle((0, 0, 220, 720), fill="#1e293b")
            draw.text((260, 360), "PC-4441", fill="#2563eb")
            draw.text((260, 405), "PC-4442", fill="#2563eb")
            im.save(path)
            code_box = box(260, 360, "PC-4441")
            hit = visual.find(path, path, code_box)
            self.assertIsNotNone(hit)
            self.assertLessEqual(abs(hit[0] - code_box[0]), 2)
            self.assertLessEqual(abs(hit[1] - code_box[1]), 2)

    def test_list_index_defaults_idempotent_discover_and_auto_link_box(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            desk = ScreenshotDesktop(root)
            opts = {"work_dir": root}
            with patch.object(tools, "gui_client", return_value=desk):
                gui.discover_gui_task(
                    instruction="Hãy xử lý **tất cả phiếu chi của Funding** đang chờ duyệt.", **opts
                )
                gui.discover_gui_task(policy_link=[100, 100], **opts)
                first_list = gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=1, **opts)
                repeat_list = gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=1, **opts)
                self.assertEqual(repeat_list["list_index"], first_list["list_index"])
                self.assertEqual(repeat_list["screen"], first_list["screen"])

                # Wrong list_index=1 for row 2 on a 1-page list gives clear PAGE index guidance.
                bad_page_roster = {
                    "department": "Funding",
                    "complete": True,
                    "rows": [
                        dict(code="PC-101", department="Funding", status="pending", list_index=0,
                             code_box=box(30, 135, "PC-101"), department_box=box(140, 135, "Funding"),
                             pending_box=box(260, 135, "Pending")),
                        dict(code="PC-202", department="Funding", status="pending", list_index=1,
                             code_box=box(30, 200, "PC-202"), department_box=box(140, 200, "Funding"),
                             pending_box=box(260, 200, "Pending")),
                    ],
                }
                with self.assertRaisesRegex(ValueError, "PAGE index 0..0, NOT the row number"):
                    gui.collect_voucher_evidence(bad_page_roster, **opts)

                # Separate blue "Xem chi tiet" link on same row is auto-selected when code_box is plain black text.
                list_path = root / "separate_link.png"
                im = Image.new("RGB", (1280, 720), "white")
                draw = ImageDraw.Draw(im)
                draw.text((260, 180), "PC-4508", fill="#111827")
                draw.text((420, 180), "Funding", fill="#111827")
                draw.text((580, 180), "Pending", fill="#111827")
                draw.text((760, 180), "Xem chi tiet", fill="#1d4ed8")
                im.save(list_path)
                state = gui._load(root)
                state["list_screens"] = [str(list_path)]
                state["list_layouts"] = [{}]
                state["policy_read"] = True
                gui._save(root, state)
                resolved = gui._roster(state, {
                    "department": "Funding",
                    "complete": True,
                    "rows": [dict(
                        code="PC-4508",
                        department="Funding",
                        status="pending",
                        code_box=box(260, 180, "PC-4508"),
                        department_box=box(420, 180, "Funding"),
                        pending_box=box(580, 180, "Pending"),
                    )],
                })
                row_info = resolved["rows"]["PC-4508"]
                self.assertEqual(row_info["list_index"], 0)
                self.assertIn("link_box", row_info)
                self.assertGreater(row_info["click"][0], 740)

                # Clicking a non-link cell that keeps the list row on screen returns missing_detail.
                class StayOnListDesktop(ScreenshotDesktop):
                    def act(self, action, *, wait_after=0.1, with_grid=False, save_path=None):
                        self.actions.append(action)
                        target_path = Path(save_path or (self.root / "stay.png"))
                        self.screenshot(target_path, with_grid=with_grid)
                        return {"viewport_changed": True, "screenshot_path": str(target_path),
                                "grid_path": str(target_path)}

                stay_root = Path(tmp) / "stay"
                stay_root.mkdir()
                stay_desk = StayOnListDesktop(stay_root)
                stay_opts = {"work_dir": stay_root}
                with patch.object(tools, "gui_client", return_value=stay_desk):
                    gui.discover_gui_task(
                        instruction="Hãy xử lý **tất cả phiếu chi của Funding** đang chờ duyệt.", **stay_opts
                    )
                    gui.discover_gui_task(policy_link=[100, 100], **stay_opts)
                    gui.discover_gui_task(policy_evidence="MISSING_STAMP", pages_read=1, **stay_opts)
                    res = gui.collect_voucher_evidence({
                        "department": "Funding",
                        "complete": True,
                        "rows": [dict(
                            code="PC-101", department="Funding", status="pending",
                            code_box=box(30, 135, "PC-101"),
                            department_box=box(140, 135, "Funding"),
                            pending_box=box(260, 135, "Pending"),
                        )],
                    }, **stay_opts)
                    self.assertEqual(res["missing_detail"], "PC-101")
                    self.assertIn("stayed on the list view", res["reason"])
