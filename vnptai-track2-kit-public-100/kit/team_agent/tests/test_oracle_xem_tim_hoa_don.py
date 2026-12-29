import unittest

from team_agent import oracle_xem_tim_hoa_don as invoices


class InvoiceTest(unittest.TestCase):
    def setUp(self):
        self.target = ["NHÀ THUỐC HÀ", "05, Phố A", "02/03/2028 16:05", 78000]
        self.other = ["Quầy thuốc Hà", None, None, None]
        self.spec = 2, "nhà thuốc hà"

    def test_exact_name_and_blur(self):
        for rows in ([self.target, self.other], [self.other, self.target]):
            self.assertEqual(invoices.solve(self.spec, dict(invoices=rows)),
                             (*self.target[:3], "78000"))
        self.target[1:] = [None] * 3
        self.assertEqual(invoices.solve(self.spec, dict(invoices=[self.target, self.other])),
                         (self.target[0],) + (invoices.UNKNOWN,) * 3)

    def test_incomplete_or_ambiguous(self):
        self.assertIsNone(invoices.recognize("Xem chứng từ hóa đơn mua hàng của cửa hàng A"))
        for rows in ([self.target], [self.target]*2, [self.other]*2,
                     [self.other, [*self.target[:2], "31/02/2028 08:10", 78000]]):
            with self.assertRaises(ValueError):
                invoices.solve(self.spec, dict(invoices=rows))
