import re
import unittest
import unicodedata
from pathlib import Path

from team_agent.oracle_routes import ROUTES, identify


TASKS = Path(__file__).resolve().parents[2] / "tasks"


class RouteTests(unittest.TestCase):
    def test_distinct_routes(self):
        self.assertEqual(len(ROUTES), 37)
        self.assertEqual(len({route.family for route in ROUTES}), len(ROUTES))
        for route in ROUTES:
            with self.subTest(family=route.family):
                self.assertIs(identify(" ".join(route.markers)), route)
                self.assertIsNone(identify(route.family + ".s0100"))

    def test_fallback(self):
        self.assertIsNone(identify("Xem chứng từ"))
        self.assertIsNone(identify(" ".join(ROUTES[0].markers + ROUTES[1].markers)))
        for task in (TASKS / "examples").glob("*/instruction.md"):
            self.assertIsNone(identify(task.read_text()), task)

    @unittest.skipUnless((TASKS / "public").is_dir(), "Public kit installed separately")
    def test_public_instructions(self):
        tasks = list((TASKS / "public").glob("*/instruction.md"))
        self.assertEqual(len(tasks), 100)
        for task in tasks:
            with self.subTest(task=task.parent.name):
                family = task.parent.name.rsplit(".", 1)[0]
                text = task.read_text()
                changed = re.sub(r"\d+", "42", text.upper()).replace(" ", "\n ")
                for variant in (text, unicodedata.normalize("NFD", changed)):
                    route = identify(variant)
                    self.assertEqual(route and route.family, family)
