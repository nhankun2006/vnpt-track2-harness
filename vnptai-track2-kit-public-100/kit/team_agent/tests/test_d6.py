import unittest
from datetime import date

from team_agent.d6_gui import credit_reason, decisions, leave_reason, overdue_grace
from team_agent.d6_web import discount, elapsed, expense, filing_deadline


class PolicyTests(unittest.TestCase):
    def test_weekend_after_deadline_and_priority(self):
        policy = "chậm nhất 10 ngày làm việc, trừ 01/09/2026, 02/09/2026"
        self.assertEqual(filing_deadline(date(2026, 8, 19), policy), date(2026, 9, 4))
        dates = ["2026-08-18", "2026-08-19", "2026-09-05"]
        self.assertEqual(expense(policy, set(), "", "", dates, ""), "QUA_HAN_NOP")
        dates[-1] = "2026-09-04"
        self.assertEqual(expense(policy, set(), "", "", dates, ""), "THIEU_QUYET_DINH")
        self.assertEqual(filing_deadline(date(2026, 9, 4), "chậm nhất 2 ngày"), date(2026, 9, 6))

    def test_refund_window(self):
        start, end = date(2026, 8, 29), date(2026, 9, 3)
        self.assertEqual(elapsed(start, end, "ngày làm việc trừ 01/09/2026, 02/09/2026", 6), 2)
        self.assertEqual(elapsed(start, end, "tính cả ngày giao", 6), 6)

    def test_promo_priority_stack_and_rounding(self):
        args = [2, 2, 2, 1, 1, 0, 100, True, False, "Giảm theo %", 15, 70, 40]
        self.assertEqual(discount(*args), "HET_LUOT")
        args[3] = 0
        self.assertEqual(discount(*args), "NHOM_LOAI_TRU")
        args[5] = 333
        self.assertEqual(discount(*args), "KHONG_CONG_DON")
        args[7] = False
        self.assertEqual(discount(*args), 49)
        args[5] = 999
        self.assertEqual(discount(*args), 70)
        args[7:10] = [True, True, "Miễn phí vận chuyển"]
        self.assertEqual(discount(*args), 15)

    def test_tenure_and_notice(self):
        info = dict(start="11/08/2026", joined="11/08/2021", submitted="04/08/2026",
                    quota=12, used=8, left=4, days=5)
        rules = dict(notice=7, seniority=5)
        self.assertIsNone(leave_reason(info, rules))
        info["joined"] = "12/08/2021"
        self.assertEqual(leave_reason(info, rules), "HET_PHEP")
        info["submitted"] = "05/08/2026"
        self.assertEqual(leave_reason(info, rules), "BAO_TRUOC")

    def test_credit_grace_transcription(self):
        self.assertEqual(overdue_grace("quá hạn thanh toán hơn 15 ngày"), 15)
        self.assertEqual(overdue_grace("hạn thanh toán trước hôm nay"), 0)
        with self.assertRaises(ValueError):
            overdue_grace("không đọc được")

    def test_credit_uses_allocations_prior_approvals_and_strict_grace(self):
        profile = dict(limit=100, gold=True, invoices=[["A", "01/12/2026", 110], ["B", "10/10/2026", 30]],
                       payments=[["B", 30], ["A", 50]])
        rules = dict(grace=1, bonus=5)
        self.assertIsNone(credit_reason(profile, rules, date(2026, 12, 1), 10, 35))
        self.assertIsNone(credit_reason(profile, rules, date(2026, 12, 2), 10, 30))
        self.assertEqual(credit_reason(profile, rules, date(2026, 12, 2), 10, 31), "VUOT_HAN_MUC")
        self.assertEqual(credit_reason(profile, rules, date(2026, 12, 3), 10, 31), "NO_QUA_HAN")
        self.assertEqual(decisions({"A": None, "B": "NO_QUA_HAN"}),
                         {"da_duyet": ["A"], "tu_choi": {"B": "NO_QUA_HAN"}})
