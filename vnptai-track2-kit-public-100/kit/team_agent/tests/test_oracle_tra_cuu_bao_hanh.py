import unittest

from team_agent.oracle_tra_cuu_bao_hanh import decide
from team_agent.oracle_routes import identify


class WarrantyTest(unittest.TestCase):
    def test_open_ticket(self):
        self.assertFalse(decide("2026-10-10", None, 6, [], {})["dong_ticket"])
        self.assertIsNone(identify("kiểm tra bảo hành qua đơn hàng"))

    def test_replacement_overlap_and_calendar(self):
        history = [("SUA_CHUA", "2024-02-01", "2024-02-06", "Chính hãng"),
                   ("SUA_CHUA", "2024-02-04", "2024-02-08", "Chính hãng"),
                   ("DOI_MOI", "2024-01-28", "2024-01-31", ""),
                   ("SUA_CHUA", "2024-02-13", "2024-02-28", "Không gia hạn")]
        r = decide("2024-03-07", "2023-12-01", 1, history, dict(reset=True, merge=True, exclude=True))
        self.assertEqual(r["han_bao_hanh"], "2024-03-07")
        self.assertEqual(r["trang_thai"], "CON_HAN")
