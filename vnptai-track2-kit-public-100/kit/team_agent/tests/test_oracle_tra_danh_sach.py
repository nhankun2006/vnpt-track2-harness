from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from team_agent import oracle_tra_danh_sach as purchases

PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"
HEADER = "Danh sách\nMã Tên hàng Số lượng Ngày mua Thành tiền (đ)\n"


class PurchaseTests(unittest.TestCase):
    def test_wrap_boundary_and_repeat(self):
        pages = [HEADER + "001 Bộ giấy,\nloại A 7 01/01/2028 1.000 đ\n002 Máy",
                 HEADER + "in 6 31/01/2028 900 đ\n001 Khác 8 01/02/2028 110 đ\n"
                 "003 Bộ 8 31/01/2028 120 đ"]
        self.assertEqual(purchases.solve(pages, (1, 2028, 7)),
                         [["001", "Bộ giấy, loại A", "1000"], ["003", "Bộ", "120"]])
        with self.assertRaises(ValueError):
            purchases.solve(pages[:1], (1, 2028, 7))
        self.assertIsNone(purchases.recognize("lọc danh sách danh_sach.pdf theo đơn giá"))

    @unittest.skipUnless(PUBLIC.is_dir(), "public kit installed separately")
    def test_public_file(self):
        task, = PUBLIC.glob("d4.tra-danh-sach.*")
        text = (task / "instruction.md").read_text().casefold()
        criteria = purchases.recognize(text)
        self.assertEqual(purchases.recognize(text.replace("11/2026", "2/2028")), (2, 2028, 5))
        pdf = task / "environment/files/danh_sach.pdf"
        original = pdf.read_bytes()
        with TemporaryDirectory() as folder:
            out = Path(folder) / "result.csv"
            purchases.run(criteria, pdf, out)
            rows = out.read_text().splitlines()
            self.assertEqual(len(rows), 7)
            self.assertEqual(rows[0], "TB7065,Nước rửa chén 800 ml,7854000")
            self.assertEqual(rows[-1], "TB7001,Trà xanh đóng chai,2018000")
            self.assertEqual([out], list(Path(folder).iterdir()))
        self.assertEqual(original, pdf.read_bytes())
