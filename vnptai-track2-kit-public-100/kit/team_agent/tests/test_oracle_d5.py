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
        vision = AsyncMock(side_effect=['{"rows":[]}', '{"rows":[{"qty":2}]}'])
        runtime = SimpleNamespace(root="/tmp/work", libraries=match.LIBS)
        with self.assertRaises(RuntimeError):
            await oracle_d5.run(match, " ".join(match.MARKERS), runtime, tool, vision)
        self.assertEqual(tool.await_count, 3)
        self.assertEqual(vision.await_count, 2)
