from datetime import date
from pathlib import Path
import unittest

from team_agent.agent import _oracle_code
from team_agent.oracle_sales import refund_month, solve


class SalesTests(unittest.TestCase):
    def test_route(self):
        examples = Path(__file__).resolve().parents[2] / "tasks/examples"
        instruction = (examples / "d1.tra-cuu-doanh-so.s0001/instruction.md").read_text()
        code = _oracle_code(instruction)
        self.assertLessEqual(len(code), 12000)
        compile(code, "<execute>", "exec")
        self.assertIsNone(_oracle_code(instruction.replace("bán chạy nhất", "đắt nhất")))
        self.assertIsNone(_oracle_code("quy_che_phong_van.pdf lich_trong.xlsx lich_phong_van.json"))

    def test_close_is_inclusive_across_years(self):
        delivered = date(2025, 12, 31)
        self.assertEqual(refund_month(delivered, date(2026, 1, 5), 5), "2025-12")
        self.assertEqual(refund_month(delivered, date(2026, 1, 6), 5), "2026-01")

    def test_late_refund_gift_and_tie(self):
        questions = {
            "a": ("sku", "2026-01", "Website", None),
            "b": ("count", "2026-01", None, None),
            "c": ("customers", "2026-01", None, "2.000"),
            "d": ("net", "2026-01", None, None),
        }
        common = {"Trạng thái": "Đã giao", "Kênh": "Website", "Mã khách": "X", "Hạng khách": "Sỉ"}
        tables = {
            "orders": [
                {**common, "Mã đơn": "old", "Ngày giao": "2025-12-01"},
                {**common, "Mã đơn": "new", "Ngày giao": "2026-01-01"},
            ],
            "orders/new": [
                {"SKU": "gift", "Đơn giá": "0 ₫", "SL": "5"},
                {"SKU": "A", "Đơn giá": "1.000 ₫", "SL": "1"},
                {"SKU": "B-X-2", "Đơn giá": "2.000 ₫", "SL": "1"},
            ],
            "refunds": [
                {"Đơn": "old", "Tạo lúc": "2026-01-06T12:00:00", "Số tiền": "500 ₫"},
                {"Đơn": "new", "Tạo lúc": "2026-02-05T23:59:59", "Số tiền": "500 ₫"},
            ],
        }
        self.assertEqual(solve(questions, tables.__getitem__, 5),
                         {"a": "B-X-2", "b": 1, "c": [], "d": 2000})
