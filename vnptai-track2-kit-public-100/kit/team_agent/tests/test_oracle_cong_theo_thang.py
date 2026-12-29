from datetime import date
from pathlib import Path
import tempfile
import unittest

import openpyxl

from team_agent import oracle_cong_theo_thang as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestCongTheoThang(unittest.TestCase):
    def test_helpers_and_edge_cases(self):
        self.assertEqual(solver.normalize_doc_code("pc- 0012 "), "PC0012")
        self.assertEqual(solver.parse_date("05/03/2026"), date(2026, 3, 5))
        self.assertEqual(solver.parse_date("05-03-2026"), date(2026, 3, 5))
        self.assertEqual(solver.parse_date("2026-03-05"), date(2026, 3, 5))
        self.assertEqual(solver.parse_amount("1.250.000 đ"), 1250000)
        self.assertEqual(solver.parse_amount(" - "), 0)
        self.assertEqual(solver.parse_amount(None), 0)
        self.assertEqual(solver.extract_cancelled_code("Hủy PC-0335 - sai"), "PC0335")
        self.assertEqual(solver.extract_cancelled_code("Không hủy PC0001"), "")
        self.assertTrue(solver.is_excluded_note("Chi hộ khách hàng"))
        self.assertFalse(solver.is_excluded_note("Không phải chi hộ"))
        self.assertTrue(solver.is_excluded_note("Tạm ứng chưa quyết toán"))
        self.assertFalse(solver.is_excluded_note("Đã quyết toán tạm ứng, tính vào chi phí"))
        self.assertEqual(solver.period_bounds("01/2027", 25), (date(2026, 12, 26), date(2027, 1, 25)))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_rejects_near_miss_instruction(self):
        other = (TASKS / "d2.max-theo-nhom.s0100" / "instruction.md").read_text(encoding="utf-8")
        self.assertIsNone(solver.inputs(other))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_public_variants(self):
        for variant in ("d2.cong-theo-thang.s0100", "d2.cong-theo-thang.s0101"):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            route = identify(instruction)
            self.assertIsNotNone(route)
            self.assertEqual(route.family, "d2.cong-theo-thang")
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "data.xlsx"
                summary = solver.run(instruction, task_dir / "environment/files/data.xlsx", out_path)
                wb = openpyxl.load_workbook(out_path, data_only=True)
                self.assertEqual(wb.sheetnames, ["Sổ chi"])
                ws = wb["Sổ chi"]
                for r in range(2, 2 + len(summary["periods"])):
                    for c in range(3, 7):
                        self.assertIsInstance(ws.cell(r, c).value, int)
                self.assertGreater(summary["counted_docs"], 0)
                self.assertGreater(len(summary["cancelled"]), 0)

    def test_cross_period_cancel_and_order_invariance(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Sổ chi"
        ws.append(["Kỳ", "Ngày chốt", "Văn phòng phẩm", "Đi lại"])
        ws.append(["03/2026", "25/03/2026", None, None])
        ws.append(["04/2026", "25/04/2026", None, None])
        ws.append([])
        ws.append(["Ngày", "Số CT", "Văn phòng phẩm", "Đi lại", "Ghi chú"])
        ws.append(["01/03/2026", "PC-01", "100.000 đ", 0, None])
        ws.append(["02/03/2026", "pc 01", 100000, 0, None])  # duplicate
        ws.append(["05/03/2026", "PC02", 200000, 50000, None])
        ws.append(["10/04/2026", None, 200000, 50000, "Hủy PC-02"])  # cross-period cancel
        ws.append(["12/03/2026", "PC03", 300000, 0, "Chi hộ"])
        ws.append(["15/03/2026", "PC04", 400000, 0, "Không phải chi hộ"])
        summary = solver.solve_workbook(wb, cutoff_day=25)
        self.assertEqual(summary["totals"]["03/2026"], [500000, 0])
        self.assertEqual(summary["totals"]["04/2026"], [0, 0])


if __name__ == "__main__":
    unittest.main()
