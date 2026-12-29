from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

import openpyxl

from team_agent import d2_helper
from team_agent.oracle_d2_guides import D2_GUIDES, guide_for


EXPECTED_D2_FAMILIES = {
    "d2.bang-cong-luong",
    "d2.cong-theo-thang",
    "d2.dien-gia-tri",
    "d2.duyet-chi-quy",
    "d2.duyet-don-nghi-phep",
    "d2.duyet-thanh-toan-ncc",
    "d2.max-theo-nhom",
    "d2.tach-thanh-dong",
}


class TestD2GuidedMode(unittest.TestCase):
    def test_all_d2_families_have_guides(self):
        self.assertEqual(set(D2_GUIDES.keys()), EXPECTED_D2_FAMILIES)
        for family in EXPECTED_D2_FAMILIES:
            guide = guide_for(family)
            self.assertIsNotNone(guide)
            self.assertIn("d2_helper", guide)
        self.assertIsNone(guide_for("d1.cap-nhat-gia-hang-loat"))
        self.assertIsNone(guide_for("d4.tim-hoa-don"))

    def test_agent_has_no_d2_one_shot_bypass(self):
        agent_src = (Path(__file__).resolve().parents[1] / "agent.py").read_text(encoding="utf-8")
        self.assertNotIn("D2_BATCH_SOLVERS", agent_src)
        self.assertIn("guide_for(route.family)", agent_src)

    def test_helper_parsers(self):
        self.assertEqual(d2_helper.norm_code("pc- 0012 "), "PC0012")
        self.assertEqual(d2_helper.parse_date("05/03/2026"), date(2026, 3, 5))
        self.assertEqual(d2_helper.parse_date("2026-03-05"), date(2026, 3, 5))
        self.assertEqual(d2_helper.parse_month("Tháng 3/2026"), (2026, 3))
        self.assertEqual(d2_helper.parse_amount("1.250.000 đ"), 1250000)
        self.assertEqual(d2_helper.parse_amount(" - "), 0)
        self.assertEqual(d2_helper.parse_revenue("1.250 USD"), (Decimal("1250"), "USD"))
        self.assertEqual(d2_helper.round_half_up(2.5), 3)

    def test_verify_output_checks_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # Valid payroll
            p = t / "bang_luong.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["Mã NV", "Lương theo công", "Làm thêm", "Phụ cấp", "Khấu trừ", "Thực lĩnh"])
            ws.append(["NV1", 100, 20, 10, 5, 125])
            wb.save(p)
            self.assertEqual(d2_helper.verify_output("d2.bang-cong-luong", p), [])

            # Invalid payroll net mismatch
            ws.cell(2, 6).value = 999
            wb.save(p)
            self.assertTrue(d2_helper.verify_output("d2.bang-cong-luong", p))

            # Valid GUI JSON
            j = t / "answer.json"
            j.write_text(json.dumps({"tong_da_duyet": 1000, "so_phieu_tu_choi": 2}), encoding="utf-8")
            self.assertEqual(d2_helper.verify_output("d2.duyet-chi-quy", j), [])
            self.assertTrue(d2_helper.verify_output("d2.duyet-don-nghi-phep", j))


if __name__ == "__main__":
    unittest.main()
