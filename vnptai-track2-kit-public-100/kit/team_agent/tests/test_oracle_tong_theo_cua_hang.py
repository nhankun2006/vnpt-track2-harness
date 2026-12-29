import unittest

from team_agent import oracle_tong_theo_cua_hang as stores


class StoreTest(unittest.TestCase):
    def test_similar_names_and_unknown_total(self):
        rows = [["Cơm Hà", "A", "01/01/2027", None, 100, None],
                ["Cơm Hạ", "B", "02/01/2027", None, 300, "C4"],
                ["Cơm Hà", "C", "03/01/2027", None, 200, "C5"]]
        totals = dict(stores.solve((3, 2), rows[::-1]))
        self.assertEqual(totals, {"Cơm Hà": 300, "Cơm Hạ": 300})
        self.assertEqual(sum(totals.values()), sum(r[4] for r in rows))
        rows[0][4] = None
        self.assertEqual(dict(stores.solve((3, 2), rows)), {"Cơm Hà": stores.UNKNOWN, "Cơm Hạ": 300})
        for spec, data in [((4, 2), rows), ((3, 1), rows), ((4, 2), rows + rows[:1])]:
            with self.assertRaises(ValueError):
                stores.solve(spec, data)
        self.assertFalse(stores.recognize("tổng hợp chi tiêu /hoa_don/ theo cửa hàng"))
