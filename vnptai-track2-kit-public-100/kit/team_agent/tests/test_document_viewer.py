import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

from team_agent import oracle_doi_chieu_nhap_kho as desktop
from team_agent.agent import TeamAgent, VIEWERS
from team_agent.document_viewer import stitch
from team_agent.oracle_routes import identify

PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"


class DesktopTests(unittest.TestCase):
    @unittest.skipUnless(PUBLIC.is_dir(), "public kit installed separately")
    def test_all_public_forms(self):
        checked = 0
        for family, module in VIEWERS.items():
            for path in PUBLIC.glob(f"{family}.*/instruction.md"):
                text = path.read_text()
                self.assertEqual(identify(text).family, family)
                self.assertTrue(module.recognize(" ".join(text.casefold().split())))
                checked += 1
        self.assertEqual(checked, 6)

    def test_stitch_scroll_overlap(self):
        original = Image.new("RGB", (30, 100))
        original.putdata([i // 30 for i in range(3000)])
        parts = [original.crop((0, start, 30, start + 50)) for start in (0, 25, 50)]
        self.assertEqual(stitch(parts).tobytes(), original.tobytes())

    def test_detect_toolbar_fields_and_button(self):
        for count, left in ((2, 810), (3, 900), (4, 1000)):
            pixels = bytearray(1280*800)
            top = 694 - (count - 1)*29
            toolbar = top - 62
            for y in range(toolbar - 14, toolbar + 15):
                pixels[y*1280+238] = 255
            for center in range(top, 695, 29):
                for y in range(center - 9, center + 10):
                    pixels[y*1280+1230] = 255
            start = 718*1280 + left
            pixels[start:start+107] = b"\xff"*107
            with patch.object(desktop, "_cmd", side_effect=["Xem chứng từ".encode(), bytes(pixels)]*2):
                self.assertEqual(desktop._layout(count, True), (toolbar, list(range(top, 695, 29)), left + 53))
                with self.assertRaises(ValueError):
                    desktop._layout(count + 1, True)


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_write_before_validation_and_no_fallback_after_save(self):
        text = """Xem chứng từ hợp đồng lao động DISPLAY=:99 1280x800 Lưu đáp án
        trường 'Mức lương thử việc' trường 'Tổng lương 12 tháng đầu'
        không gia hạn thử việc, không gồm phụ cấp"""
        with tempfile.TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            agent._runtime = SimpleNamespace(root=tmp, libraries=["PIL"], bundled=True)
            read = [("exit_code: 0\nstdout:\nViewer pages 2\n", None), ("", "a"), ("", "b")]
            agent._tool = AsyncMock(side_effect=read + read + [("exit_code: 1", None)])
            replies = iter(["{}", json.dumps(dict(months=2, trial=10, salary=20))])

            async def model(record, **kwargs):
                record["content"] = next(replies)

            async def attempt():
                return await agent._viewer(text, identify(text), None, time.monotonic()+60, [], model)

            self.assertFalse(await attempt())
            self.assertEqual(agent._tool.await_count, 3)
            with self.assertRaises(RuntimeError):
                await attempt()
            self.assertEqual(agent._tool.await_count, 7)
            self.assertIn("save(('10', '220'))", json.loads(agent._tool.await_args.args[1])["code"])
