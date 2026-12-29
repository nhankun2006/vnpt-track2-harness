import unittest

from team_agent import oracle_xem_bao_cao as reports


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.data = dict(year=2031, table_year=2031, code="BC-002/A", cost=773,
                         net=800, before_tax=27, tax=2, after_tax=25, branches=[["B", 150], ["A", 201]])

    def test_margin_rounding_and_order(self):
        for order in (self.data["branches"], self.data["branches"][::-1]):
            self.assertEqual(reports.solve(2031, dict(self.data, branches=order)), ("3.13", "BC-002/A", "A"))

    def test_reject_mismatches(self):
        for change in (dict(year=2030), dict(table_year=2030), dict(net=0), dict(tax=1),
                       dict(branches=[["A", 20], ["B", 20]]), dict(branches=[["A", 10], ["A", 20]])):
            with self.assertRaises(ValueError):
                reports.solve(2031, dict(self.data, **change))
        self.assertIsNone(reports.recognize("báo cáo tóm tắt trường 'lợi nhuận trước thuế'"))
