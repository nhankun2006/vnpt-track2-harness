import csv
from pathlib import Path
import tempfile
import unittest

from team_agent import oracle_duyet_thanh_toan_ncc as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestDuyetThanhToanNCC(unittest.TestCase):
    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_rejects_near_miss_instruction(self):
        other = (TASKS / "d2.bang-cong-luong.s0100" / "instruction.md").read_text(encoding="utf-8")
        self.assertIsNone(solver.inputs(other))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_public_variants(self):
        for variant in (
            "d2.duyet-thanh-toan-ncc.s0100",
            "d2.duyet-thanh-toan-ncc.s0101",
            "d2.duyet-thanh-toan-ncc.s0102",
        ):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            route = identify(instruction)
            self.assertIsNotNone(route)
            self.assertEqual(route.family, "d2.duyet-thanh-toan-ncc")
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "ket_qua.csv"
                solver.run(
                    instruction,
                    task_dir / "environment/files/de_nghi_tt.xlsx",
                    task_dir / "environment/files/quy_che_thanh_toan.pdf",
                    task_dir / "environment/files/hop_thu",
                    out_path,
                )
                with out_path.open(encoding="utf-8") as f:
                    data = list(csv.reader(f))
                self.assertEqual(data[0], ["Mã đề nghị", "Quyết định", "Số tiền duyệt", "Mã lý do"])
                self.assertEqual(len(data), 13)  # header + 12 requests
                for rid, decision, amount, reason in data[1:]:
                    self.assertIn(decision, ("DUYET", "TU_CHOI"))
                    amt = int(amount)
                    self.assertGreaterEqual(amt, 0)
                    if decision == "TU_CHOI":
                        self.assertEqual(amt, 0)
                        self.assertIn(reason, ("TAM_GIU_CONG_NO", "HOA_DON_KHONG_HOP_LE", "THIEU_NGHIEM_THU"))
                    else:
                        self.assertIn(reason, ("DUYET_DU", "DUYET_KHAU_TRU"))


if __name__ == "__main__":
    unittest.main()
