import unittest
from unittest.mock import AsyncMock

from team_agent import d5_desktop, d5_screen
from team_agent.oracle_cap_nhat_thong_tin_khach import Review


class DesktopTest(unittest.IsolatedAsyncioTestCase):
    def test_stop_at_first_gap(self):
        class Image:
            size = (1280, 720)

            def getpixel(self, point):
                x, y = point
                if y in (237, 261, 333) and 13 <= x <= 50:
                    return (0, 0, 238)
                return (255, 255, 255)

        self.assertEqual(d5_screen.controls(Image()), ("plain", [[31, 231], [31, 255]]))
        self.assertEqual(d5_desktop.key("alt+Left"), {"type": "key", "keys": ["alt", "Left"]})

    async def test_repeated_screen_response_is_bounded(self):
        vision = AsyncMock(return_value='{"event":"open"}')
        session = d5_desktop.Session(None, vision, "")
        with self.assertRaisesRegex(ValueError, "Missing desktop evidence"):
            await session.read(d5_desktop.TICKET, {"id", "customer", "mst"})
        self.assertEqual(vision.await_count, 2)

    async def test_no_replay_if_sent_list_missing(self):
        vision = AsyncMock(side_effect=[
            '{"id":"M-1","email":"x@y","body":true}',
            '{"id":"M-1","email":"x@y","confirm":true}',
            '{"ids":[]}',
        ])
        session = d5_desktop.Session(None, vision, "")
        session.theme = "sidebar"
        session.screen = AsyncMock()
        review = Review()
        review.jobs = {"M-1": dict(close=None, email="x@y", subject="test", body="text")}
        with self.assertRaisesRegex(ValueError, "Cannot verify"):
            await session.reply(review, "M-1")
        self.assertEqual(review.awaiting, "M-1")
        self.assertFalse(review.done)
        with self.assertRaises(ValueError):
            review.transition(dict(event="send", id="M-1", point=[1, 2]))
