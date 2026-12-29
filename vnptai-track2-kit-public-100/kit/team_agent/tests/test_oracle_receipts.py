import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from openpyxl import load_workbook

from team_agent import oracle_receipts as oracle, receipt_files
from team_agent.oracle_routes import identify

PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"


class ReceiptTest(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(PUBLIC.is_dir(), "public kit installed separately")
    def test_all_instructions(self):
        checked = 0
        for family, module in oracle.SOLVERS.items():
            for path in PUBLIC.glob(f"{family}.*/instruction.md"):
                text = path.read_text()
                self.assertEqual(identify(text).family, family)
                self.assertTrue(module.recognize(" ".join(text.casefold().split())))
                checked += 1
        self.assertEqual(checked, 5)

    async def test_incomplete_batch_never_writes(self):
        module = oracle.oracle_hoa_don_viet_tay
        text = (f"{module.DIRECTORY}/ {module.OUTPUT} ghi theo số tiền viết bằng chữ "
                "cùng số phiếu " + " | ".join(module.HEADER))
        runtime = SimpleNamespace(libraries=["PIL"], root="/tmp/example")
        listing = oracle.SUCCESS + json.dumps([module.DIRECTORY + "/x.png"]) + "\n"
        tool = AsyncMock(side_effect=[(listing, None), ("", "image"), ("", "image")])
        bad = AsyncMock(return_value='{"images":[]}')
        self.assertFalse(await oracle.run(module, text, runtime, tool, bad))
        self.assertEqual([c.args[0] for c in tool.await_args_list], ["execute", "view_image", "view_image"])

        first = [1, "072", "07/08/2027", "Ngô Thanh Anh", 11000, "Một nghìn đồng", "Thu"]
        vision = AsyncMock(side_effect=[json.dumps({"images": [first]}),
                                        json.dumps({"images": [[1, "Ngô Thành Anh"]]}),
                                        json.dumps({"images": [[1, "Mười nghìn đồng"]]})])
        tool = AsyncMock(side_effect=[(listing, None), ("", "image"), ("", "mask"),
                                      (oracle.SUCCESS + "Receipts verified 1\n", None)])
        self.assertTrue(await oracle.run(module, text, runtime, tool, vision))
        self.assertIn("Ngô Thành Anh", tool.await_args.args[1]["code"])
        self.assertIn("10000", tool.await_args.args[1]["code"])
        self.assertIn("words-1.png", tool.await_args_list[2].args[1]["path"])

    def test_label_coverage(self):
        self.assertEqual(oracle.parse('{"images":[[2,"B"],[1,"A"]]}', 2), [["A"], ["B"]])
        with self.assertRaises(KeyError):
            oracle.parse('{"images":[[1,"A"],[1,"B"]]}', 2)

    def test_only_requested_files_and_exact_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            other = folder / "keep.txt"
            other.write_text("unchanged")
            csv_path, book_path = folder / "one.csv", folder / "two.xlsx"
            table = [["id", "address"], ["006", "Hà Nội, VN"]]
            receipt_files.export(csv_path, None, table)
            with csv_path.open(encoding="utf-8", newline="") as f:
                self.assertEqual(list(csv.reader(f)), table)
            receipt_files.export(book_path, "Tong hop", [["Cửa hàng", "Tổng tiền"], ["A", 42000]])
            book = load_workbook(book_path)
            self.assertEqual(book.sheetnames, ["Tong hop"])
            self.assertEqual(list(book.active.values), [("Cửa hàng", "Tổng tiền"), ("A", 42000)])
            book.close()
            self.assertEqual(set(folder.iterdir()), {other, csv_path, book_path})
            self.assertEqual(other.read_text(), "unchanged")
