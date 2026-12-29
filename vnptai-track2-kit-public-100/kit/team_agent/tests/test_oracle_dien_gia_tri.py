from pathlib import Path
import tempfile
import unittest

import openpyxl

from team_agent import oracle_dien_gia_tri as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestDienGiaTri(unittest.TestCase):
    def test_regrade_status_and_rounding(self):
        self.assertEqual(solver.round_half_up(2.5), 3)
        self.assertEqual(solver.round_half_up(3.5), 4)
        self.assertTrue(solver.is_regrade_approved("Đã duyệt áp dụng"))
        self.assertTrue(solver.is_regrade_approved("Không hủy phiếu, giữ hiệu lực điều chỉnh"))
        self.assertTrue(solver.is_regrade_approved("Đề nghị hủy bị bác, chấp thuận sửa điểm"))
        self.assertFalse(solver.is_regrade_approved("Chờ hội đồng duyệt, chưa áp dụng"))
        self.assertFalse(solver.is_regrade_approved("Hủy phiếu theo đơn xin rút của học viên"))
        self.assertFalse(solver.is_regrade_approved("Đề nghị duyệt nhưng thiếu chữ ký giáo viên"))
        self.assertFalse(solver.is_regrade_approved("Từ chối, không duyệt sửa điểm"))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_rejects_near_miss_instruction(self):
        other = (TASKS / "d2.max-theo-nhom.s0100" / "instruction.md").read_text(encoding="utf-8")
        self.assertIsNone(solver.inputs(other))

    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_public_variants(self):
        for variant in ("d2.dien-gia-tri.s0100", "d2.dien-gia-tri.s0101"):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            route = identify(instruction)
            self.assertIsNotNone(route)
            self.assertEqual(route.family, "d2.dien-gia-tri")
            with tempfile.TemporaryDirectory() as tmp:
                out_path = Path(tmp) / "data.xlsx"
                summary = solver.run(instruction, task_dir / "environment/files/data.xlsx", out_path)
                wb = openpyxl.load_workbook(out_path, data_only=True)
                self.assertEqual(wb.sheetnames, ["Bảng điểm", "Phiếu phúc khảo"])
                self.assertGreater(summary["steps_applied"], 0)
                self.assertGreater(summary["students"], 0)


if __name__ == "__main__":
    unittest.main()
