import unittest

from team_agent.oracle_ho_so_du_thau import select
from team_agent.oracle_routes import identify


class TenderTest(unittest.TestCase):
    def test_technical_exclusions_and_boundary(self):
        rules = dict(opening="2026-02-28", days=10, months=24, minimum=100, names={"HDTT": "a", "BCTC": "b"})
        doc = dict(code="HDTT", archive="VT-X", issued="2025-06-10", expiry="2026-03-10",
                   accepted="2024-02-28", value=100)
        picked, report = select(rules, {"z": doc, "a": doc, "b": dict(doc, code="BCTC", audited=False),
                                         "q": {"code": None}})
        self.assertEqual(picked, {"HDTT": "a"})
        self.assertEqual(report["trung_lap"], [["a", "z"]])
        self.assertEqual(report["het_han"], [])
        self.assertEqual(select(dict(rules, days=11), {"z": doc})[1]["het_han"], ["HDTT"])
        ordered = dict(rules, names={"BCTC": "b", "HDTT": "a"})
        self.assertEqual(select(ordered, {"a": doc, "b": dict(doc, code="BCTC", audited=True)})[1]["hop_le"],
                         ["BCTC", "HDTT"])
        self.assertIsNone(identify("thư mời thầu trong hộp thư"))
