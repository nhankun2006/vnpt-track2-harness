from pathlib import Path
import unittest
from team_agent.oracle_duyet_phieu_chi_gui import Review, HEAD, DIRECTOR, LIMIT, decide, department


class VoucherTests(unittest.TestCase):
    def setUp(self):
        self.review = Review("Phòng A")
        self.rules = dict(event="policy", priority=[HEAD, DIRECTOR, LIMIT], limit=500, director_above=300)
        self.review.transition(self.rules)
        self.row = dict(event="list", rows=[["PC-7", "Phòng A", "Chờ duyệt", 500]], open="PC-7", point=[55,60])
        self.detail = dict(event="detail", code="PC-7", amount=500, department="Phòng A", status="Chờ duyệt",
                           head=True, director=True, stamp=True, approve=[2,3], reject=[4,5], field=[6,7])

    def test_threshold_and_priority(self):
        self.assertIsNone(decide(self.rules, 300, True, False, False))
        self.assertEqual(decide(self.rules, 501, False, False, False), HEAD)
        self.assertEqual(decide(self.rules, 501, True, True, False), DIRECTOR)
        self.assertEqual(decide(dict(self.rules, priority=[LIMIT]), 501, None, None, None), LIMIT)

    def test_scope_and_identity(self):
        for row in (["PC-7", "Phòng B", "Chờ duyệt", 500], ["PC-7", "Phòng A", "Đã duyệt", 500]):
            with self.assertRaises(ValueError):
                self.review.transition(dict(self.row, rows=[row]))
        self.review.transition(self.row)
        for change in ({"code":"PC-8"}, {"department":"Phòng B"}, {"amount":499}, {"head":None}):
            with self.assertRaises(ValueError):
                self.review.transition(self.detail | change)
        self.assertFalse(self.review.awaiting)

    def test_confirmation_and_no_double_click(self):
        self.review.transition(self.row)
        self.assertEqual(len(self.review.transition(self.detail)), 1)
        with self.assertRaises(ValueError):
            self.review.transition(self.detail)
        self.assertEqual(self.review.report()["tong_tien_duyet"], 0)
        self.review.transition(dict(event="confirm", code="PC-7", department="Phòng A", status="Đã duyệt"))
        self.assertEqual(self.review.report()["tong_tien_duyet"], 500)
        self.assertIsNone(self.review.transition(dict(event="finish", all_pages=True)))

    def test_rejection_needs_matching_reason(self):
        self.review.transition(self.row)
        actions = self.review.transition(dict(self.detail, stamp=False))
        self.assertEqual(actions[1], {"type":"type", "text":DIRECTOR})
        event = dict(event="confirm", code="PC-7", department="Phòng A", status="Từ chối", reason=HEAD)
        with self.assertRaises(ValueError):
            self.review.transition(event)
        self.review.transition(dict(event, reason=DIRECTOR))
        self.assertEqual(self.review.report()["tu_choi"], {"PC-7": DIRECTOR})

    def test_variants(self):
        self.assertIsNone(department("duyệt đề nghị chi"))
        for f in Path(__file__).resolve().parents[2].glob("tasks/public/d1.duyet-*/instruction.md"):
            self.assertIn(department(f.read_text()), f.read_text())
