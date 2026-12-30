"""Offline checks for D1 contracts, parsed inputs and safe ERP retries."""
import base64
import json
import re
from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from team_agent import d1_resolvers as r, d1_tools as t

STOCK = "d1.dieu-chinh-ton-kho"
DELIVERY = "d1.nhap-kho-theo-giao-hang"
PRICE = "d1.cap-nhat-gia-hang-loat"
FULL = '{"dieu_chinh":[],"loai_khoi_bien_ban":[],"tong_gia_tri_chenh_lech":0}'


class ResolverFirstTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = self.root / "plan.json"
        self.output = self.root / "answer.json"
        self.files = self.root / "files"
        self.files.mkdir()
        self.stock = {"S-01": dict(sku="S-01", quantity=55, category="Rời", unit_cost=129)}
        self.snap = dict(inventory=self.stock, count_ref="BB-5", warehouse="WH", cutoff_date="2026-09-01",
                         skin="/", base_url="http://shop/", policy_digest="Rời 0%", answer_keys=t.answer_keys(STOCK, FULL))

    def test_all_public_instruction_contracts(self):
        paths = sorted((Path(__file__).resolve().parents[2] / "tasks/public").glob("d1.*/instruction.md"))
        self.assertEqual(len(paths), 17)
        for path in paths:
            text = path.read_text()
            family = path.parent.name.rsplit(".", 1)[0]
            keys = t.answer_keys(family, text)
            self.assertTrue(keys)
            for key in keys:
                self.assertIn(f'"{key}"', text)
            if family == STOCK:
                self.assertEqual(len(keys), 3 if '"loai_khoi_bien_ban"' in text else 1)
            if family == DELIVERY:
                self.assertEqual(len(keys), 3 if '"tong_gia_tri_nhap"' in text else 2)
            block = re.findall(r"```json\s*(.*?)```", text, re.S)[-1]
            example = json.loads(re.sub(r'"[^"\n]*"|<[^>]+>',
                                         lambda m: m[0] if m[0][0] == '"' else "1", block))
            if family == PRICE and example["da_doi_gia_ban"] and example["giu_gia_ban"]:
                example["da_doi_gia_ban"][0] = "SP-1"
                example["giu_gia_ban"][0]["ma_hang"] = "SP-2"
            if family == DELIVERY and example["tu_choi"]:
                example["tu_choi"][0]["phieu_giao"] = "OTHER-PG"
            if family == "d1.duyet-phieu-chi-gui":
                example = dict(da_duyet=["PC-1"], tu_choi={"PC-2": "X"}, tong_tien_duyet=150)
            self.assertEqual(set(example), set(keys), path)
            self.assertTrue(t.validate_d1_answer(family, example, instruction=text)["valid"], path)
            invalid = deepcopy(example)
            for key, value in invalid.items():
                if isinstance(value, int):
                    invalid[key] = True
                elif isinstance(value, list) and value and isinstance(value[0], dict):
                    value[0]["bad_extra_field"] = 123
                elif isinstance(value, list):
                    invalid[key] = [True]
                else:
                    invalid[key] = []
            self.assertFalse(t.validate_d1_answer(family, invalid, instruction=text)["valid"], path)

    def test_original_schema_wins_over_truncated_summary(self):
        data = dict(dieu_chinh=[], loai_khoi_bien_ban=[], tong_gia_tri_chenh_lech=-9)
        with patch.dict(os.environ, TEAM_D1_INSTRUCTION=base64.urlsafe_b64encode(FULL.encode()).decode()):
            self.assertTrue(t.validate_d1_answer(STOCK, data, instruction="kiểm kê")["valid"])
            self.assertFalse(t.validate_d1_answer(STOCK, {"dieu_chinh": []})["valid"])
        self.assertTrue(t.validate_d1_answer(STOCK, data, instruction="kiểm kê")["valid"])
        self.assertFalse(t.validate_d1_answer(STOCK, data, instruction='{"dieu_chinh":[]}')["valid"])
        data["loai_khoi_bien_ban"] = [dict(dong=2, ma_ly_do="X")] * 2
        self.assertFalse(t.validate_d1_answer(STOCK, data)["valid"])
        self.output.write_text("null")
        self.assertFalse(t.validate_d1_output(STOCK, self.output)["valid"])

    def test_split_skus_wrapping_package_sizes_and_notes(self):
        for qty in (0, 13, 564):
            doc = f"""STT Mã hàng
1 S- 01 Bột hộp 900 g hộp {qty}
2 A B-4 Sữa tắm 500 ml
chai 25 hàng giữ hộ
3 S-
01 Dầu 1,6 lít can 1.172
Trưởng ban kiểm kê"""
            parsed = r.parse_stocktake_pdf(doc, {"S-01": {}, "AB-4": {}})
            self.assertTrue(parsed["complete"], parsed)
            self.assertEqual(parsed["rows"], [[1, "S-01", qty, ""], [2, "AB-4", 25, "hàng giữ hộ"],
                                               [3, "S-01", 1172, ""]])

    def test_missing_duplicate_unknown_and_uncertain_rows(self):
        parsed = r.parse_stocktake_pdf("1 S-01 kg 4\n3 X kg 10\n4 S-01 kg 2\n4 S-01 kg 3\n5 S-01 kg ?",
                                       self.stock, expected_count=6)
        self.assertEqual([x["stt"] for x in parsed["review"]], [2, 3, 4, 5, 6])
        self.snap.update(stocktake_pdf_rows=parsed["rows"], review=parsed["review"])
        self.assertFalse(r.resolve_stocktake(self.snap, None, {}, plan_path=self.plan)["ok"])
        params = {"review_rows": [[n, "S-01", 10, ""] for n in range(2, 7)]}
        dry = r.resolve_stocktake(self.snap, None, params, plan_path=self.plan)
        self.assertEqual(dry["answer"]["tong_gia_tri_chenh_lech"], -129)

    def test_cached_snapshot_and_refresh(self):
        folder = self.files / "bien_ban_kiem_ke"
        folder.mkdir()
        pdf = folder / "doc.pdf"
        pdf.write_bytes(b"test")
        path = self.root / "snapshot.json"
        args = dict(warehouse="WH", count_ref="BB", cutoff_date="2026-09-01", instruction=FULL,
                    snapshot_path=path, work_dir=self.root, files_dir=self.files)
        with patch.object(t, "erp_client") as client, patch.object(r, "_resolve_live_skin", return_value="/"), \
             patch.object(r, "_fetch_inventory", return_value=(self.stock, 3)), \
             patch.object(r, "_fetch_stock_ledger", return_value=({}, {}, [], 1)), \
             patch.object(t, "read_pdf_text", return_value={"text": "1 S- 01 Gạo kg 16"}):
            info = r.discover_web_task(STOCK, "http://shop/", **args)
            self.assertEqual(r.discover_web_task(STOCK, "http://shop/", **args), info)
            self.assertEqual(client.call_count, 1)
            summary = r.snapshot_summary(path)
            self.assertTrue(summary["completeness"]["documents"])
            self.assertEqual(summary["counts"]["inventory_pages"], 3)
            self.assertIn("quantity", summary["schema"]["inventory"])
            self.assertEqual(r.load_snapshot(path)["inventory"], self.stock)
            self.assertNotIn("S-01", r.format_discovery_summary(info))
            pdf.write_bytes(b"changed")
            r.discover_web_task(STOCK, "http://shop/", **args)
            self.assertEqual(client.call_count, 2)

    def test_commit_rejects_before_connect(self):
        r.resolve_stocktake(self.snap, [[1, "S-01", 50]], {}, plan_path=self.plan)
        with patch.object(t, "erp_client") as client:
            for field in ("dieu_chinh", "tong_gia_tri_chenh_lech"):
                plan = r.load_snapshot(self.plan)
                plan["answer"][field] = [] if field == "dieu_chinh" else True
                with self.assertRaises(ValueError):
                    r.commit_and_verify_web_task(plan, files_dir=self.files)
            self.files.joinpath("changed").write_text("x")
            with self.assertRaises(ValueError):
                r.commit_and_verify_web_task(self.plan, files_dir=self.files)
            client.assert_not_called()

    def test_output_failure_and_repeated_commit(self):
        r.resolve_stocktake(self.snap, [[1, "S-01", 50]], {}, plan_path=self.plan)
        live, ledger = deepcopy(self.stock), {}
        calls = []

        def post(path, data):
            calls.append(path)
            ledger[data["sku"]] = int(data["quantity"])
            live[data["sku"]]["quantity"] += int(data["quantity"])

        def commit(**kw):
            return r.commit_and_verify_web_task(self.plan, files_dir=self.files, answer_path=self.output, **kw)

        with patch.object(t, "erp_client") as client, patch.object(r, "_fetch_inventory", return_value=(live, 1)), \
             patch.object(r, "_fetch_stock_ledger", return_value=({}, ledger, [], 1)):
            client.return_value.__enter__.side_effect = lambda: MagicMock(post_json=post)
            with self.assertRaisesRegex(RuntimeError, "Recovery stopped"):
                commit(verify_only=True)
            with patch.object(t, "validate_d1_output", return_value={"valid": False, "errors": ["disk"]}):
                with self.assertRaisesRegex(RuntimeError, "verify_only=True"):
                    commit()
            self.output.write_text("null")
            self.assertEqual(commit(verify_only=True)["verify"]["writes"], 0)
            self.assertEqual(commit()["verify"]["writes"], 0)
            self.assertEqual(len(calls), 1)
            self.assertEqual(r.load_snapshot(self.output)["tong_gia_tri_chenh_lech"], -645)
            ledger.clear()
            with self.assertRaisesRegex(RuntimeError, "drift"):
                commit()
            self.assertEqual(len(calls), 1)

    def test_delivery_retry_multiple_receipts_same_order(self):
        order = dict(id="DMH-33", vendor="V", tax="01", warehouse="W", status="Chờ giao",
                     receipts=[], lines={"X": dict(ordered=12, received=0, unit_price=7)})
        snap = dict(skin="/", base_url="http://shop/", orders={"DMH-33": order},
                    answer_keys=t.answer_keys(DELIVERY, "tong_gia_tri_nhap"))
        notes = [dict(ref=f"P-{n}", vendor="V", tax="01", final=False, lines=[["DMH-33", "X", n, 0]])
                 for n in (2, 4)]
        dry = r.resolve_delivery_notes(snap, notes, {"discrepancy_codes": ["GIAO_THIEU"]}, plan_path=self.plan)
        self.assertEqual(dry["answer"]["tong_gia_tri_nhap"], 42)
        order.update(receipts=["P-2", "P-4"])
        order["lines"]["X"]["received"] = 6
        with patch.object(t, "erp_client"), patch.object(r, "_read_single_order", return_value=order), \
             patch.object(r, "_submit_po_action") as post:
            out = r.commit_and_verify_web_task(self.plan, files_dir=self.files, answer_path=self.output)
            self.assertEqual(out["verify"]["writes"], 0)
            post.assert_not_called()

    def test_png_stocktake_checks_actual_grid_and_row_source(self):
        from PIL import Image, ImageDraw

        path = self.root / "stock.png"
        image = Image.new("L", (520, 420), 255)
        draw = ImageDraw.Draw(image)
        for row in range(5):
            draw.line((30, 95 + 40 * row, 490, 95 + 40 * row), fill=40, width=2)
        image.save(path)
        self.assertEqual(r._count_image_table_rows(path), 3)
        self.snap.update(stocktake_sources=[path.name], stocktake_image_counts={path.name: 3})
        rows = [dict(source=path.name, stt=n, sku="S-01", qty=15) for n in (1, 2, 3)]
        self.assertTrue(r.resolve_stocktake(self.snap, rows, {}, plan_path=self.plan)["ok"])
        self.assertFalse(r.resolve_stocktake(self.snap, rows[:-1], {"expected_count": 2}, plan_path=self.plan)["ok"])
        rows[1]["source"] = "missing.png"
        self.assertFalse(r.resolve_stocktake(self.snap, rows, {}, plan_path=self.plan)["ok"])
        rows[1].update(source=path.name, stt=1)
        self.assertFalse(r.resolve_stocktake(self.snap, rows, {}, plan_path=self.plan)["ok"])

    def test_missing_loss_rate_and_explicit_zero(self):
        row = [[1, "S-01", 54]]
        self.snap["policy_digest"] = ""
        bad = r.resolve_stocktake(self.snap, row, {}, plan_path=self.plan)
        self.assertFalse(bad["ok"])
        self.assertIn("Missing loss rate", bad["errors"][0])
        self.assertFalse(self.plan.exists())
        zero = r.resolve_stocktake(self.snap, row, {"loss_rates": {"Rời": 0}}, plan_path=self.plan)
        self.assertEqual(zero["answer"]["dieu_chinh"][0]["phan_loai"], "CHO_XU_LY")
        self.snap["policy_digest"] = "Nhóm hàng Định mức hao hụt\nRời 2%\nMức hao hụt cho phép"
        auto = r.resolve_stocktake(self.snap, row, {}, plan_path=self.plan)
        self.assertEqual(auto["answer"]["dieu_chinh"][0]["phan_loai"], "TRONG_DINH_MUC")
        self.assertFalse(r.resolve_stocktake(self.snap, row, {"loss_rates": {"Rời": 0}}, plan_path=self.plan)["ok"])

    def test_delivery_checks_snapshot_instruction_sources_and_policy_before_writes(self):
        policy = ("2. Kiểm tra phiếu giao. Đơn mua đã hủy hoặc đã đóng: DON_MUA_KHONG_HOP_LE.\n"
                  "3. Kho nhập.\nGIAO_THIEU: Thiếu.\nHONG: Hỏng.\n"
                  "Đóng đơn mua nếu giao lần cuối và còn thiếu.")
        order = dict(vendor="NCC ERP", tax="01230", warehouse="W", status="Chờ giao", receipts=[],
                     lines={"X": dict(ordered=12, received=0, unit_price=10)})
        sources = {name: {"row_count": 1} for name in ("1.png", "2.png", "3.png")}
        snap = dict(skin="/", base_url="http://shop/", orders={"DMH-1": order}, counts={"delivery_files": 3},
                    delivery_sources=sources, instruction="Công ty nhận 3 phiếu giao hàng. tong_gia_tri_nhap",
                    policy_digest=policy)
        notes = [dict(source=name, ref=f"PG-{n}", vendor="NCC ảnh", tax="01231", final=n == 3,
                      lines=[["DMH-1", "X", 3, 1]]) for n, name in enumerate(sources, 1)]
        resolve = lambda data, params=None: r.resolve_delivery_notes(snap, data, params or {}, plan_path=self.plan)
        wrong_file = deepcopy(notes)
        wrong_file[2]["source"] = "2.png"
        duplicate = deepcopy(notes)
        duplicate[2]["ref"] = notes[0]["ref"].lower()
        bad_damage = deepcopy(notes)
        bad_damage[0]["lines"][0][3] = 4
        with patch.object(r, "fetch_purchase_orders") as fetch:
            for data in (notes[:1], wrong_file, duplicate, bad_damage):
                self.assertFalse(resolve(data)["ok"])
                self.assertFalse(self.plan.exists())
            self.assertFalse(resolve(notes, {"expected_count": 2})["ok"])
            fetch.assert_not_called()
        accepted = resolve(notes)
        self.assertTrue(accepted["ok"], accepted)
        self.assertEqual(accepted["answer"]["tong_gia_tri_nhap"], 60)
        self.assertTrue(r.load_snapshot(self.plan)["operations"][-1]["close"])
        snap["policy_digest"] = policy.replace("3. Kho nhập.", "2. Nhà cung cấp khác: SAI_NCC.\n3. Kho nhập.")
        rejected = resolve(notes)
        self.assertTrue(rejected["ok"], rejected)
        self.assertEqual({item["ma_ly_do"] for item in rejected["answer"]["tu_choi"]}, {"SAI_NCC"})
        self.assertFalse(resolve(notes, {"check_supplier_mismatch": False})["ok"])
        snap["policy_digest"] = ""
        self.assertIn("supplier/MST", resolve(notes)["errors"][0])

    def test_delivery_merged_order_and_unit_price_readback(self):
        order = dict(vendor="V", tax="01230", warehouse="W", status="Chờ giao", receipts=[],
                     lines={"X": dict(ordered=5, received=0, unit_price=10)})
        other = deepcopy(order)
        other.update(warehouse="W2")
        other["lines"]["X"]["unit_price"] = 20
        snap = dict(skin="/", base_url="http://shop/", orders={"DMH-1": order, "DMH-2": other},
                    answer_keys=t.answer_keys(DELIVERY, "tong_gia_tri_nhap"))
        note = dict(ref="P-1", vendor="V", tax="01230", final=False,
                    lines=[["DMH-1", "X", 5, 0], ["DMH-2", "X", 5, 0]])
        dry = r.resolve_delivery_notes(snap, [note], {}, plan_path=self.plan)
        self.assertEqual(dry["answer"]["tong_gia_tri_nhap"], 150)
        self.assertEqual([op["warehouse"] for op in r.load_snapshot(self.plan)["operations"]], ["W", "W2"])
        other["lines"]["X"]["unit_price"] = 25
        with patch.object(t, "erp_client"), patch.object(r, "_read_single_order", side_effect=[order, other]), \
             patch.object(r, "_submit_po_action") as submit:
            with self.assertRaisesRegex(RuntimeError, "unit price changed"):
                r.commit_and_verify_web_task(self.plan, files_dir=self.files, answer_path=self.output)
            submit.assert_not_called()

    def test_table_and_voucher_inputs(self):
        from openpyxl import Workbook
        csv = self.root / "a.csv"
        csv.write_text("Mã hàng;Số lượng\n 001 ;17")
        self.assertEqual(t.read_table_records(csv, delimiter=";"), [{"ma_hang": "001", "so_luong": "17"}])
        book = Workbook()
        book.active.append(["Mã hàng", "Số lượng"])
        book.active.append(["001", 17])
        book.save(self.root / "a.xlsx")
        self.assertEqual(t.read_table_records(self.root / "a.xlsx")[0]["so_luong"], 17)
        self.assertEqual(t.voucher_report({"PC-1": "5.500", "PC-2": 900}, {})["tong_tien_duyet"], 6400)
        with self.assertRaises(ValueError):
            t.voucher_report({"PC-1": 100}, {"PC-1": "X"})

    def test_approved_table_no_manual_copy(self):
        rows = r._approved_table("| SP42 | A | 1.500 | 2.200 |")
        snap = dict(skin="/", base_url="http://shop/", price_items=rows,
                    catalog={"SP42": dict(sku="SP42", cost=900, price=1200)})
        res = r.resolve_price_updates(snap, None, {"mode": "approved_table"}, plan_path=self.plan)
        self.assertTrue(res["ok"])
        self.assertEqual(r.load_snapshot(self.plan)["targets"]["SP42"]["price"], 2200)

    def test_ambiguous_note_and_joined_rows_are_not_counted(self):
        for line in ("1 S-01 kg 34 hàng giữ hộ lô 2", "1 S-01 kg 34 2 S-01 kg 11"):
            parsed = r.parse_stocktake_pdf(line, self.stock)
            self.assertFalse(parsed["complete"])
            self.assertFalse(parsed["rows"])

    def test_partial_commit_only_posts_missing_sku(self):
        self.stock["S-02"] = dict(sku="S-02", quantity=16, category="G", unit_cost=120)
        r.resolve_stocktake(self.snap, [[1, "S-01", 53], [2, "S-02", 19]], {}, plan_path=self.plan)
        live, ledger = deepcopy(self.stock), {"S-01": -2}
        live["S-01"]["quantity"] -= 2

        def submit(path, data):
            self.assertEqual(data["sku"], "S-02")
            ledger["S-02"] = int(data["quantity"])
            live["S-02"]["quantity"] += ledger["S-02"]

        with patch.object(t, "erp_client") as client, patch.object(r, "_fetch_inventory", return_value=(live, 1)), \
             patch.object(r, "_fetch_stock_ledger", return_value=({}, ledger, [], 1)):
            client.return_value.__enter__.return_value.post_json.side_effect = submit
            out = r.commit_and_verify_web_task(self.plan, files_dir=self.files, answer_path=self.output)
            self.assertEqual(out["verify"]["writes"], 1)
            self.assertEqual(ledger, {"S-01": -2, "S-02": 3})
