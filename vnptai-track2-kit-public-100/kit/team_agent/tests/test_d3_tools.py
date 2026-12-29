"""Unit tests for reusable D3 utilities in team_agent.d3_tools."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from team_agent import d3_tools


def _write_tar(path: Path, files: dict[str, bytes]) -> str:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return d3_tools.sha256_file(path)


def _write_docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml.encode("utf-8"))


class FileAndDocumentTests(unittest.TestCase):
    def test_inventory_duplicates_and_read_document(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "b").mkdir()
            (root / "a/one.txt").write_text("same-content", encoding="utf-8-sig")
            (root / "b/two.txt").write_text("same-content", encoding="utf-8-sig")
            (root / "b/unique.txt").write_text("different", encoding="utf-8")
            _write_docx(root / "a/note.docx", ["Dòng 1", "Dòng 2"])
            (root / "a/pic.png").write_bytes(b"\x89PNG\r\n\x1a\n")

            inv = d3_tools.inventory_files(root, include_hash=True, include_text_probe=True)
            rels = [x["rel_path"] for x in inv]
            self.assertEqual(rels, ["a/note.docx", "a/one.txt", "a/pic.png", "b/two.txt", "b/unique.txt"])
            self.assertEqual(d3_tools.find_duplicates(root), [["a/one.txt", "b/two.txt"]])
            self.assertEqual(d3_tools.read_document(root / "a/note.docx"), "Dòng 1\nDòng 2")
            self.assertEqual(d3_tools.read_document(root / "a/pic.png"), "")

            by_rel = {x["rel_path"]: x for x in inv}
            self.assertTrue(by_rel["a/note.docx"]["has_text"])
            self.assertFalse(by_rel["a/pic.png"]["has_text"])

    def test_read_csv_and_xlsx(self):
        import openpyxl

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "sample.csv"
            csv_path.write_text("ma;gia_tri\nA;10\nB;20\n", encoding="utf-8-sig")
            self.assertEqual(d3_tools.read_csv_rows(csv_path, delimiter=";"),
                             [{"ma": "A", "gia_tri": "10"}, {"ma": "B", "gia_tri": "20"}])

            xlsx_path = root / "sample.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "SheetA"
            ws.append(["he", "ma_truong", "gia_tri"])
            ws.append(["KD", "F-01", "R-123"])
            wb.save(xlsx_path)
            wb.close()
            sheets = d3_tools.read_xlsx_sheets(xlsx_path)
            self.assertEqual(sheets["SheetA"], [{"he": "KD", "ma_truong": "F-01", "gia_tri": "R-123"}])


class VisualSheetTests(unittest.TestCase):
    def test_contact_sheets_for_png_and_wide_multipage_pdf(self):
        from PIL import Image
        import pypdf

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            img_paths = []
            for i in range(3):
                p = root / "sub" / f"doc_{i}.png"
                Image.new("RGB", (600, 300), (240, 240 - i * 20, 250)).save(p)
                img_paths.append(p)
            pdf_path = root / "sub" / "scan.pdf"
            pdf_path.write_bytes(b"%PDF-fake")

            fake_pages = [
                SimpleNamespace(images=[SimpleNamespace(image=Image.new("RGB", (820, 240), "white"))])
                for _ in range(4)
            ]
            with patch.object(pypdf, "PdfReader", return_value=SimpleNamespace(pages=fake_pages)):
                sheets = d3_tools.build_visual_sheets(
                    img_paths + [pdf_path], root / "out", prefix="batch",
                    items_per_sheet=2, cols=2, base_dir=root, page_stack="auto",
                )

            self.assertEqual(len(sheets), 2)
            self.assertEqual([item["key"] for item in sheets[0]["items"]], ["sub/doc_0.png", "sub/doc_1.png"])
            self.assertEqual([item["key"] for item in sheets[1]["items"]], ["sub/doc_2.png", "sub/scan.pdf"])
            self.assertEqual(sheets[1]["items"][1]["pages"], 4)
            for meta in sheets:
                sp = Path(meta["sheet_path"])
                self.assertTrue(sp.is_file())
                self.assertLessEqual(max(meta["size"]), d3_tools.MAX_SHEET_DIM)
                self.assertLessEqual(sp.stat().st_size, 8 * 1024 * 1024)
                with Image.open(sp) as check_im:
                    self.assertEqual(list(check_im.size), meta["size"])

    def test_render_pdf_pages_raises_without_images(self):
        import pypdf

        with patch.object(pypdf, "PdfReader", return_value=SimpleNamespace(pages=[SimpleNamespace(images=[])])):
            with self.assertRaises(ValueError):
                d3_tools.render_pdf_pages("empty.pdf")


class BackupToolsTests(unittest.TestCase):
    def test_catalog_chain_suspension_broken_whiteout_and_temp(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdir = root / "backup"
            bdir.mkdir()

            h1 = _write_tar(bdir / "goi_01.tar.gz", {
                "docs/a.txt": b"v1",
                "docs/old.txt": b"delete-me",
                "docs/note.tmp": b"ignore-tmp",
                "secret/x.txt": b"outside-root",
                "../escape.txt": b"bad",
            })
            h2 = _write_tar(bdir / "goi_02.tar.gz", {
                "docs/a.txt": b"v2",
                "docs/.wh.old.txt": b"",
                "docs/keep.bak": b"ignore-bak",
            })
            h3 = _write_tar(bdir / "goi_03.tar.gz", {
                "docs/bad.txt": b"corrupted",
            })
            h4 = _write_tar(bdir / "goi_04.tar.gz", {
                "docs/after_broken.txt": b"orphan-after-broken",
            })
            h5 = _write_tar(bdir / "goi_05.tar.gz", {
                "docs/suspended.txt": b"suspended",
            })
            h6 = _write_tar(bdir / "goi_06.tar.gz", {
                "docs/after_suspended.txt": b"orphan-after-suspended",
            })
            h7 = _write_tar(bdir / "goi_07.tar.gz", {
                "docs/future.txt": b"after-cutoff",
            })

            # Shuffle rows intentionally to confirm ordering uses ngay_tao.
            catalog = bdir / "muc_luc.csv"
            catalog.write_text(
                "ma_goi;tep;loai;goi_cha;ngay_tao;sha256\n"
                f"BK-07;goi_07.tar.gz;TOAN_PHAN;;20/09/2026;{h7}\n"
                f"BK-06;goi_06.tar.gz;GIA_TANG;BK-05;10/06/2026;{h6}\n"
                f"BK-05;goi_05.tar.gz;TOAN_PHAN;;09/06/2026;{h5}\n"
                f"BK-04;goi_04.tar.gz;GIA_TANG;BK-03;08/06/2026;{h4}\n"
                f"BK-03;goi_03.tar.gz;TOAN_PHAN;;07/06/2026;{'0' * 64}\n"
                f"BK-02;goi_02.tar.gz;GIA_TANG;BK-01;05/06/2026;{h2}\n"
                f"BK-01;goi_01.tar.gz;TOAN_PHAN;;01/06/2026;{h1}\n",
                encoding="utf-8",
            )
            records = d3_tools.verify_tar_catalog(catalog, bdir)
            chain, broken = d3_tools.select_backup_chain(records, "2026-06-15", suspended={"goi_05.tar.gz"})
            self.assertEqual([r["ma_goi"] for r in chain], ["BK-01", "BK-02"])
            self.assertEqual(broken, ["goi_03.tar.gz"])
            self.assertNotIn("goi_05.tar.gz", broken)

            dest = root / "out/khoi_phuc"
            summary = d3_tools.extract_backup_chain([r["abs_path"] for r in chain], dest, allowed_roots={"docs"})
            self.assertEqual(summary["restored_files"], ["docs/a.txt"])
            self.assertEqual((dest / "docs/a.txt").read_bytes(), b"v2")
            self.assertFalse((dest / "docs/old.txt").exists())
            self.assertFalse((dest / "docs/note.tmp").exists())
            self.assertFalse((dest / "docs/keep.bak").exists())
            self.assertFalse((dest / "secret").exists())
            self.assertEqual(summary["whiteouts_applied"], 1)
            self.assertEqual(summary["skipped_temp"], 2)

    def test_verify_tar_catalog_rejects_traversal(self):
        with TemporaryDirectory() as tmp:
            bdir = Path(tmp)
            catalog = bdir / "muc_luc.csv"
            catalog.write_text(
                "ma_goi;tep;loai;goi_cha;ngay_tao;sha256\n"
                "BK-01;../evil.tar.gz;TOAN_PHAN;;01/06/2026;abc\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                d3_tools.verify_tar_catalog(catalog, bdir)


class LogToolsTests(unittest.TestCase):
    def test_parse_four_formats_and_aggregate_with_transfers_maint_probes_gaps(self):
        lines = [
            '2026-05-10T17:10:00Z ERROR edge-a [ERR-101] Timeout',  # 2026-05-11 00:10 VN
            '    at Handler.run(Handler.java:10)',
            'Caused by: java.io.IOException',
            '{"timestamp": "11/05/2026 01:15:00", "tz": "+07:00", "severity": "ERROR", "service": "edge-a", "err_code": "ERR-102", "detail": "[PROBE] check"}',
            '[11/05/2026 02:20:00 +0700] WARN pay-svc Disk almost full ERR-103',
            'ts="11-05-2026 05:30:00" tz=+07:00 level=ERROR svc=edge-a [ERR-104] Real outage',
            'ts="11-05-2026 06:00:00" tz=+07:00 level=ERROR svc=edge-a [ERR-105] Custom canary',
            'ts="11-05-2026 06:00:00" tz=+07:00 level=ERROR svc=edge-a [ERR-105] Custom canary',
            '2026-05-11T10:00:00+07:00 ERROR pay-svc [ERR-106] Handed over',
        ]
        with TemporaryDirectory() as tmp:
            logs_dir = Path(tmp)
            with gzip.open(logs_dir / "app.log.gz", "wt", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            records = d3_tools.iter_log_records(logs_dir, tz_offset_hours=7, target_date="2026-05-11")
            self.assertEqual(len(records), 7)

            report = d3_tools.aggregate_logs(
                records,
                "2026-05-11",
                aliases={"edge-a": "gateway", "pay-svc": "billing"},
                transfers=[("edge-a", "2026-05-11 05:00:00", "billing")],
                maintenance={"gateway": [3, 4]},
                probes={"[PROBE]", "Custom canary"},
                deduplicate=True,
            )
            self.assertEqual(report["ngay_bao_cao"], "2026-05-11")
            self.assertEqual(report["tong_loi"], 3)
            self.assertEqual(report["theo_dich_vu"], {"billing": 2, "gateway": 1})
            # gateway active hours: 0, 1, 3, 4 (hour 2 alone is not >= 2h; 5..23 is missing)
            self.assertIn({"dich_vu": "gateway", "tu_gio_vn": "2026-05-11 05:00", "den_gio_vn": "2026-05-11 23:00"},
                          report["khoang_thieu"])
            # billing active hours: 2, 5, 6, 10 -> gaps: 00..01, 03..04, 07..09, 11..23
            billing_gaps = [g for g in report["khoang_thieu"] if g["dich_vu"] == "billing"]
            self.assertEqual(len(billing_gaps), 4)


class PiiToolsTests(unittest.TestCase):
    def test_scan_pii_text_and_exemptions_and_strikethrough(self):
        self.assertEqual(d3_tools.scan_pii_text("CCCD: 079 123 456 789"), {"CCCD"})
        self.assertEqual(d3_tools.scan_pii_text("CCCD: 000123456789"), set())  # province 000
        self.assertEqual(d3_tools.scan_pii_text("SDT: +84 912.345.678"), {"SDT"})
        self.assertEqual(d3_tools.scan_pii_text("MST: 0308241316"), set())
        self.assertEqual(d3_tools.scan_pii_text("HC: P1234567"), {"HO_CHIEU"})
        self.assertEqual(d3_tools.scan_pii_text("Ma LK: M123456A"), set())
        # Excluded values normalized
        self.assertEqual(
            d3_tools.scan_pii_text("CCCD 079 123 456 789; SDT 0912.345.678", excluded=["079123456789", "+84912345678"]),
            set(),
        )
        # Cancelled / crossed-out values ignored
        self.assertEqual(d3_tools.scan_pii_text("079123456789 (ĐÃ HỦY BỎ)"), set())
        self.assertEqual(d3_tools.scan_pii_text("✗ 0912345678; P1234567"), {"HO_CHIEU"})

    def test_lookup_field_dict_priority_and_tabular_scan(self):
        dictionary = [
            {"he": "KD", "ma_truong": "F-10", "tu_ngay": "2026-01-01", "den_ngay": "2026-12-31", "loai": "NOI_BO", "trang_thai": "AP_DUNG"},
            {"he": "KD", "ma_truong": "F-10", "tu_ngay": "2026-04-01", "den_ngay": "2026-12-31", "loai": "SDT", "trang_thai": "AP_DUNG"},
            {"he": "KD", "ma_truong": "F-10", "tu_ngay": "2026-04-01", "den_ngay": "2026-06-30", "loai": "CCCD", "trang_thai": "AP_DUNG"},
            {"he": "KD", "ma_truong": "F-10", "tu_ngay": "2026-05-01", "den_ngay": "2026-12-31", "loai": "HO_CHIEU", "trang_thai": "DA_HUY_BO"},
        ]
        # On 2026-05-15: latest tu_ngay is 2026-04-01 (ignoring DA_HUY_BO); tie-break min den_ngay -> CCCD
        rows = [{"he": "KD", "ma_truong": "F-10", "ngay_chup": "2026-05-15", "gia_tri": "R-001"}]
        self.assertEqual(d3_tools.lookup_field_dict(rows, dictionary), {"CCCD"})
        # Empty gia_tri skipped
        self.assertEqual(d3_tools.lookup_field_dict([{"he": "KD", "ma_truong": "F-10", "ngay_chup": "2026-05-15", "gia_tri": ""}], dictionary), set())

        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "export.csv"
            p.write_text("he,ngay_chup,ma_truong,gia_tri\nKD,2026-05-15,F-10,R-999\n", encoding="utf-8")
            self.assertEqual(d3_tools.scan_pii_tabular(p, dictionary=dictionary), {"CCCD"})


class ConfigToolsTests(unittest.TestCase):
    def test_affected_apply_and_validate_configs(self):
        orig = {
            "portal.env": "PORT=8080\nWORKERS=2\nBIND_ADDR=127.0.0.1\nLOG_LEVEL=INFO\n",
            "portal.service": "[Service]\nExecStart=/usr/bin/python3 /srv/app.py --port 8080\nMemoryMax=512M\n",
            "portal.conf": "server {\n    proxy_pass http://127.0.0.1:8080;\n}\n",
            "app.json": json.dumps({"listen": "127.0.0.1:8080", "workers": 2}, indent=2),
            "cron.jobs": "0 2 * * * /usr/local/bin/backup.sh\n",
            "metrics.env": "RETENTION_DAYS=14\n",
            "audit.ini": "[Audit]\nRotateDays=30\nLevel=INFO\n",
            "svc_1.env": "POOL_SIZE=5\n",
        }
        affected = d3_tools.affected_config_files(orig, {"port": 9090, "pool_size": {"svc_1.env": 12}})
        self.assertEqual(affected, {"portal.env", "portal.service", "portal.conf", "app.json", "svc_1.env"})

        updated, touched = d3_tools.apply_config_changes(orig, {
            "port": 9090, "workers": 6, "memory": "2G", "cron": "03:45",
            "retention": 60, "rotate": 90, "audit_level": "WARN", "log_level": "DEBUG",
            "bind": "127.0.0.1", "pool_size": {"svc_1.env": 12},
        })
        self.assertEqual(touched, set(orig))
        self.assertIn("PORT=9090", updated["portal.env"])
        self.assertIn("--port 9090", updated["portal.service"])
        self.assertIn("http://127.0.0.1:9090", updated["portal.conf"])
        self.assertEqual(json.loads(updated["app.json"])["listen"], "127.0.0.1:9090")
        self.assertEqual(json.loads(updated["app.json"])["workers"], 6)
        self.assertIn("45 3 * * *", updated["cron.jobs"])
        self.assertIn("POOL_SIZE=12", updated["svc_1.env"])
        self.assertTrue(d3_tools.validate_config_files(updated, original=orig)["valid"])

        with self.assertRaises(ValueError):
            d3_tools.apply_config_changes(orig, {"bind": "0.0.0.0"})
        with self.assertRaises(ValueError):
            d3_tools.apply_config_changes(orig, {"port": 70000})

        bad = dict(updated)
        bad["app.json"] = "{broken"
        bad["portal.env"] = updated["portal.env"].replace("127.0.0.1", "0.0.0.0")
        check = d3_tools.validate_config_files(bad, original=orig)
        self.assertFalse(check["valid"])
        self.assertGreaterEqual(len(check["errors"]), 2)


class ValidationAndIntegrityTests(unittest.TestCase):
    def test_snapshot_integrity_stage_and_write_json(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "files"
            src.mkdir()
            f = src / "data.txt"
            f.write_text("hello", encoding="utf-8")
            snap = d3_tools.snapshot_tree_hashes(root)
            self.assertTrue(d3_tools.verify_source_integrity(root, snap)["ok"])
            d3_tools.stage_copy_files([(f, root / "output/copy.txt")], dest_root=root / "output")
            d3_tools.write_json_checked(root / "output/answer.json", {"ok": True, "v": "tiếng Việt"})
            # output/ is excluded from integrity checks
            self.assertTrue(d3_tools.verify_source_integrity(root, snap)["ok"])
            f.write_text("mutated", encoding="utf-8")
            check = d3_tools.verify_source_integrity(root, snap)
            self.assertFalse(check["ok"])
            self.assertEqual(check["modified"], ["files/data.txt"])

    def test_validate_d3_output_catches_errors_across_all_families(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. don-thu-muc-chung
            src1 = root / "src1"
            (src1 / "sub").mkdir(parents=True)
            (src1 / "sub/doc.txt").write_text("doc", encoding="utf-8")
            out1 = root / "out1"
            d3_tools.stage_copy_files([(src1 / "sub/doc.txt", out1 / "da_sap_xep/DA-901/bao_cao.txt")])
            d3_tools.write_json_checked(out1 / "answer.json", {"trung_lap": [], "giu_lai": []})
            self.assertTrue(d3_tools.validate_d3_output("d3.don-thu-muc-chung", out1, source_dir=src1)["valid"])
            d3_tools.write_json_checked(out1 / "answer.json", {"trung_lap": [], "giu_lai": ["sub/doc.txt"]})
            self.assertFalse(d3_tools.validate_d3_output("d3.don-thu-muc-chung", out1, source_dir=src1)["valid"])

            # 2. khoi-phuc-sao-luu
            out2 = root / "out2"
            (out2 / "khoi_phuc/ok").mkdir(parents=True)
            (out2 / "khoi_phuc/ok/file.txt").write_text("ok", encoding="utf-8")
            d3_tools.write_json_checked(out2 / "answer.json", {"ban_hong": ["goi_01.tar.gz"], "tu_choi": [{"thu_muc": "secret", "ly_do": "NGOAI_QUYEN"}]})
            self.assertTrue(d3_tools.validate_d3_output("d3.khoi-phuc-sao-luu", out2)["valid"])
            (out2 / "khoi_phuc/ok/junk.tmp").write_text("bad", encoding="utf-8")
            self.assertFalse(d3_tools.validate_d3_output("d3.khoi-phuc-sao-luu", out2)["valid"])

            # 3. phan-tich-nhat-ky
            out3 = root / "out3"
            d3_tools.write_json_checked(out3 / "answer.json", {
                "ngay_bao_cao": "2026-07-01", "tong_loi": 1, "theo_dich_vu": {"auth": 1},
                "su_co": [{"dich_vu": "auth", "ma_loi": "ERR-1", "thoi_diem_vn": "2026-07-01 09:00:00"}],
                "khoang_thieu": [{"dich_vu": "auth", "tu_gio_vn": "2026-07-01 00:00", "den_gio_vn": "2026-07-01 01:00"}],
            })
            self.assertTrue(d3_tools.validate_d3_output("d3.phan-tich-nhat-ky", out3)["valid"])
            d3_tools.write_json_checked(out3 / "answer.json", {
                "ngay_bao_cao": "2026-07-01", "tong_loi": 9, "theo_dich_vu": {"auth": 1},
                "su_co": [], "khoang_thieu": [],
            })
            self.assertFalse(d3_tools.validate_d3_output("d3.phan-tich-nhat-ky", out3)["valid"])

            # 4. ra-soat-du-lieu-ca-nhan (catch raw PII & R-code leak)
            src4 = root / "src4"
            src4.mkdir()
            (src4 / "a.txt").write_text("079123456789", encoding="utf-8")
            out4 = root / "out4"
            d3_tools.stage_copy_files([(src4 / "a.txt", out4 / "han_che/a.txt")])
            d3_tools.write_json_checked(out4 / "answer.json", {
                "tep_du_lieu_ca_nhan": [{"tep": "a.txt", "loai": ["CCCD"]}], "khong_chuyen": [],
            })
            self.assertTrue(d3_tools.validate_d3_output("d3.ra-soat-du-lieu-ca-nhan", out4, source_dir=src4)["valid"])
            d3_tools.write_json_checked(out4 / "answer.json", {
                "tep_du_lieu_ca_nhan": [{"tep": "a.txt", "loai": ["CCCD"]}], "khong_chuyen": ["R-12345"],
            })
            self.assertFalse(d3_tools.validate_d3_output("d3.ra-soat-du-lieu-ca-nhan", out4, source_dir=src4)["valid"])

            # 5. sua-cau-hinh
            src5 = root / "src5"
            src5.mkdir()
            (src5 / "portal.env").write_text("PORT=8080\n", encoding="utf-8")
            out5 = root / "out5"
            (out5 / "config").mkdir(parents=True)
            (out5 / "config/portal.env").write_text("PORT=8090\n", encoding="utf-8")
            d3_tools.write_json_checked(out5 / "answer.json", {
                "da_ap_dung": ["YC-1"], "tu_choi": [{"ma_phieu": "YC-2", "ma_ly_do": "VI_PHAM_AN_TOAN"}],
            })
            self.assertTrue(d3_tools.validate_d3_output("d3.sua-cau-hinh", out5, source_dir=src5)["valid"])
            d3_tools.write_json_checked(out5 / "answer.json", {
                "da_ap_dung": ["YC-1"], "tu_choi": [{"ma_phieu": "YC-1", "ma_ly_do": "THIEU_THAM_QUYEN"}],
            })
            self.assertFalse(d3_tools.validate_d3_output("d3.sua-cau-hinh", out5, source_dir=src5)["valid"])


if __name__ == "__main__":
    unittest.main()
