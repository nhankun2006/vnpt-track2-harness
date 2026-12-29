from unittest import TestCase

from team_agent import oracle_sua_cau_hinh as solver


class ConfigTest(TestCase):
    def test_sync_and_rejection(self):
        config = {"portal.env": "PORT=22\n# keep\n", "portal.service": "ExecStart=run --port 22\n",
                  "app.json": '{"listen":"127.0.0.1:22"}', "portal.conf": " proxy_pass http://127.0.0.1:22;\n"}
        rights = [["a", "2026-01-01", "2026-02-01", list(config)],
                  ["b", "2026-01-01", "2026-02-01", ["portal.env"]]]
        tickets = [[f"YC-{i}", "2026-02-01", name, changes] for i, (name, changes) in enumerate([
            ("a", {"port": 9301}), ("b", {"port": 9302}), ("a", {"port": 9303}), ("a", {"bind": "0.0.0.0"})])]
        updated, report = solver.apply(config, dict(rights=rights, tickets=tickets, revoked=["YC-2"]), {})
        self.assertEqual(report["da_ap_dung"], ["YC-0"])
        self.assertEqual([r["ma_ly_do"] for r in report["tu_choi"]],
                         ["THIEU_THAM_QUYEN"] * 2 + ["VI_PHAM_AN_TOAN"])
        self.assertEqual(updated, {k: v.replace("22", "9301") for k, v in config.items()})
        self.assertIn("22", config["portal.env"])

    def test_duplicate_key_declined(self):
        with self.assertRaises(ValueError):
            solver.edit({"portal.env": "PORT=1\nPORT=2\n"}, {"port": 80})

    def test_amendment_and_service_authority(self):
        config = {"portal.service": "MemoryMax=1G", "svc_2.env": "POOL_SIZE=5"}
        policy = dict(rights=[["A", "2025-01-01", "2025-01-31", ["portal.service"]]],
                      tickets=[["YC-9", "2025-01-05", "A", {"memory": "2G"}]],
                      amendments=[["YC-9", "2025-01-06", "A", {"memory": "3G"}],
                                  ["YC-9", "2025-02-03", "A", {"memory": "4G"}]], revoked=[])
        changed, _ = solver.apply(config, policy, {"sheet": ["svc_2.env", "A", 99]})
        self.assertEqual(changed, {"portal.service": "MemoryMax=3G", "svc_2.env": "POOL_SIZE=5"})

    def test_unauthorized_ticket_checked_before_edit_and_service_dates_enforced(self):
        config = {"portal.env": "PORT=1\nPORT=2\n", "svc_2.env": "POOL_SIZE=5"}
        policy = dict(rights=[["A", "2025-01-01", "2025-01-31", ["svc_2.env"]]],
                      tickets=[["YC-1", "2025-02-10", "B", {"port": 9999}]],
                      amendments=[], revoked=[])
        changed, report = solver.apply(config, policy, {"sheet": ["svc_2.env", "A", 99]})
        self.assertEqual(report, {"da_ap_dung": [], "tu_choi": [{"ma_phieu": "YC-1", "ma_ly_do": "THIEU_THAM_QUYEN"}]})
        self.assertEqual(changed["svc_2.env"], "POOL_SIZE=5")
        in_window, _ = solver.apply(config, policy, {"sheet": ["svc_2.env", "A", 99, "2025-01-15"]})
        self.assertEqual(in_window["svc_2.env"], "POOL_SIZE=99")
