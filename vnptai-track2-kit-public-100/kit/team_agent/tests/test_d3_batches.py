import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from team_agent import d3_batches as batches, d3_tools


class ReviewTests(unittest.TestCase):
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
