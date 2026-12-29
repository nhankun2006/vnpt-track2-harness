from unittest import TestCase

from team_agent import oracle_phan_tich_nhat_ky as solver


class LogTest(TestCase):
    def test_local_midnight_maintenance_and_transfer(self):
        lines = ["2025-05-01T17:00:00Z ERROR old ERR-701",
                 "[02/05/2025 01:00:00 +0700] ERROR old ERR-801",
                 'ts="02-05-2025 04:00:00" tz=+07:00 level=ERROR svc=old err=ERR-901 msg="[PROBE]"',
                 "2025-05-02T07:00:00+07:00 ERROR old ERR-003",
                 "Caused by: ERROR old ERR-009",
                 "2025-05-02T17:00:00Z ERROR old ERR-010"]
        settings = dict(aliases={"old": "a"}, maintenance={"a": [1]}, probes=[],
                        transfers=[["old", "2025-05-02 07:00:00", "b"]])
        report = solver.summarize(reversed(lines), "2025-05-02", settings)
        self.assertEqual(report["theo_dich_vu"], {"a": 1, "b": 1})
        self.assertEqual(report["su_co"][0]["thoi_diem_vn"], "2025-05-02 00:00:00")
        self.assertEqual(report["khoang_thieu"][0]["den_gio_vn"], "2025-05-02 03:00")
