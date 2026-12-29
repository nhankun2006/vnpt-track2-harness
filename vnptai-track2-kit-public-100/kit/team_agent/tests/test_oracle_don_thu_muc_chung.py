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

    def test_duplicate_basenames_in_different_subdirs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "chia_se/a").mkdir(parents=True)
            (root / "chia_se/b").mkdir(parents=True)
            (root / "files").mkdir()
            p1 = root / "chia_se/a/scan.png"
            p2 = root / "chia_se/b/scan.png"
            p1.write_bytes(b"img-1")
            p2.write_bytes(b"img-2")
            data = {"documents": {
                "a/scan.png": ["DA-10", "bao_cao", "2024-01-01", "ok"],
                "b/scan.png": ["DA-10", "bao_cao", "2024-02-01", "ok"],
            }}
            with patch.object(solver.files, "read", lambda p: "trung_lap" if p.suffix == ".pdf" else ""):
                report = solver.solve(root, root / "out", data, "")
            self.assertEqual(report, {"trung_lap": [], "giu_lai": []})
            self.assertEqual((root / "out/da_sap_xep/DA-10/bao_cao.png").read_bytes(), b"img-2")
