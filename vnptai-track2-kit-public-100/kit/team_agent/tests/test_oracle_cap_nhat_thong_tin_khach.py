import unittest

from team_agent.oracle_cap_nhat_thong_tin_khach import Review, decision
from team_agent.oracle_routes import identify


class CustomerTest(unittest.TestCase):
    def test_latest_and_scope(self):
        review = Review()
        review.collect(dict(event="ticket", customer="KH-X", id="YC-1", mst="001"))
        for n in (2, 1):
            review.collect(dict(event="letter", id=f"M-{n}", time=f"2026-03-0{n}", customer="KH-X",
                                email="a@b", certificate="001", stamp=n == 1, address="Đà Nẵng"))
        review.plan(1)
        self.assertEqual(list(review.jobs), ["M-2"])
        self.assertIn("THIEU_DAU", review.jobs["M-2"]["body"])
        with self.assertRaises(ValueError):
            review.transition({"event": "close", "id": "YC-1"})
        self.assertEqual(decision("1", "2", True, "")["reason_code"], "SAI_MST")
        self.assertEqual(decision("1", "1", True, "Hà Nội")["dia_chi_moi"], "Hà Nội")
        self.assertIsNone(identify("gui.local cập nhật hồ sơ"))

    def test_erp_close_only_approved_then_reply_once(self):
        r = Review()
        r.tickets = {"KH-6": ("YC-60", "012")}
        r.letters = {"M-2": dict(id="M-2", customer="KH-6", time="2027-01-01", email="a@b",
                                  stamp=True, certificate="012", address="Huế")}
        r.plan(1)
        actions = r.transition(dict(event="close", id="YC-60", point=[20, 30], save=[50, 60]))
        self.assertEqual(actions[1]["key"], "End")
        r.transition(dict(event="confirm", id="YC-60"))
        fill = dict(event="fill", id="M-2", fields=[[1, 2]] * 4)
        self.assertIn("Địa chỉ mới: Huế", r.transition(fill)[-1]["text"])
        r.transition(dict(event="send", id="M-2", point=[3, 4]))
        r.transition(dict(event="confirm", id="M-2"))
        with self.assertRaises(ValueError):
            r.transition(fill)
        self.assertIsNone(r.transition(dict(event="finish")))
