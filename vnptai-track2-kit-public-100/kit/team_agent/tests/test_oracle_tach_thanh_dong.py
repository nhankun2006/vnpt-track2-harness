from pathlib import Path
import tempfile
import unittest

import openpyxl

from team_agent import oracle_tach_thanh_dong as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestTachThanhDong(unittest.TestCase):
    def test_parse_orders_edge_cases(self):
        self.assertEqual(solver.parse_orders("ĐH-110\n#120 (hủy), DH110"), [110])
        self.assertEqual(solver.parse_orders("#160 (không hủy); DH170 (khách bỏ)"), [160])
        self.assertEqual(solver.parse_orders("640 (KH hỏi hủy - đã thuyết phục giữ)"), [640])
        self.assertEqual(solver.parse_orders("ĐH-610 (hủy phí ship - đơn vẫn giao); 560 (giao lại lần 2)"), [610, 560])
        self.assertEqual(solver.parse_orders("630 (bỏ - lên đơn mới), ĐH170"), [170])
        self.assertEqual(solver.parse_orders(None), [])

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_rejects_near_miss_instruction(self):
        other = (TASKS / "d2.cong-theo-thang.s0100" / "instruction.md").read_text(encoding="utf-8")
        self.assertIsNone(solver.inputs(other))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_public_variants(self):
        for variant in ("d2.tach-thanh-dong.s0100", "d2.tach-thanh-dong.s0101"):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            route = identify(instruction)
            self.assertIsNotNone(route)
            self.assertEqual(route.family, "d2.tach-thanh-dong")
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "data.xlsx"
                summary = solver.run(instruction, task_dir / "environment/files/data.xlsx", out_path)
                wb = openpyxl.load_workbook(out_path, data_only=True)
                self.assertEqual(wb.sheetnames, ["Dữ liệu", "Kết quả"])
                ws_out = wb["Kết quả"]
                self.assertEqual(ws_out.cell(1, 1).value, "Mã nhân viên")
                self.assertEqual(ws_out.cell(1, 2).value, "Số hiệu đơn")
                for r in range(2, ws_out.max_row + 1):
                    val = ws_out.cell(r, 2).value
                    self.assertTrue(val is None or isinstance(val, int))
                self.assertEqual(ws_out.max_row - 1, summary["rows"])

    def test_clears_stale_rows_and_preserves_empty_employee(self):
        wb = openpyxl.Workbook()
        ws_in = wb.active
        ws_in.title = "Dữ liệu"
        ws_in.append(["NV1", "ĐH-10, #10"])
        ws_in.append(["NV2", "#20 (hủy)"])
        ws_out = wb.create_sheet("Kết quả")
        ws_out.append(["Mã nhân viên", "Số hiệu đơn", "EXTRA"])
        for _ in range(10):
            ws_out.append(["OLD", 999])
        solver.solve_workbook(wb)
        self.assertEqual(ws_out.max_row, 3)
        self.assertEqual([ws_out.cell(2, 1).value, ws_out.cell(2, 2).value], ["NV1", 10])
        self.assertEqual([ws_out.cell(3, 1).value, ws_out.cell(3, 2).value], ["NV2", None])


if __name__ == "__main__":
    unittest.main()
