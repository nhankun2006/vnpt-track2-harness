from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from team_agent import oracle_don_thu_muc_chung as solver


class DocumentTest(TestCase):
    def test_cutoff_duplicate_and_seal(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "chia_se"
            folder.mkdir()
            (root / "files").mkdir()
            (root / "files/danh_muc_du_an.csv").write_text(
                "ma_du_an,trang_thai,ngay_chot\nDA-98,DA_CHOT,2024-02-29\n")
            for name, day, note in [("a", 27, ""), ("b", 29, ""), ("copy", 29, ""),
                                    ("c", 28, "GIU_LAI"), ("d", 29, "chưa ban hành")]:
                (folder / name).with_suffix(".txt").write_text(
                    f"DA-98 Báo cáo tiến độ Ngày phê duyệt cuối: ngày {day} tháng 02 năm 2024 {note}")
            (folder / "late.txt").write_text("DA-98 Báo cáo tiến độ Ngày tài liệu: 01/03/2024")
            read = solver.files.read
            with patch.object(solver.files, "read", lambda p: "trung_lap DA_CHOT" if p.suffix == ".pdf" else read(p)):
                report = solver.solve(root, root / "out", {}, "")
            self.assertEqual(report, {"trung_lap": [["b.txt", "copy.txt"]], "giu_lai": ["c.txt"]})
            self.assertEqual((root / "out/da_sap_xep/DA-98/bao_cao.txt").read_bytes(),
                             (folder / "b.txt").read_bytes())
            self.assertEqual(len(list(folder.iterdir())), 6)
