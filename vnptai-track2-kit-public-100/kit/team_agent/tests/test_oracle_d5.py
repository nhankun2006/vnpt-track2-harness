import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from team_agent import oracle_d5, oracle_doi_chieu_ba_ben as match


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_image_never_applies(self):
        tool = AsyncMock(side_effect=[(oracle_d5.SUCCESS + '["PO-X"]', None), ("missing", None)])
        runtime = SimpleNamespace(root="/tmp/work", libraries=match.LIBS)
        result = await oracle_d5.run(match, " ".join(match.MARKERS), runtime, tool, AsyncMock())
        self.assertFalse(result)
        self.assertEqual(tool.await_count, 2)

    async def test_failed_write_is_not_retried(self):
        tool = AsyncMock(side_effect=[(oracle_d5.SUCCESS + '["PO-X"]', None),
                                      ("ok", "data:image/png;base64,AA=="), ("exit_code: 1", None)])
        vision = AsyncMock(side_effect=['{"rows":[]}', '{"rows":[{"qty":2,"mst":"01","sku":"A","price":3,"total":6}]}'])
        runtime = SimpleNamespace(root="/tmp/work", libraries=match.LIBS)
        with self.assertRaises(RuntimeError):
            await oracle_d5.run(match, " ".join(match.MARKERS), runtime, tool, vision)
        self.assertEqual(tool.await_count, 3)
        self.assertEqual(vision.await_count, 2)

    async def test_policy_separated_and_partial_order_split_before_write(self):
        tool = AsyncMock(side_effect=[
            (oracle_d5.SUCCESS + '["Quy chế","PO-X","PO-Y"]', None),
            ("ok", "p"), ("ok", "a"), ("ok", "b"),
            (oracle_d5.SUCCESS + "D5 verified", None),
        ])
        vision = AsyncMock(side_effect=[
            '{"rows":[{"priority":["SAI_MST","TRUNG_HOA_DON","NHAP_THIEU","LECH_DON_GIA"]}]}',
            '{"rows":[{"priority":[]},{"qty":1}]}',
            '{"rows":[{"qty":1,"mst":"01","sku":"X","price":2,"total":2}]}',
            '{"rows":[{"qty":2,"mst":"02","sku":"Y","price":3,"total":6}]}',
        ])
        runtime = SimpleNamespace(root="/tmp/work", libraries=match.LIBS)
        self.assertTrue(await oracle_d5.run(match, " ".join(match.MARKERS), runtime, tool, vision))
        self.assertEqual(vision.await_count, 4)
        code = tool.await_args.args[1]["code"]
        self.assertLess(code.index("'01'"), code.index("'02'"))

    async def test_missing_quantity_prevents_write(self):
        tool = AsyncMock(side_effect=[(oracle_d5.SUCCESS + '["PO-X"]', None), ("ok", "a")])
        vision = AsyncMock(return_value='{"rows":[{"mst":"01","sku":"X","price":2,"total":2}]}')
        runtime = SimpleNamespace(root="/tmp/work", libraries=match.LIBS)
        self.assertFalse(await oracle_d5.run(match, " ".join(match.MARKERS), runtime, tool, vision))
        self.assertEqual(tool.await_count, 2)
        self.assertEqual(vision.await_count, 2)

    async def test_tender_wrapper_matching_filename(self):
        vision = AsyncMock(return_value='{"rows":[{"file_name":"a.pdf","data":{"code":null}}]}')
        module = oracle_d5.oracle_ho_so_du_thau
        self.assertEqual(await oracle_d5.read_batch(module, [("a.pdf", "a")], vision), [{"code": None}])
        self.assertIsNone(await oracle_d5.read_batch(module, [("b.pdf", "b")], vision))
        self.assertEqual(str(module.document_date("08/04/2026")), "2026-04-08")

    def test_warranty_policy_requires_evidence(self):
        warranty = oracle_d5.oracle_tra_cuu_bao_hanh
        text = ("Ngày trả của lần DOI_MOI gần nhất. Chỉ cộng số ngày hợp nhất. "
                "Không gia hạn (lỗi người dùng) không được cộng.")
        self.assertEqual(warranty.policy_rules(text), dict(reset=True, merge=True, exclude=True))
        with self.assertRaises(ValueError):
            warranty.policy_rules("Không gia hạn")

    async def test_single_policy_without_rows_keeps_solver_active(self):
        vision = AsyncMock(return_value='{"priority":["SAI_MST","TRUNG_HOA_DON","NHAP_THIEU","LECH_DON_GIA"]}')
        rows = await oracle_d5.read_batch(match, [("Quy chế", "image")], vision)
        self.assertEqual(rows[0]["priority"][0], "SAI_MST")
        self.assertEqual(vision.await_count, 1)
        self.assertIsNone(await oracle_d5.read_batch(match, [("PO-1", "image")], vision))
        self.assertEqual(vision.await_count, 3)

    async def test_b2b_separate_price_and_stock_and_unwrap_only_own_label(self):
        module = oracle_d5.oracle_don_hang_b2b
        label = "tl_gia_a.pdf"
        self.assertNotEqual(oracle_d5.schema(module, label), oracle_d5.schema(module, "tl_kho_a.pdf"))
        vision = AsyncMock(side_effect=[
            '{"rows":[{"groups":{"SKU":{"sell":true}}}]}',
            '{"rows":[{"tl_gia_a.pdf":{"sku":"A","dealer":1,"project":2}}]}',
        ])
        self.assertEqual((await oracle_d5.read_batch(module, [(label, "image")], vision))[0]["sku"], "A")
        self.assertEqual(vision.await_count, 2)

    async def test_b2b_group_pages_split_after_mismatched_batch(self):
        module = oracle_d5.oracle_don_hang_b2b
        vision = AsyncMock(side_effect=[
            '{"rows":[{"groups":{"KH-1":"Đại lý"}}]}',
            '{"rows":[{"groups":{"KH-1":"Đại lý"}}]}',
            '{"rows":[{"groups":{"KH-2":"Dự án"}}]}',
        ])
        rows = await oracle_d5.read_batch(
            module, [("tl_nhom_a.pdf", "a"), ("tl_nhom_b.pdf", "b")], vision)
        self.assertEqual(rows, [{"groups": {"KH-1": "Đại lý"}}, {"groups": {"KH-2": "Dự án"}}])

    def test_b2b_product_name_resolves_to_catalog_sku(self):
        module = oracle_d5.oracle_don_hang_b2b
        catalog = {"CHUOT-LG": {"name": "Chuột không dây Logitech M331"}}
        self.assertEqual(module.canonical(catalog, "Chuột không dây Logitech M331"), "CHUOT-LG")
        self.assertEqual(module.canonical(catalog, "CHUOT-LG"), "CHUOT-LG")
        with self.assertRaises(KeyError):
            module.canonical(catalog, "Không có trong bảng giá")

    def test_b2b_groups_reject_empty_or_unknown(self):
        module = oracle_d5.oracle_don_hang_b2b
        label = "tl_nhom_a.pdf"
        self.assertTrue(oracle_d5.valid_row(module, label, {"groups": {"KH-1": "Đại lý"}}))
        self.assertFalse(oracle_d5.valid_row(module, label, {"groups": {}}))
        self.assertFalse(oracle_d5.valid_row(module, label, {"groups": {"X": "Đại lý"}}))
        self.assertFalse(oracle_d5.valid_row(module, label, {"groups": {"KH-1": "VIP"}}))


class CheckedRowsTests(unittest.TestCase):
    def test_opposite_marks_in_one_column_only(self):
        from PIL import Image, ImageDraw
        from team_agent.d5_web import checked_pairs

        def render(kinds):
            image = Image.new("RGB", (120, 92), "white")
            draw = ImageDraw.Draw(image)
            for i, checked in enumerate(kinds):
                y = 4 + i * 31
                draw.rectangle((90, y, 105, y + 15), outline="black", width=2)
                if checked:
                    draw.line([(93, y + 8), (96, y + 11), (102, y + 4)], fill="black", width=2)
                else:
                    draw.line((94, y + 4, 101, y + 11), fill="black", width=2)
                    draw.line((94, y + 11, 101, y + 4), fill="black", width=2)
            return list(checked_pairs(image))

        self.assertEqual(render([True, False]), [(35, 16)])
        self.assertEqual(render([False, True]), [(4, 16)])
        self.assertEqual(render([False, False]), [])
        self.assertEqual(render([True]), [])
        self.assertEqual(render([True, False, True]), [])
