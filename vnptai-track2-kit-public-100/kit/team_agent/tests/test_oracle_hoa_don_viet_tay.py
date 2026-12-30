import unittest

from team_agent import oracle_hoa_don_viet_tay as vouchers


class VoucherTest(unittest.TestCase):
    def test_written_amount_and_duplicates(self):
        first = ["0008", "29/02/2028", "Ngô Anh", 3105000,
                 "Một triệu ba trăm linh năm nghìn đồng", "Thu tiền, đợt hai"]
        second = ["0007", "01/03/2028", "Hà An", 15000, "Mười lăm ngàn đồng", "Cọc"]
        rows = vouchers.solve(True, [first, second, first])
        self.assertEqual([r[0] for r in rows], ["0007", "0008"])
        self.assertEqual(sum(r[3] for r in rows), 1320000)
        self.assertEqual(rows[1][1:], [first[1], first[2], 1305000, first[-1]])
        for bad in ([first[0], "29/02/2027", *first[2:]], [*first[:-1], "Khác"],
                    [*first[:4], "một triệu triệu", "Cọc"], [8, *first[1:]]):
            with self.assertRaises(ValueError):
                vouchers.solve(True, [first, bad])

    def test_amount(self):
        self.assertEqual(vouchers.amount("Ba triều hai trăm nghìn đồng"), 3200000)
        self.assertEqual(vouchers.amount("Hai mươi mốt triệu bốn trăm năm mươi nghìn đồng"), 21450000)
        self.assertEqual(vouchers.amount("Một trăm mười nghìn đồng"), 110000)
        self.assertEqual(vouchers.amount("Hai mưoi ba trieu bo'n trăm năm mươi nghìn đồng"), 23450000)
        self.assertFalse(vouchers.recognize("nhập phiếu thu viết tay theo số tiền bằng số"))

    def test_conservative_middle_name_review(self):
        original = "Lý Hoàng Mai"
        for bad in ("Lý Hoang Mai", "Lý Hoàng My", "Lê Hoàng Mai", "Lý Mỹ Mai",
                    "Lý Hoàng An Mai", "", None, "Lý Hoàng\nMai"):
            self.assertEqual(vouchers.reviewed_name(original, bad), original)
        self.assertEqual(vouchers.reviewed_name("Lý Hoang Mai", original), original)
