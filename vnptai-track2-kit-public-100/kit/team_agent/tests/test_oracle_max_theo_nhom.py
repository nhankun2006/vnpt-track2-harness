from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

import openpyxl

from team_agent import oracle_max_theo_nhom as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestMaxTheoNhom(unittest.TestCase):
    def test_normalizers_and_notes(self):
        self.assertEqual(solver.normalize_branch(" cn-05 "), "CN05")
        self.assertEqual(solver.parse_month("Tháng 3/2026"), (2026, 3))
        self.assertEqual(solver.parse_month("T03/2026"), (2026, 3))
        self.assertEqual(solver.parse_revenue("1.250 USD"), (Decimal("1250"), "USD"))
        self.assertEqual(solver.parse_revenue("125.400.000 đ"), (Decimal("125400000"), "VND"))
        self.assertEqual(solver.classify_note("Số tạm, chờ chốt"), "provisional")
        self.assertEqual(solver.classify_note("Hết tạm tính, số chính thức"), "base")
        self.assertEqual(solver.classify_note("Không có điều chỉnh"), "base")
        self.assertEqual(solver.classify_note("Ghi bổ sung hóa đơn sót"), "adjustment")

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_rejects_near_miss_instruction(self):
        other = (TASKS / "d2.cong-theo-thang.s0100" / "instruction.md").read_text(encoding="utf-8")
        self.assertIsNone(solver.inputs(other))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_public_variants(self):
        for variant in ("d2.max-theo-nhom.s0100", "d2.max-theo-nhom.s0101"):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            route = identify(instruction)
            self.assertIsNotNone(route)
            self.assertEqual(route.family, "d2.max-theo-nhom")
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "data.xlsx"
                summary = solver.run(instruction, task_dir / "environment/files/data.xlsx", out_path)
                wb = openpyxl.load_workbook(out_path, data_only=True)
                self.assertEqual(wb.sheetnames, ["Doanh thu", "Sáp nhập", "Tỷ giá"])
                ws = wb["Doanh thu"]
                written = [ws.cell(r, 5).value for r in range(2, ws.max_row + 1) if ws.cell(r, 5).value is not None]
                self.assertEqual(len(written), summary["branches"])
                self.assertGreater(summary["merged_entries"], 0)

    def test_tie_breaking_merger_and_usd(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Doanh thu"
        ws.append(["Mã chi nhánh", "Doanh thu", "Tháng", "Ghi chú", "Cao nhất"])
        ws.append(["CN01", 100, "01/2026", None, None])
        ws.append(["cn-01", "100 đ", "T01/2026", "Hết tạm tính, số chính thức", None])  # tie
        ws.append(["CN02", "10 USD", "02/2026", None, None])  # merges into CN01
        ws.append(["CN01", 50, "02/2026", None, None])
        ws.append(["CN01", 20, "02/2026", "Ghi bổ sung hóa đơn sót", None])
        ws.append(["CN02", 999, "02/2026", "Số tạm tính", None])
        ws_m = wb.create_sheet("Sáp nhập")
        ws_m.append(["Chi nhánh cũ", "Chi nhánh nhận", "Từ tháng"])
        ws_m.append(["CN02", "CN01", "02/2026"])
        ws_r = wb.create_sheet("Tỷ giá")
        ws_r.append(["Tháng", "VND/USD"])
        ws_r.append(["02/2026", 20])
        solver.solve_workbook(wb)
        # CN01 in 02/2026 = 50 + 20 + (10 * 20) = 270
        self.assertEqual(wb["Doanh thu"].cell(5, 5).value, 270)
        self.assertIsNone(wb["Doanh thu"].cell(4, 5).value)
        self.assertIsNone(wb["Doanh thu"].cell(6, 5).value)


if __name__ == "__main__":
    unittest.main()
