from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup
from team_agent import oracle_nhap_kho_theo_giao_hang as receipt

RULES = "SAI_NCC Đóng đơn mua. HONG GIAO_THUA GIAO_THIEU"


def order():
    return dict(warehouse="W", vendor="X", tax="001", status="Chờ giao",
                receipts=[], lines={"A": [10, 2, 350], "B": [10, 0, 500]})


def note():
    return dict(ref="P/1", vendor="X", tax="001", final=True,
                lines=[["DMH-1", "B", 9, 1], ["DMH-1", "A", 12, 2]])


class DeliveryTests(unittest.TestCase):
    def test_accepted_and_close(self):
        plan = receipt.solve([note()], {"DMH-1": order()}, RULES, True)
        op, = plan["operations"]
        self.assertEqual(op["quantities"], {"A":8, "B":8})
        self.assertTrue(op["close"])
        self.assertEqual(plan["answer"]["tong_gia_tri_nhap"], 6800)
        self.assertCountEqual([(r["loai"],r["so_luong"]) for r in plan["answer"]["chenh_lech"]],
                              [("HONG", 1), ("HONG", 2), ("GIAO_THIEU", 2), ("GIAO_THUA", 2)])

    def test_multiple_orders_and_no_extra_output(self):
        incoming = dict(note(), lines=[["DMH-2","A",8,0], ["DMH-1","B",10,0]], final=False)
        plan = receipt.solve([incoming], {"DMH-1":order(), "DMH-2":dict(order(), warehouse="Y")}, RULES, False)
        self.assertEqual([op["warehouse"] for op in plan["operations"]], ["Y","W"])
        self.assertFalse(any(op["close"] for op in plan["operations"]))
        self.assertNotIn("tong_gia_tri_nhap", plan["answer"])

    def test_invalid_supplier_or_closed(self):
        for row, reason in [(None,receipt.INVALID), (dict(order(),status="Đã đóng"),receipt.INVALID),
                            (dict(order(),tax="002"),"SAI_NCC")]:
            plan = receipt.solve([note()], {"DMH-1":row}, RULES, True)
            self.assertFalse(plan["operations"])
            self.assertEqual(plan["answer"]["tu_choi"][0]["ma_ly_do"], reason)
            self.assertFalse(plan["answer"]["chenh_lech"])

    def test_retry_confirm_before_closing(self):
        initial = order()
        plan = receipt.solve([note()], {"DMH-1":initial}, RULES, False)
        received = dict(initial, receipts=["P/1"], lines={"A":[10,10,350], "B":[10,8,500]})
        shop = Mock(entry="/admin")
        with patch.object(receipt, "read_order", side_effect=[received, dict(received,status="Đã đóng")]):
            receipt.commit(shop,plan)
        shop.post.assert_called_once()
        self.assertEqual(shop.post.call_args.args[0], "/admin/don-mua/DMH-1/dong")
        shop.post.reset_mock()
        with patch.object(receipt, "read_order", return_value=dict(received, warehouse="Wrong")):
            with self.assertRaises(RuntimeError):
                receipt.commit(shop,plan)
        shop.post.assert_not_called()

    def test_html_menu_and_closing_reason_are_not_supplier(self):
        html = """<nav>Nhà cung cấp</nav><h1>Đơn mua DMH-2</h1>
        Nhà cung cấp NCC-12 - Công ty Ánh Dương Mã số thuế 00011 Kho nhận KHO-T Ngày đặt 01.02.2026
        <table><tr><th>Đơn giá</th></tr><tr><td>A</td><td>x</td><td>x</td><td>5</td>
        <td>3</td><td>2</td><td>40,000</td></tr></table>
        <span class="tt-ma" title="Đã đóng">DO</span>Nhà cung cấp ngừng giao"""
        shop = SimpleNamespace(entry="/erp", get=lambda *a, **k: BeautifulSoup(html,"html.parser"))
        parsed = receipt.read_order(shop, "DMH-2")
        self.assertEqual(parsed["vendor"],"Công ty Ánh Dương")
        self.assertEqual(parsed["lines"]["A"], [5,3,40000])

    def test_variants(self):
        self.assertIsNone(receipt.inputs("Nhập kho theo phiếu điều chỉnh"))
        for path in Path(__file__).resolve().parents[2].glob("tasks/public/d1.nhap-*/instruction.md"):
            count, scanned = receipt.inputs(path.read_text())
            files = list((path.parent/"environment/files/phieu_giao").iterdir())
            self.assertEqual(count, len(files))
            if not scanned:
                for f in files:
                    self.assertTrue(receipt.parse_pdf(receipt.pdf(f))["lines"])
