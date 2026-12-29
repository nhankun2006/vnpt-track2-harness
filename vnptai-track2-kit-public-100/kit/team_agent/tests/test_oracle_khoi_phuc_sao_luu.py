from datetime import date
from io import BytesIO
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from unittest import TestCase

from team_agent import oracle_khoi_phuc_sao_luu as solver


class BackupTest(TestCase):
    def test_deny_overrides_grant(self):
        day = date(2024, 5, 7)
        rights = dict(base=["a"], revoked=False, changes=[
            ["a", "deny", None, "2024-05-07"], ["a", "grant", None, None],
            ["b", "grant", "2024-05-07", None], ["c", "grant", "2024-05-08", None]])
        self.assertEqual(solver.permitted(rights, day), {"b"})
        self.assertFalse(solver.permitted(dict(rights, revoked=True), day))

    def test_chain_and_whiteouts(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rows = []
            for index, names in enumerate([["x/a", "x/temp.bak", "x/../escape", "y/b"],
                                           ["x/.wh.a", "x/b"], ["x/c"], ["x/d"]], 1):
                path = folder / f"{index}.tar.gz"
                with tarfile.open(path, "w:gz") as archive:
                    for name in names:
                        member = tarfile.TarInfo(name)
                        member.size = 1
                        archive.addfile(member, BytesIO(b"x"))
                sha = solver.files.digest(path) if index != 3 else "bad"
                kind = "TOAN_PHAN" if index == 1 else "GIA_TANG"
                rows.append(f"{index};{path.name};{kind};{index-1};0{index}/03/2025;{sha}\n")
            (folder / "muc_luc.csv").write_text(
                "ma_goi;tep;loai;goi_cha;ngay_tao;sha256\n" + "".join(reversed(rows)))
            paths, broken = solver.chain(folder, date(2025, 3, 4), set())
            self.assertEqual(broken, ["3.tar.gz"])
            self.assertEqual(len(paths), 2)
            self.assertEqual(solver.chain(folder, date(2025, 3, 4), {"2.tar.gz"})[0], paths[:1])
            solver.restore(paths, {"x"}, folder)
            self.assertEqual([p.relative_to(folder).as_posix() for p in (folder / "khoi_phuc").rglob("*")
                              if p.is_file()], ["khoi_phuc/x/b"])
