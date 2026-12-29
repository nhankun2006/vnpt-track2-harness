import unittest

from team_agent import oracle_xem_hop_dong as contracts


class ContractTest(unittest.TestCase):
    def test_scope_of_allowances_and_extension(self):
        data = dict(salary=12000, trial=9500, months=2, responsibility=1200, extension=1, extra=500)
        self.assertEqual(contracts.solve("monthly", data), ("12000", "1200", "13200"))
        self.assertEqual(contracts.solve("annual", data), ("9500", "139000"))
        self.assertEqual(contracts.solve("annual", dict(data, months=3)), ("9500", "136500"))

    def test_no_guessing(self):
        self.assertIsNone(contracts.recognize("hợp đồng lao động trường 'lương gia hạn'"))
        for m in (0, True, 13, None):
            with self.assertRaises(ValueError):
                contracts.solve("annual", dict(salary=12000, trial=9000, months=m))
        with self.assertRaises(ValueError):
            contracts.solve("monthly", dict(salary=12000, responsibility=None))
