import unittest

from team_agent.oracle_chon_nha_cung_cap import evaluate
from team_agent.oracle_routes import identify


class QuoteTest(unittest.TestCase):
    def test_valid_boundary_and_losing_quote(self):
        request = dict(date="2026-12-31", days=4, qty={"A": 5, "B": 3},
                       rules=dict(signed="S", seal="D", valid="V", delivery="L"))
        q = dict(signed=True, seal=True, until=request["date"], days=4, unit=50, pack=2, threshold=3, percent=10, fee=3, free=135)
        quotes = {"B": dict(q, days=5, seal=False), "A": q, "C": dict(q, unit=51)}
        self.assertEqual(evaluate(request, quotes), dict(de_xuat="A", tong_gia_tri=238, bi_loai={"B": "D"}))
        self.assertIsNone(identify("gui.local báo giá"))
