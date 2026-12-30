from collections import Counter
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from team_agent import oracle_dieu_chinh_ton_kho as stock

RULES = """Gạo 1,5%
TRONG_DINH_MUC CHO_XU_LY KHONG_THUOC_KHO HANG_GIU_HO"""


class CountTests(unittest.TestCase):
    def test_reverse_moves_partial_retry_and_held_stock(self):
        records = [[1, "A", 197, ""], [2, "A", 4, "giữ hộ"], [3, "B", 7, ""], [4, "C", 2, ""]]
        data = {"A": (212, "Gạo", 100), "B": (6, "Other", 30)}
        answer = stock.reconcile(records, data, {"A": 15}, {"A": -3}, RULES, True)
        self.assertEqual(answer["tong_gia_tri_chenh_lech"], -270)
        self.assertEqual([r["phan_loai"] for r in answer["dieu_chinh"]], ["TRONG_DINH_MUC", "CHO_XU_LY"])
        self.assertEqual([r["dong"] for r in answer["loai_khoi_bien_ban"]], [2, 4])

    def test_zero_and_duplicate_lines(self):
        self.assertEqual(stock.reconcile([[1, "X", 5, ""], [2, "X", 2, ""]], {"X": (7, "", 0)},
                                         {}, {}, RULES, False), {"dieu_chinh": []})
        self.assertIsNone(stock.inputs("Kiểm kê doanh số"))

    def test_ledger_filters_warehouse_and_day(self):
        shop = Mock(entry="/")
        shop.pages.return_value = [dict(warehouseId=wh, date=day, type=kind, id="D")
                                   for wh, day, kind in [("A", "2026-04-30", "Nhập kho"),
                                                        ("B", "2026-05-01", "Nhập kho"),
                                                        ("A", "2026-05-01", "Xuất kho")]]
        shop.get.return_value = {"lines": [{"sku": "Z", "quantity": 8}]}
        self.assertEqual(stock.ledger(shop, "A", stock.date(2026, 4, 30), "REF")[0], {"Z": -8})
        shop.get.assert_called_once()

    def test_skip_written(self):
        shop = Mock(entry="/erp")
        with patch.object(stock, "ledger", side_effect=[({}, Counter(X=3)), ({}, Counter(X=3, Y=-1))]), \
                patch.object(stock, "inventory", return_value={"X": (5,), "Y": (4,)}):
            stock.commit(shop, dict(warehouse="W", ref="R", cutoff="2026-05-31",
                                    target={"X": 3, "Y": -1}, expected={"X": 5, "Y": 4}))
        shop.post.assert_called_once_with("/erp", {"m": "ton-kho", "MOI[SO_BB]": "R", "DC[W/Y]": "-1"})

    def test_available_documents(self):
        for path in Path(__file__).resolve().parents[2].glob("tasks/public/d1.dieu-*/instruction.md"):
            spec = stock.inputs(path.read_text())
            self.assertTrue(spec)
            if spec[-1].endswith(".pdf"):
                records = stock.pdf_rows(stock.pdf(path.parent / "environment" / spec[-1][5:]))
                self.assertTrue(records)
                self.assertEqual([r[0] for r in records], list(range(1, len(records)+1)))
