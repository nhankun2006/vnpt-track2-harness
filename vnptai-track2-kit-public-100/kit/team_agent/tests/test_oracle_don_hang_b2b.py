import unittest
from team_agent.oracle_don_hang_b2b import remaining, plan
from team_agent.oracle_routes import identify


class OrderTest(unittest.TestCase):
    def test_annex(self):
        row = dict(sku="A", kho="TRU_SO", lan="1", hieu_luc="2026-10-01", duyet="DA_CHOT", so_luong_chot=7)
        changes = [dict(row, lan="10", duyet="HUY_DIEU_CHINH"), row, dict(row, kho="B")]
        delivery = [["X", "A", "B", "DA_NHAN", "2026-10-01", 12]]
        self.assertEqual(remaining({"A": 2}, changes, delivery, "X", "2026-10-01"), {"A": 2})
        self.assertIsNone(identify("hộp thư bang_gia.xlsx"))

    def test_quote_latest(self):
        m = {"from": "x", "body": "- 4 bộ Camera", "attachment": None}
        latest = dict(m, body="tạm hoãn")
        jobs, _ = plan(["2026-01-01", {"A": dict(name="Camera", prices={"Lẻ": 3}, sell=True)},
                        {"x": ["KH-A", "Lẻ"]}, [], [m, latest], True], [])
        self.assertEqual(jobs, [("KH-A", {}, latest, 12)])
