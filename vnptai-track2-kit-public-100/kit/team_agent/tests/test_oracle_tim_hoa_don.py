import unittest

from team_agent import oracle_tim_hoa_don as lookup


class LookupTest(unittest.TestCase):
    def setUp(self):
        self.text = ("/app/files/hoa_don/ **ba** hóa đơn của **an bình** hóa đơn lập ngày "
                     "25/09/2027 /app/output/ket_qua.csv không đọc được " + " | ".join(lookup.HEADER))
        self.spec = lookup.recognize(self.text)
        self.sales = [["AN BÌNH", "Hà Nội, VN", f"{d}/09/2027", "09:05", d, f"A{d}"]
                      for d in (26, 25, 24)]
        self.sales.append(["An Bình 2", None, "25/09/2027", None, 999, None])

    def test_exact_store_target_and_blur(self):
        row, = lookup.solve(self.spec, self.sales[::-1])
        self.assertEqual(row, ["AN BÌNH", "Hà Nội, VN", "25/09/2027 09:05", 25, 75])
        self.sales[0][4] = None
        self.assertEqual(lookup.solve(self.spec, self.sales)[0][-2:], [25, lookup.UNKNOWN])
        self.sales[1][4] = None
        self.assertEqual(lookup.solve(self.spec, self.sales)[0][-2:], [lookup.UNKNOWN]*2)

    def test_ambiguous_or_wrong_task(self):
        self.assertFalse(lookup.recognize(self.text.replace("ket_qua.csv", "other.csv")))
        with self.assertRaises(ValueError):
            lookup.solve(self.spec, self.sales[:1] + self.sales[2:])
        self.sales[2][2] = self.sales[1][2]
        with self.assertRaises(ValueError):
            lookup.solve(self.spec, self.sales)
