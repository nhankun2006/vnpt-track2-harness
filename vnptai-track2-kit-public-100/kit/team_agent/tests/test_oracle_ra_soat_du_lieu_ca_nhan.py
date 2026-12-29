from unittest import TestCase

from team_agent import oracle_ra_soat_du_lieu_ca_nhan as solver


class ClassificationTest(TestCase):
    def test_exclusions(self):
        text = "MST: 0900000000\n✗ P1111111\n+84 912.345.678\n999000000000\n001-223-456-789"
        self.assertEqual(solver.classify(text, {"0912345678"}), {"CCCD"})
        self.assertEqual(solver.classify("A1234567 098.123.4567", set()), {"SDT", "HO_CHIEU"})
        self.assertFalse(solver.classify("88 0987654321", set()))

    def test_mixed_line_does_not_drop_valid_data(self):
        self.assertEqual(solver.classify("MST: 0900000000, SDT: 0912345678", set()), {"SDT"})
        self.assertEqual(solver.classify("✗ P1111111 | SDT: 0912345678", set()), {"SDT"})
        self.assertEqual(solver.classify("✗ P1111111 0912345678", set()), {"SDT"})
        self.assertEqual(solver.classify("MẪU THỬ 0900000000; CCCD 001-223-456-789", set()), {"CCCD"})

    def test_dictionary_priority(self):
        row = dict(he="a", ma_truong="k", ngay_chup="2025-07-01", gia_tri="R-a")
        def rule(start, end, kind):
            return dict(he="a", ma_truong="k", tu_ngay=start, den_ngay=end, loai=kind, trang_thai="AP_DUNG")
        rules = [rule("2025-06-01", "2025-07-01", "SDT"), rule("2025-06-01", "2025-07-02", "NOI_BO"),
                 rule("2025-01-01", "2025-12-31", "CCCD")]
        self.assertEqual(solver.substitute(row, rules), {"SDT"})
        self.assertFalse(solver.substitute(dict(row, gia_tri=""), rules))
