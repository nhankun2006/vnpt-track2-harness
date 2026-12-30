from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

import openpyxl

from team_agent import oracle_bang_cong_luong as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestBangCongLuong(unittest.TestCase):
    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_policy_differs_across_variants(self):
        p0 = solver.read_policy_pdf(TASKS / "d2.bang-cong-luong.s0100/environment/files/quy_che_luong.pdf")
        p1 = solver.read_policy_pdf(TASKS / "d2.bang-cong-luong.s0101/environment/files/quy_che_luong.pdf")
        self.assertEqual(p0["resp_allowance"], Decimal("1000000"))
        self.assertEqual(p1["resp_allowance"], Decimal("800000"))
        self.assertEqual(p0["holidays"], {(1, 1), (4, 30), (5, 1), (9, 1), (9, 2)})

    def test_dependent_deduction_across_page_break(self):
        for sign in ("−", "-"):
            policy = solver.parse_policy(f"{sign}\n7.500.000 đồng cho mỗi người phụ thuộc")
            self.assertEqual(policy["dependent_deduction"], Decimal("7500000"))

    def test_progressive_tax(self):
        self.assertEqual(solver.progressive_tax(Decimal(0)), Decimal(0))
        self.assertEqual(solver.progressive_tax(Decimal("5000000")), Decimal("250000"))
        self.assertEqual(solver.progressive_tax(Decimal("10000000")), Decimal("750000"))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_rejects_near_miss_instruction(self):
        other = (TASKS / "d2.cong-theo-thang.s0100" / "instruction.md").read_text(encoding="utf-8")
        self.assertIsNone(solver.inputs(other))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_public_variants(self):
        for variant in ("d2.bang-cong-luong.s0100", "d2.bang-cong-luong.s0101"):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            route = identify(instruction)
            self.assertIsNotNone(route)
            self.assertEqual(route.family, "d2.bang-cong-luong")
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "bang_luong.xlsx"
                rows = solver.run(
                    instruction,
                    task_dir / "environment/files/cham_cong.xlsx",
                    task_dir / "environment/files/quy_che_luong.pdf",
                    out_path,
                )
                wb = openpyxl.load_workbook(out_path, data_only=True)
                ws = wb.active
                headers = [ws.cell(1, c).value for c in range(1, 7)]
                self.assertEqual(headers, ["Mã NV", "Lương theo công", "Làm thêm", "Phụ cấp", "Khấu trừ", "Thực lĩnh"])
                self.assertEqual(ws.max_row - 1, len(rows))
                for r in rows:
                    self.assertEqual(r[5], r[1] + r[2] + r[3] - r[4])
                    for amount in r[1:]:
                        self.assertIsInstance(amount, int)


if __name__ == "__main__":
    unittest.main()
