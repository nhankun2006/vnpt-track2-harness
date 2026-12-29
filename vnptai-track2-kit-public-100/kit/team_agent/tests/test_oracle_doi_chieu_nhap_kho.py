import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from team_agent import oracle_doi_chieu_nhap_kho as receipts
from team_agent.agent import TeamAgent
from team_agent.oracle_routes import identify


TEXT = """Đối chiếu chứng từ nhập kho. Xem chứng từ DISPLAY=:99 1280x800
Hóa đơn của nhà cung cấp (trang 1) và biên bản kiểm nhận của thủ kho (trang 2)
Chỉ thanh toán theo **số lượng nhận đạt**, với đơn giá và thuế GTGT ghi trên hóa đơn
(tính thuế trên tổng tiền hàng thực nhận, làm tròn xuống đồng). Có đúng một mặt hàng nhận thiếu.
Trường 'Tên mặt hàng nhận thiếu'
Trường 'Số lượng nhận thiếu'
Trường 'Số tiền phải thanh toán (đã gồm thuế GTGT)'
Lưu đáp án"""
DATA = dict(invoice="0019", reference="0019", vat=8, subtotal=29,
            billed=[["P71", "Bột", 2, 9, 18], ["A03", "Muối", 1, 11, 11]],
            accepted=[["A03", "Muối", 1], ["P71", "Bột", 1]])


class ReceiptTests(unittest.TestCase):
    def test_pages_and_near_miss(self):
        self.assertEqual(receipts.recognize(TEXT), 2)
        other = TEXT.replace(" và biên bản", ", phiếu giao hàng (trang 2) và biên bản")
        self.assertIsNone(receipts.recognize(other))
        self.assertEqual(receipts.recognize(other.replace("trang 2)\n", "trang 3)\n")), 3)
        self.assertIsNone(receipts.recognize(TEXT.replace("nhận đạt", "giao lần đầu")))

    def test_reordered_codes_and_tax_floored_once(self):
        self.assertEqual(receipts.solve(json.dumps(DATA)), ("Bột", "1", "21"))
        changed = json.dumps(DATA).replace("P71", "N42").replace("0019", "00084")
        self.assertEqual(receipts.solve(changed), ("Bột", "1", "21"))

    def test_names_without_codes_and_zero_accepted(self):
        data = dict(DATA, accepted=[["", "muối", 1], ["", "Bột", 0]],
                    billed=[["", *row[1:]] for row in DATA["billed"]])
        self.assertEqual(receipts.solve(json.dumps(data)), ("Bột", "2", "11"))

    def test_reject_ambiguous_or_inconsistent_documents(self):
        for change in [dict(reference="19"), dict(subtotal=28), dict(vat=-1),
                       dict(accepted=DATA["accepted"] * 2), dict(accepted=DATA["accepted"][:1]),
                       dict(accepted=[["A03", "Muối", 0], ["P71", "Bột", 1]]),
                       dict(billed=[["P71", "Bột", 2, 8, 18], DATA["billed"][1]])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                receipts.solve(json.dumps(dict(DATA, **change)))

    def test_public_pages_when_installed(self):
        public = Path(__file__).resolve().parents[2] / "tasks/public"
        if not public.is_dir():
            self.skipTest("Public kit installed separately")
        for variant, page in [("s0100", 2), ("s0102", 3)]:
            text = (public / f"d4.doi-chieu-nhap-kho.{variant}/instruction.md").read_text()
            self.assertEqual(identify(text).family, "d4.doi-chieu-nhap-kho")
            self.assertEqual(receipts.recognize(text), page)

    def test_detect_changed_field_after_save(self):
        values = iter(["Bột", "1", "21", "Bột", "1", "22"])

        def command(name, *args):
            if name == "xclip":
                return next(values).encode()
            if name == "import":
                return bytes([0, 128, 0]) * 30

        with patch.object(receipts, "_layout", return_value=(574, [636, 665, 694], 965)), \
                patch.object(receipts, "_click") as click, patch.object(receipts.subprocess, "run"), \
                patch.object(receipts, "_cmd", side_effect=command), self.assertRaisesRegex(RuntimeError, "field"):
            receipts.save(("Bột", "1", "21"))
        self.assertEqual([c.args for c in click.call_args_list if c.args[0] != 1120], [(965, 732)])

    def test_mismatched_readback_never_clicks_save(self):
        with patch.object(receipts, "_layout", return_value=(574, [636, 665, 694], 965)), \
                patch.object(receipts, "_click") as click, patch.object(receipts.subprocess, "run"), \
                patch.object(receipts, "_cmd", return_value=b"wrong"), self.assertRaises(RuntimeError):
            receipts.save(("Bột", "1", "21"))
        self.assertTrue(all(call.args[0] == 1120 for call in click.call_args_list))


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_write_on_uncertain_input_and_no_retry_after_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            agent._runtime = SimpleNamespace(root=tmp, bundled=False, libraries=[])
            read = [("exit_code: 0\nstdout:\nCaptured documents", None), ("", "first"), ("", "last")]
            agent._tool = AsyncMock(side_effect=read + read + [("exit_code: 1", None)])
            replies = iter(["{}", json.dumps(DATA)])

            async def model(record, **kwargs):
                self.assertEqual(len(kwargs["messages"][0]["content"]), 3)
                record["content"] = next(replies)

            async def run(text):
                return await agent._run_receipts(text, identify(text), None, time.monotonic()+60, [], model)

            self.assertFalse(await run(TEXT.replace("làm tròn xuống", "làm tròn lên")))
            agent._tool.assert_not_awaited()
            self.assertFalse(await run(TEXT))
            self.assertEqual(agent._tool.await_count, 3)
            with self.assertRaises(RuntimeError):
                await run(TEXT)
            self.assertEqual(agent._tool.await_count, 7)
            self.assertIn("save(('Bột', '1', '21'))", json.loads(agent._tool.await_args.args[1])["code"])
