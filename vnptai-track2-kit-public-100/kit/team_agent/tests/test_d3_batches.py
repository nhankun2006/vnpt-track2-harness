import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from team_agent import d3_batches as batches, d3_tools


class ReviewTests(unittest.TestCase):
    def test_mask_only_struck_label_on_review_copy(self):
        from PIL import Image, ImageDraw

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sheet.png"
            image = Image.new("RGB", (200, 80), "white")
            draw = ImageDraw.Draw(image)
            for y in (10, 34, 58):
                draw.line((5, y, 180, y), fill="black")
            for y in (22, 46):
                for x in range(14, 110, 4):
                    draw.line((x, y - 4, x, y + 4), fill="black")
            draw.line((12, 22, 112, 22), fill="black", width=2)
            image.save(path)
            batches.mask_cancelled_labels(path)
            with Image.open(path) as result:
                self.assertEqual(result.getpixel((14, 22)), (255, 255, 255))
                self.assertEqual(result.getpixel((14, 46)), (0, 0, 0))
                self.assertEqual(result.getpixel((14, 34)), (0, 0, 0))

    def test_document_date_ignores_draft_and_prioritizes_approval(self):
        text = "Ngày tạo nháp: 01/01/2026. Ngày tài liệu: 05/02/2026"
        self.assertEqual(batches.document_date(text), "2026-02-05")
        self.assertEqual(batches.document_date(text + " (Ngày phê duyệt cuối: ngày 7 tháng 3 năm 2026)"),
                         "2026-03-07")

    def test_company_tax_label_does_not_hide_separate_phone(self):
        for prefix in ("Mã số thuế (MST)", "MST nhà vận chuyển", "MST đơn vị"):
            text = prefix + ": 0801234567"
            self.assertEqual(d3_tools.scan_pii_text(text), set())
            self.assertEqual(d3_tools.scan_pii_text(text + "; Di động: 0912345678"), {"SDT"})

    def test_scan_focus_retains_data_grid_and_falls_back_for_unstructured_pages(self):
        from PIL import Image, ImageDraw

        cover = Image.new("RGB", (200, 300), "white")
        form = cover.copy()
        for y in range(20, 120, 15):
            ImageDraw.Draw(form).line((10, y, 190, y), fill="black")
        self.assertEqual(d3_tools.focus_scan_tables([cover]), [cover])
        grid, = d3_tools.focus_scan_tables([cover, form, cover])
        self.assertLess(grid.height, form.height)
        self.assertEqual(grid.getpixel((50, 4)), (0, 0, 0))

    def test_ocr_identifiers_are_classified_locally_with_exclusions(self):
        batch = dict(kind="pii_rows", keys=["a", "b"], indices=["0", "1"], excluded=["P1234567"])
        rows = {"0": ["Mã tham chiếu hiệu lực: 091 234 - 567 890", "Hộ chiếu: P1234567"],
                "1": ["Mã số thuế: 0812345678", "Di động: +84 912 345 678", "Giấy tờ: C7654321"]}
        self.assertEqual(batches.parse_review(batch, json.dumps(rows)),
                         {"a": ["CCCD"], "b": ["HO_CHIEU", "SDT"]})

    def test_crossed_rows_are_blanked_and_checked_rows_survive(self):
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (400, 100), "white")
        draw = ImageDraw.Draw(image)
        for y in (10, 40, 70):
            draw.line((10, y, 390, y), fill="black")
        for x in (10, 300, 390):
            draw.line((x, 10, x, 70), fill="black")
        for top in (17, 47):
            draw.text((20, top + 3), "0912345678", fill="black")
            draw.rectangle((336, top, 352, top + 16), outline="black", width=2)
        draw.line((340, 26, 343, 29), fill="black", width=2)
        draw.line((343, 29, 348, 21), fill="black", width=2)
        draw.line((340, 51, 348, 59), fill="black", width=2)
        draw.line((340, 59, 348, 51), fill="black", width=2)
        out, blanked = d3_tools.mask_rejected_rows(image)
        self.assertEqual(blanked, 1)
        self.assertEqual(out.crop((15, 45, 290, 65)).getextrema()[0], (255, 255))
        self.assertLess(out.crop((15, 15, 290, 35)).getextrema()[0][0], 128)

    def test_ocr_rows_with_cancelled_labels_are_ignored(self):
        batch = dict(kind="pii_rows", keys=["a"], indices=["0"], excluded=[])
        rows = {"0": ["Số thử nghiệm (bỏ): 031 642 285 031", "Số mẫu đã hủy: 001 531 470 698",
                      "SDT thử nghiệm: 0982 182 425"]}
        self.assertEqual(batches.parse_review(batch, json.dumps(rows)), {"a": []})

    def test_missing_tax_code_does_not_hide_following_phone(self):
        self.assertEqual(d3_tools.scan_pii_text("Mã số thuế không có, di động: 0912345678"), {"SDT"})

    def test_clean_review_validates_paths_and_dates(self):
        batch = dict(kind="documents", indices=["2"], keys=["chia_se/x.png"])
        for row in [["../DA-1", "bao_cao", "2026-01-01", "ok"],
                    ["DA-1", "../x", "2026-01-01", "ok"],
                    ["DA-1", "bao_cao", "2026-02-30", "held"],
                    ["DA-1", "bao_cao", "2026-02-03", "unknown"]]:
            with self.assertRaises(ValueError):
                batches.parse_review(batch, json.dumps({"2": row}))

    def test_clean_dedup_cutoff_and_held_copies(self):
        with TemporaryDirectory() as tmp, TemporaryDirectory() as work:
            root = Path(tmp)
            (root / "files").mkdir()
            (root / "files/danh_muc_du_an.csv").write_text(
                "ma_du_an,trang_thai,ngay_chot\nDA-1,DA_CHOT,2026-02-02\n")
            source = root / "chia_se"
            (source / "nested").mkdir(parents=True)
            for name in ("old", "current", "late", "hold", "draft"):
                (source / (name + ".txt")).write_text(name)
            (source / "nested/copy.txt").write_text("hold")
            batches.prepare(batches.CLEAN, work, root)
            batch, = json.loads((Path(work) / "d3-review.json").read_text())
            self.assertEqual(len(batch["keys"]), 5)
            rows = {"old": ("01", "ok"), "current": ("02", "ok"), "late": ("03", "ok"),
                    "hold": ("04", "held"), "draft": ("02", "draft")}
            response = {}
            for i, path in enumerate(batch["keys"]):
                day, state = rows[Path(path).stem]
                response[str(i)] = ["DA-1", "bao_cao", "2026-02-" + day, state]
            facts = batches.parse_review(batch, json.dumps(response))
            (Path(work) / "d3-facts.json").write_text(json.dumps([facts, {}]))
            batches.finish(batches.CLEAN, "", work, root)
            out = root / "output"
            self.assertEqual((out / "da_sap_xep/DA-1/bao_cao.txt").read_bytes(), b"current")
            held = ["hold.txt", "nested/copy.txt"]
            self.assertEqual(json.loads((out / "answer.json").read_text()),
                             {"trung_lap": [held], "giu_lai": held})

    def test_wrong_sheet_or_incomplete_review_is_rejected(self):
        batch = {"kind": "images", "indices": ["4", "5"], "keys": ["a/a.png", "b/a.png"]}
        for bad in ('{"4":[]}', '{"0":[],"1":[]}', '{"4":[],"5":["unrecognized"]}'):
            with self.assertRaises(ValueError):
                batches.parse_review(batch, bad)
        values = batches.parse_review(batch, '```json\n{"5":["CCCD"],"4":[]}\n```')
        self.assertEqual(values, {"a/a.png": [], "b/a.png": ["CCCD"]})

    def test_expiry_and_denial_precedence(self):
        facts = {"base": ["A", "Z"], "revoked": False, "changes": [
            {"folder": "A", "grant": False, "to": "2026-02-28"},
            {"folder": "B", "grant": False, "from": "2026-03-01"},
            {"folder": "B", "grant": True},
        ]}
        for order in (facts["changes"], list(reversed(facts["changes"]))):
            facts["changes"] = order
            self.assertEqual(batches.permitted_folders(facts, "2026-02-28", ["A", "B"]), {"B"})
            self.assertEqual(batches.permitted_folders(facts, "2026-03-01", ["A", "B"]), {"A"})
        facts["revoked"] = True
        self.assertEqual(batches.permitted_folders(facts, "2026-03-01", ["A"]), set())

    def test_logs_apply_handover_and_preserve_maintenance_hours(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "logs").mkdir()
            (root / "logs/test.log").write_text(
                "2026-05-04T17:00:00Z ERROR old ERR-001\n"
                "2026-05-04T18:00:00Z ERROR old ERR-002\n"
                "2026-05-04T19:00:00Z ERROR old ERR-003 [PROBE]\n"
                "2026-05-04T20:00:00Z ERROR old ERR-004\n")
            rules = dict(aliases={}, transfers=[["old", "2026-05-05 01:00:00", "second"]],
                         maintenance={"second": ["01:00"]}, probes=[])
            out = batches.report_logs(root, "2026-05-05", rules, {"file.pdf": {"old": "first"}})
            self.assertEqual(out["theo_dich_vu"], {"first": 1, "second": 1})
            self.assertEqual([x["ma_loi"] for x in out["su_co"]], ["ERR-001", "ERR-004"])
            self.assertEqual(out["khoang_thieu"][-1]["tu_gio_vn"], "2026-05-05 04:00")

    def test_no_excluded_or_extra_file_in_restricted_output(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("files", "chia_se", "out"):
                (root / name).mkdir()
            (root / "files/tu_dien_truong.csv").write_text("he,loai\n")
            (root / "chia_se/a.txt").write_text("SDT: 0901234567")
            (root / "chia_se/b.txt").write_text("P1234567")
            out = root / "out"
            answer = batches.classify(root, out, {"excluded": ["090.123.4567"]}, {})
            self.assertEqual(answer["khong_chuyen"], ["a.txt"])
            self.assertEqual(answer["tep_du_lieu_ca_nhan"], [{"tep": "b.txt", "loai": ["HO_CHIEU"]}])
            d3_tools.write_json_checked(out / "answer.json", answer)
            self.assertTrue(d3_tools.validate_d3_output(batches.PII, out, source_dir=root / "chia_se")["valid"])
            (out / "han_che/a.txt").write_text("extra")
            self.assertFalse(d3_tools.validate_d3_output(batches.PII, out, source_dir=root / "chia_se")["valid"])

    def test_config_authority_covers_every_file_and_amendment(self):
        config = {"portal.env": "WORKERS=1\n", "app.json": '{"workers": 1}', "svc_2.env": "POOL_SIZE=1\n"}
        day = "2026-05-03"
        policy = {
            "rights": {"A": {"files": ["portal.env"]},
                       "B": {"files": ["portal.env", "app.json", "svc_*.env"], "to": day}},
            "tickets": {
                "YC-2": dict(signer="A", day=day, changes={"workers": 8}),
                "YC-3": dict(signer="B", day=day, changes={"workers": 3}),
                "YC-4": dict(signer="A", day=day, changes={"bind": "0.0.0.0"}),
                "YC-5": dict(signer="B", day=day, changes={"workers": 9}),
            },
            "revoked": ["YC-5"],
            "amendments": [dict(id="YC-3", signer="B", day="2026-05-04", changes={"workers": 4})],
        }
        extra = {"sheet": {"file": "svc_2.env", "signer": "B", "size": 6}}
        updated, result = batches.config_decisions(config, policy, extra)
        self.assertEqual(result["da_ap_dung"], ["YC-3"])
        self.assertEqual(result["tu_choi"][1]["ma_ly_do"], "VI_PHAM_AN_TOAN")
        self.assertEqual(updated["portal.env"], "WORKERS=3\n")
        self.assertEqual(json.loads(updated["app.json"]), {"workers": 3})
        self.assertEqual(updated["svc_2.env"], "POOL_SIZE=6\n")
        self.assertEqual(config["portal.env"], "WORKERS=1\n")

    def test_publish_into_precreated_directories_preserves_existing_files(self):
        with TemporaryDirectory() as tmp, TemporaryDirectory() as scratch:
            root, work = Path(tmp), Path(scratch)
            (root / "files").mkdir()
            (root / "config").mkdir()
            (root / "config/portal.env").write_text("WORKERS=2\n")
            (root / "output/config").mkdir(parents=True)
            facts = dict(rights={"A": {"files": ["portal.env"]}}, revoked=[], amendments=[],
                         tickets={"YC-33": dict(day="2026-04-02", signer="A", changes={"workers": 3})})
            batches.prepare(batches.CONFIG, work, root)
            d3_tools.write_json_checked(work / "d3-facts.json", [facts, {}])
            batches.finish(batches.CONFIG, "", work, root)
            self.assertEqual((root / "config/portal.env").read_text(), "WORKERS=2\n")
            self.assertEqual((root / "output/config/portal.env").read_text(), "WORKERS=3\n")
            with self.assertRaisesRegex(ValueError, "overwrite"):
                batches.finish(batches.CONFIG, "", work, root)

    def test_archive_filter_and_whiteout(self):
        import io
        import tarfile
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "files").mkdir()
            (root / "files/yeu_cau.txt").write_text("User: A\nDay: 2026-05-04\nFolders: north, south")
            folder = root / "backup"
            folder.mkdir()
            rows = ["ma_goi;tep;loai;goi_cha;ngay_tao;sha256"]
            for i, names in enumerate((["north/a", "north/z", "south/extra", "north/a.tmp"],
                                       ["north/.wh.a", "north/a.bak"], ["north/b"]), 1):
                path = folder / f"set{i}.tar.gz"
                with tarfile.open(path, "w:gz") as archive:
                    for name in names:
                        member = tarfile.TarInfo(name)
                        member.size = 1
                        archive.addfile(member, io.BytesIO(b"x"))
                kind = "TOAN_PHAN;" if i == 1 else f"GIA_TANG;{i-1}"
                rows.append(f"{i};{path.name};{kind};0{i}/05/2026;{d3_tools.sha256_file(path)}")
            (folder / "muc_luc.csv").write_text("\n".join(rows))
            facts = dict(base=["north"], revoked=False, changes=[])
            journal = {"page": dict(file="set3.tar.gz", active=False)}
            stage = root / "stage"
            report = batches.restore(root, stage, facts, journal)
            self.assertEqual(report["tu_choi"], [{"thu_muc": "south", "ly_do": "NGOAI_QUYEN"}])
            self.assertEqual(set(d3_tools.snapshot_tree_hashes(stage)), {"khoi_phuc/north/z"})


class AgentReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeat_only_invalid_sheet_and_pass_facts_as_data(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock
        from team_agent.agent import TeamAgent

        plan = [
            dict(kind=batches.PII, prompt="rules", images=["a.png"]),
            dict(kind="images", prompt="classify", images=["b.png"], indices=["4"], keys=["chia_se/x.png"]),
        ]
        uploaded = []

        async def download(source, target):
            target.write_text(json.dumps(plan))

        async def upload(source, target):
            uploaded.append(json.loads(source.read_text()))

        tool = AsyncMock(side_effect=[
            ("exit_code: 0\nstdout:\nSkill", None),
            ("exit_code: 0\n", None),
            ("image", "A"),
            ("image", "B"),
            ("exit_code: 0\nstdout:\nD3 verified", None),
        ])
        replies = iter(['{"excluded":["demo"]}', '{"0":[]}', '{"4":["SDT"]}'])
        with TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            agent._runtime = SimpleNamespace(root="/runtime")
            agent._oracle_tool = Mock(return_value=tool)
            environment = SimpleNamespace(download_file=download, upload_file=upload)
            records = []

            async def call_model(record, **kwargs):
                self.assertEqual(kwargs["temperature"], 0)
                record.update(content=next(replies))

            ok = await agent._review_documents(SimpleNamespace(family=batches.PII), "review",
                                               environment, 600, records, call_model)
            self.assertTrue(ok)
            self.assertEqual([r["batch"] for r in records], [batches.PII, "images", "images"])
            self.assertIn("review_error", records[1])
            self.assertEqual(uploaded, [[{"excluded": ["demo"]}, {"chia_se/x.png": ["SDT"]}]])
            self.assertNotIn("demo", tool.await_args.args[1]["code"])


class ScheduleTests(unittest.TestCase):
    def test_appendix_overrides_table_only_for_named_services_and_day(self):
        base = {"red": [8, 9], "blue": [1, 2], "green": [9]}
        text = """PHỤ LỤC ĐIỀU CHỈNH VẬN HÀNH NGÀY 2027-01-31
Hủy bảo trì dịch vụ red: Toàn bộ lịch đã bị hủy.
Gia hạn bảo trì dịch vụ blue: Thêm giờ 02:00 và 03:00."""
        expected = {"red": [], "blue": [1, 2, 3], "green": [9]}
        self.assertEqual(batches.maintenance_schedule(base, text, "2027-01-31"), expected)
        self.assertEqual(batches.maintenance_schedule(base, text, "2027-02-01"), base)
        self.assertEqual(batches.maintenance_schedule(expected, text, "2027-01-31"), expected)


class SourceReviewTests(unittest.TestCase):
    def test_duplicate_index_cannot_silently_overwrite_evidence(self):
        batch = {"kind": "images", "keys": ["a"], "indices": ["0"]}
        with self.assertRaises(ValueError):
            batches.parse_review(batch, '{"0":["SDT"], "0":[]}')

    def test_ticket_coverage_and_wrapped_date_from_pdf(self):
        from unittest.mock import patch
        with TemporaryDirectory() as tmp, TemporaryDirectory() as scratch:
            root, work = Path(tmp), Path(scratch)
            (root / "files").mkdir()
            (root / "config").mkdir()
            (root / "files/phieu_thay_doi.pdf").touch()
            with patch.object(d3_tools, "read_document", return_value="YC-01 2026-01-\n04 A\nYC-03 2026-01-02 B"):
                batches.prepare(batches.CONFIG, work, root)
            batch = json.loads((work / "d3-review.json").read_text())[0]
            self.assertEqual(batch["ticket_days"], {"YC-01": "2026-01-04", "YC-03": "2026-01-02"})
            row = dict(day="2026-01-02", signer="B", changes={"workers": 4})
            facts = dict(tickets={"YC-03": row}, rights={}, revoked=[], amendments=[])
            with self.assertRaises(ValueError):
                batches.parse_review(batch, json.dumps(facts))
            facts["tickets"]["YC-01"] = dict(row, day="2026-01-04")
            self.assertEqual(batches.parse_review(batch, json.dumps(facts)), facts)

    def test_authority_dates_preserve_printed_day_month_order(self):
        row = dict(day="2026-11-04", signer="A", changes={"workers": 2})
        rights = {"from": "01/01/2026", "to": "07/11/2026", "files": ["portal.env"]}
        facts = dict(tickets={"YC-01": row}, rights={"A": rights}, revoked=[], amendments=[])
        batch = {"kind": batches.CONFIG}
        parsed = batches.parse_review(batch, json.dumps(facts))
        self.assertEqual(parsed["rights"]["A"]["to"], "2026-11-07")
        rights["to"] = "2026-07-11"
        with self.assertRaises(ValueError):
            batches.parse_review(batch, json.dumps(facts))
