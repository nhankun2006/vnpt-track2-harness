from datetime import date
from pathlib import Path
import unittest

from pypdf import PdfReader

from team_agent import oracle_duyet_chi_quy as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestDuyetChiQuy(unittest.TestCase):
    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_inputs_and_policy_parsing(self):
        for variant, expected_week in (("d2.duyet-chi-quy.s0100", 45), ("d2.duyet-chi-quy.s0101", 44)):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            self.assertEqual(identify(instruction).family, "d2.duyet-chi-quy")
            spec = solver.inputs(instruction)
            self.assertIsNotNone(spec)
            self.assertEqual(spec["week"], expected_week)
            text = "\n".join(p.extract_text() or "" for p in PdfReader(task_dir / "environment/files/quy_che_chi_tien_mat.pdf").pages)
            policy = solver.parse_policy(text)
            self.assertGreater(policy["limit"], 0)
            self.assertGreater(policy["balance"], 0)

    def test_decide_vouchers_priority_and_balance(self):
        policy = {
            "limit": 15_000_000,
            "doc_required_above": 5_000_000,
            "balance": 20_000_000,
            "priority": [solver.DA_HUY, solver.THIEU_CHUNG_TU, solver.VUOT_HAN_MUC, solver.VUOT_SO_DU],
        }
        vouchers = [
            {"code": "PC1", "date": "02/11/2026", "amount": 10_000_000, "submit_order": 1, "has_document": True, "cancelled": False},
            {"code": "PC2", "date": "03/11/2026", "amount": 18_000_000, "submit_order": 2, "has_document": False, "cancelled": True},
            {"code": "PC3", "date": "04/11/2026", "amount": 12_000_000, "submit_order": 3, "has_document": True, "cancelled": False},
            {"code": "PC4", "date": "05/11/2026", "amount": 8_000_000, "submit_order": 4, "has_document": True, "cancelled": False},
            {"code": "PC_OUT", "date": "20/10/2026", "amount": 1_000_000, "submit_order": 0, "has_document": True, "cancelled": False},
        ]
        decisions, summary = solver.decide_vouchers(vouchers, policy, date(2026, 11, 2), date(2026, 11, 8))
        self.assertEqual(summary, {"tong_da_duyet": 18_000_000, "so_phieu_tu_choi": 2})
        self.assertEqual([d["reason"] for d in decisions], [None, "DA_HUY", "VUOT_SO_DU", None])


if __name__ == "__main__":
    unittest.main()
