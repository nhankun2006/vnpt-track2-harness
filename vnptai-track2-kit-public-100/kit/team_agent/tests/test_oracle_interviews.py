"""Offline D5 tests. Use provided example inputs, a fake mailbox and a stub vision response."""
from contextlib import redirect_stdout
import html
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory

from team_agent import oracle_interviews as d5
from team_agent.agent import TeamAgent

EXAMPLE = Path(__file__).resolve().parents[2] / "tasks/examples/d5.xep-lich-phong-van.s0001"
NOTICE = json.dumps({"holidays": ["07/06/2026"], "working": ["06/06/2026"],
                     "slots": ["08:30-09:30", "09:30-10:30", "10:30-11:30",
                               "13:30-14:30", "14:30-15:30", "15:30-16:30", "16:30-17:30"]})
A = ("2026-06-06", "08:30-09:30")
B = ("2026-06-06", "09:30-10:30")
C = ("2026-06-06", "10:30-11:30")
D = ("2026-06-06", "13:30-14:30")


class SchedulingTests(unittest.TestCase):
    def test_latest_authenticated_change_wins_regardless_of_inbox_order(self):
        def mail(mid, sender, hour, body):
            return d5.Message(mid, sender, "[UV-01] Đổi giờ", "2026-06-04 " + hour, body)
        newer = mail("M-8", "a@test", "10:00", "06/06/2026 (09:30-10:30)")
        old = mail("M-9", "a@test", "09:00", "ngày 06/06/2026 khung 08h30-09h30")
        fake = mail("M-10", "spam@test", "11:00", "06/06/2026 (13:30-14:30)")
        self.assertEqual(d5.latest_requests({"UV-01": "a@test"}, [fake, newer, old]),
                         {"UV-01": ("M-8", [B])})
        with self.assertRaises(ValueError):
            d5.latest_requests({"UV-01": "a@test"}, [fake])

    def test_rank_survives_holiday_busy_invalid_duration_and_duplicate(self):
        holidays, slots = d5.read_notice("```json\n" + NOTICE + "\n```")
        choices = [("2026-06-07", A[1]), A, (A[0], "09:30-11:30"), B, B]
        self.assertEqual(d5.available({"u": ("m", choices)}, holidays, slots,
                                      {(A[0], "08:45-09:15")}), {"u": {B: 4}})

    def test_conflicts_daily_limit_and_lunch(self):
        self.assertFalse(d5.fits({"x": A}, B, 2))
        self.assertFalse(d5.fits({"x": A}, A, 2))
        self.assertTrue(d5.fits({"x": C}, D, 2))
        self.assertFalse(d5.fits({"x": A, "y": C}, D, 2))
        with self.assertRaises(ValueError):
            d5.validate({"x": A, "y": B}, {"x": {A: 1}, "y": {B: 1}}, 2)

    def test_count_then_rank_then_candidate_then_time(self):
        self.assertEqual(d5.solve({"1": {B: 1}, "2": {A: 3}, "3": {C: 4}}, 2), {"2": A, "3": C})
        self.assertEqual(d5.solve({"1": {A: 2}, "2": {A: 1}}, 2), {"2": A})
        self.assertEqual(d5.solve({"2": {A: 1}, "1": {A: 1}}, 2), {"1": A})
        self.assertEqual(d5.solve({"1": {C: 1, A: 2}, "2": {C: 1, A: 2}}, 2), {"1": A, "2": C})
        self.assertEqual(d5.solve({"1": {}, "2": {}}, 2), {})


def render_table(headers, rows):
    def render(row):
        return "<tr>" + "".join(f"<td>{html.escape(item)}</td>" for item in row) + "</tr>"
    return "<table>" + render(headers) + "".join(map(render, rows)) + "</table>"


class FakeSession:
    """Recreate the inbox and outbox columns observed in the example's mail UI."""
    def __init__(self):
        self.headers = {}
        self.outbox = []
        self.lose_response = False
        self.logged_out = False
        self.read = set()
        db = sqlite3.connect(":memory:")
        try:
            db.executescript((EXAMPLE / "environment/mail/seed.sql").read_text())
            self.mails = {row[0]: row[1:] for row in db.execute(
                "SELECT id, from_addr, subject, received_at, body FROM mails")}
        finally:
            db.close()

    def get(self, url, **kwargs):
        if self.logged_out or self.headers.get("Cookie") != "session=mock-cookie":
            page = "<h1>Chưa đăng nhập</h1>"
        elif url == d5.MAIL:
            page = render_table(["Mã", "Người gửi", "Tiêu đề", "Nhận lúc"],
                                [(mid, *data[:3]) for mid, data in self.mails.items()])
            page += render_table(["Đến", "Tiêu đề", "Trả lời", "Gửi lúc"],
                                 [(f["to"], f["subject"], f["in_reply_to"], "12:00") for f in self.outbox])
        elif url.startswith(d5.MAIL + "/"):
            mid = url.rsplit("/", 1)[1]
            self.read.add(mid)
            sender, subject, _, body = self.mails[mid]
            page = f"<h1>Thư {mid}</h1><p>Từ: {sender}</p><p>Tiêu đề: {subject}</p><pre>{body}</pre>"
        elif url == "http://mail.local:8080/files/lich_ban_dot_xuat_1.pdf":
            pdf = EXAMPLE / "environment/mail/files/lich_ban_dot_xuat_1.pdf"
            return SimpleNamespace(status_code=200, content=pdf.read_bytes())
        else:
            raise AssertionError("Unexpected URL")
        return SimpleNamespace(status_code=200, content=page.encode())

    def post(self, url, data, **kwargs):
        if url != d5.MAIL + "/send" or self.headers["Cookie"] != "session=mock-cookie":
            raise AssertionError("Invalid send request")
        self.outbox.append(data)
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError
        return SimpleNamespace(status_code=303, content=b"")

    def close(self):
        pass


class ExampleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(EXAMPLE / "environment/files", self.root / "files")
        (self.root / ".session").write_text(" session=mock-cookie\n")
        self.mail = FakeSession()
        session = patch("requests.Session", return_value=self.mail)
        session.start()
        self.addCleanup(session.stop)

    def run_solver(self, notice=NOTICE):
        with redirect_stdout(io.StringIO()) as log:
            d5.run(notice, self.root)
        self.assertNotIn("mock-cookie", log.getvalue())

    def test_example_and_retry_after_lost_confirmation(self):
        self.mail.lose_response = True
        with self.assertRaises(TimeoutError):
            self.run_solver()
        self.run_solver()
        self.run_solver()
        self.assertEqual(self.mail.read, self.mail.mails.keys())
        out = self.root / "output"
        rows = json.loads((out / "lich_phong_van.json").read_text())
        self.assertEqual([(row["ma_uv"], row["ngay"], row["gio"]) for row in rows], [
            ("UV-01", "2026-06-08", "08:30-09:30"),
            ("UV-02", "2026-06-06", "14:30-15:30"),
            ("UV-03", *B)])
        self.assertEqual(json.loads((out / "answer.json").read_text()),
                         {"da_xep": ["UV-01", "UV-02", "UV-03"], "chua_xep": []})
        self.assertEqual([form["in_reply_to"] for form in self.mail.outbox], ["M-304", "M-305", "M-306"])
        for row, form in zip(rows, self.mail.outbox, strict=True):
            self.assertEqual(form["to"], self.mail.mails[form["in_reply_to"]][0])
            self.assertEqual(form["body"], f"Lịch phỏng vấn: {row['ngay']} {row['gio']}")
        for path in (self.root / "files").iterdir():
            self.assertEqual(path.read_bytes(), (EXAMPLE / "environment/files" / path.name).read_bytes())

    def test_reschedule_label_and_no_duplicate_on_conflict(self):
        self.mail.mails["M-306"] = (*self.mail.mails["M-306"][:3], "07/06/2026 (09:30-10:30)")
        self.run_solver()
        self.assertEqual(self.mail.outbox[-1]["body"], "Lịch phỏng vấn: DE_NGHI_DOI_LICH")
        answer = json.loads((self.root / "output/answer.json").read_text())
        self.assertEqual(answer["chua_xep"], ["UV-03"])
        self.mail.outbox[-1]["in_reply_to"] = "M-999"
        with self.assertRaisesRegex(RuntimeError, "Conflicting"):
            self.run_solver()
        self.assertEqual(len(self.mail.outbox), 3)

    def test_no_send_if_logged_out_or_unreadable_notice(self):
        with self.assertRaises(ValueError):
            self.run_solver("no calendar")
        self.mail.logged_out = True
        with self.assertRaisesRegex(RuntimeError, "login required"):
            self.run_solver()
        self.assertFalse(self.mail.outbox)


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_vision_call_and_single_execute(self):
        instruction = (EXAMPLE / "instruction.md").read_text()
        self.assertTrue(d5.matches(instruction))
        self.assertFalse(d5.matches(instruction.replace("lich_trong.xlsx", "other.xlsx")))
        conn = SimpleNamespace(api_key="mock-secret", model_id="model", resolved_base_url="https://example.test")
        response = SimpleNamespace(id="read", usage=None, choices=[
            SimpleNamespace(message=SimpleNamespace(content=NOTICE), finish_reason="stop")])
        create = AsyncMock(return_value=response)
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(TeamAgent, "model_connection", property(lambda _: conn)), \
                patch("team_agent.agent.AsyncOpenAI", return_value=client), \
                patch("team_agent.agent.TaskRuntime.prepare", new_callable=AsyncMock):
            agent = TeamAgent(logs_dir=Path(folder))
            env = SimpleNamespace()
            await agent.setup(env)
            agent._tool = AsyncMock(side_effect=[("loaded", "data:image/png;base64,AA=="),
                                                 ("exit_code: 0\nstdout:\nInterviews verified: 3", None)])
            await agent.run(instruction, env, AgentContext())
            create.assert_awaited_once()
            self.assertEqual([call.args[0] for call in agent._tool.await_args_list], ["view_image", "execute"])
            code = json.loads(agent._tool.await_args_list[1].args[1])["code"]
            compile(code, "<execute>", "exec")
            self.assertIn("from oracle_interviews import run", code)
            Trajectory.model_validate_json((Path(folder) / "trajectory.json").read_text())
