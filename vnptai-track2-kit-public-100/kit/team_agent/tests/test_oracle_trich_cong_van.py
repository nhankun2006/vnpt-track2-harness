from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from team_agent import oracle_trich_cong_van as letters

PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"


class LetterTests(unittest.TestCase):
    def test_only_requested_fields(self):
        data = dict(so_cv="003/CV-HC", nguoi_ky="Ngô Hà", noi_nhan="Ban quản lý.;", chuc_danh="Giám đốc")
        self.assertEqual(letters.solve(["noi_nhan", "so_cv"], data),
                         ["noi_nhan=Ban quản lý", "so_cv=003/CV-HC"])
        for bad in ("Số 009/CV cũ", "003/CV\nextra=yes", ""):
            with self.assertRaises(ValueError):
                letters.solve(["so_cv"], dict(data, so_cv=bad))
        self.assertIsNone(letters.recognize("công văn /app/files/cong_van.pdf trích ngày thay thế"))

    @unittest.skipUnless(PUBLIC.is_dir(), "public kit installed separately")
    def test_public_scans(self):
        tasks = sorted(PUBLIC.glob("d4.trich-cong-van.*"))
        self.assertEqual(len(tasks), 2)
        for task, last in zip(tasks, ("noi_nhan", "chuc_danh")):
            fields = letters.recognize((task / "instruction.md").read_text().casefold())
            self.assertEqual(fields, ["so_cv", "nguoi_ky", last])
            source = task / "environment/files/cong_van.pdf"
            original = source.read_bytes()
            with TemporaryDirectory() as folder:
                letters.capture(folder, source)
                self.assertEqual({p.name for p in Path(folder).iterdir()}, {"head.png", "signature.png"})
                out = Path(folder) / "out.txt"
                out.write_text("old")
                with self.assertRaises(ValueError):
                    letters.save(["a=b\nc=d"], out)
                self.assertEqual(out.read_text(), "old")
            self.assertEqual(original, source.read_bytes())
