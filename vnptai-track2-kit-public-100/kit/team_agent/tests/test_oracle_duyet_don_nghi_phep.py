from datetime import date
from pathlib import Path
import unittest

from pypdf import PdfReader

from team_agent import oracle_duyet_don_nghi_phep as solver
from team_agent.oracle_routes import identify

TASKS = Path(__file__).resolve().parents[2] / "tasks" / "public"


class TestDuyetDonNghiPhep(unittest.TestCase):
    @unittest.skipUnless(TASKS.is_dir(), "Public kit installed separately")
    def test_inputs_and_policy_parsing(self):
        for variant, expected_dept in (
            ("d2.duyet-don-nghi-phep.s0100", "Mua hàng"),
            ("d2.duyet-don-nghi-phep.s0106", "Marketing"),
        ):
            task_dir = TASKS / variant
            instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
            self.assertEqual(identify(instruction).family, "d2.duyet-don-nghi-phep")
            spec = solver.inputs(instruction)
            self.assertIsNotNone(spec)
            self.assertEqual(spec["department"], expected_dept)
            text = "\n".join(p.extract_text() or "" for p in PdfReader(task_dir / "environment/files/quy_che_nghi_phep.pdf").pages)
            policy = solver.parse_policy(text)
            self.assertIn(date(2027, 1, 1), policy["holidays"])

    def test_decide_leave_requests_all_rules(self):
        policy = {
            "holidays": {date(2027, 1, 1)},
            "max_bridge_days": 4,
            "priority": [solver.THU_VIEC_CHUA_DUYET, solver.HET_NGAY_PHEP, solver.NOI_KY_LE, solver.TRUNG_CA_TRUC],
        }
        requests = [
            {"id": "R1", "employee": "An", "department": "Mua hàng", "submit_date": "20/12/2026",
             "from_date": "28/12/2026", "to_date": "29/12/2026", "remaining": 2, "probation": False},
            {"id": "R2", "employee": "An", "department": "Mua hàng", "submit_date": "21/12/2026",
             "from_date": "29/12/2026", "to_date": "29/12/2026", "remaining": 2, "probation": False},
            {"id": "R3", "employee": "Binh", "department": "Mua hàng", "submit_date": "22/12/2026",
             "from_date": "30/12/2026", "to_date": "03/01/2027", "remaining": 5, "probation": False},
            {"id": "R4", "employee": "Chi", "department": "Mua hàng", "submit_date": "23/12/2026",
             "from_date": "28/12/2026", "to_date": "28/12/2026", "remaining": 5, "probation": True},
            {"id": "R_OTHER", "employee": "Dung", "department": "IT", "submit_date": "20/12/2026",
             "from_date": "28/12/2026", "to_date": "28/12/2026", "remaining": 5, "probation": False},
        ]
        shifts = {"An": set(), "Binh": set(), "Chi": set()}
        decisions, summary = solver.decide_leave_requests(requests, shifts, policy, "Mua hàng")
        self.assertEqual(summary, {"so_don_duyet": 1, "so_don_tu_choi": 3})
        self.assertEqual([d["reason"] for d in decisions], [None, "HET_NGAY_PHEP", "NOI_KY_LE", "THU_VIEC_CHUA_DUYET"])


if __name__ == "__main__":
    unittest.main()
