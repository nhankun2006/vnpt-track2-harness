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
