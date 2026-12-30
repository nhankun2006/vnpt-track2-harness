import unittest
from team_agent.oracle_doi_chieu_ba_ben import reconcile
from team_agent.oracle_routes import identify


class MatchTest(unittest.TestCase):
    def test_cutoff_reversals_and_precedence(self):
        inv = dict(mst="001", series="X", number="0007", price=5, total=10, qty=2, sku="Z")
        row = dict(mst_ban="001", ky_hieu="X", so_hoa_don="0007", ngay_hach_toan="2026-01-01",
                   trang_thai="DA_GHI_SO", ma_dong="1", loai="CHI", so_tien="10")
        ledger = [dict(row, ma_dong="2", loai="DAO"), row, dict(row, ma_dong="3", so_hoa_don="7")]
        result = reconcile(inv, inv, 10, 2, ledger, "2026-01-01")
        self.assertEqual(result["but_toan"], ["2", "1"])
        self.assertIsNone(result["reason_code"])
        self.assertEqual(reconcile(inv, inv, 0, 1, [row], "2026-01-01")["reason_code"], "TRUNG_HOA_DON")
        self.assertEqual(reconcile(dict(inv, mst="002"), inv, 0, 1, ledger, "2025-12-31")["reason_code"], "SAI_MST")
        self.assertIsNone(identify("đối chiếu ba bên hóa đơn"))
