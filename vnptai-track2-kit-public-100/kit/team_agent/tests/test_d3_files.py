"""Offline integration checks. The public inputs are optional, vision facts are synthetic."""
import importlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless

from team_agent import d3_files as files
from team_agent.oracle_routes import identify

PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"


def fake_facts(batch, root):
    label = batch["label"]
    if label == "access":
        from team_agent.oracle_khoi_phuc_sao_luu import request
        return {"permissions": dict(base=request(root / "files")[2], changes=[], revoked=False)}
    if label == "rules":
        if "excluded" in batch["keys"]:
            return {"excluded": ["000000000000", "0000000000", "Z0000000"]}
        return {"settings": dict(aliases={}, maintenance={}, probes=[], transfers=[])}
    if label == "policy":
        names = [p.name for p in (root / "config").iterdir()]
        return {"settings": dict(rights=[["A", "2020-01-01", "2030-01-01", names]],
                                 tickets=[["YC-321", "2026-06-01", "A", {"port": 12001}]], revoked=[])}
    value = {"documents": ["DA-999", "bao_cao", "2020-01-01", "ok"], "services": None,
             "images": [], "journal": ["test.tar.gz", True], "streams": []}[label]
    return dict.fromkeys(batch["keys"], value)


def hashes(root):
    return {p.relative_to(root): files.digest(p) for p in root.rglob("*") if p.is_file()
            and p.relative_to(root).parts[0] != "output"}


class OfflineFilesTest(TestCase):
    def test_no_route_for_unrelated_request(self):
        route = identify("Đọc /app/logs/ và cập nhật lịch họp.")
        self.assertFalse(route and route.family.startswith("d3."))

    def test_groups_cap_total_images_and_use_relative_keys(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref = root / "ref.pdf"
            paths = [root / "chia_se/a/scan.png", root / "chia_se/b/scan.png",
                     root / "chia_se/c/scan.png", root / "chia_se/d/scan.png",
                     root / "chia_se/e/scan.png"]
            batches = list(files.groups("images", paths, "p", size=5, references=[ref], base=root / "chia_se"))
            self.assertEqual(len(batches), 2)
            self.assertTrue(all(len(batch_paths) <= 5 for _, _, batch_paths, _ in batches))
            self.assertEqual(batches[0][3], ["a/scan.png", "b/scan.png", "c/scan.png", "d/scan.png"])
            self.assertEqual(batches[1][3], ["e/scan.png"])

    def test_scan_uses_grid_and_caps_dimension(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        try:
            from PIL import Image
            import pypdf
        except ImportError:
            self.skipTest("PIL/pypdf not installed")
        fake_page = SimpleNamespace(images=[SimpleNamespace(image=Image.new("RGB", (1000, 1500), "white"))])
        fake_reader = SimpleNamespace(pages=[fake_page] * 4)
        with patch.object(pypdf, "PdfReader", return_value=fake_reader):
            sheet = files.scan(Path("sample.pdf"))
        self.assertEqual(sheet.size, (2000, 3000))
        big_page = SimpleNamespace(images=[SimpleNamespace(image=Image.new("RGB", (2000, 3000), "white"))])
        with patch.object(pypdf, "PdfReader", return_value=SimpleNamespace(pages=[big_page] * 4)):
            capped = files.scan(Path("big.pdf"))
        self.assertLessEqual(max(capped.size), files.MAX_SHEET_DIM)

    @skipUnless(any(PUBLIC.glob("d3.*")), "Public dataset not installed")
    def test_staged_public_outputs_with_synthetic_vision(self):
        for task in sorted(PUBLIC.glob("d3.*")):
            with self.subTest(task=task.name), TemporaryDirectory() as tmp:
                work = Path(tmp)
                root = work / "app"
                shutil.copytree(task / "environment", root)
                original = hashes(root)
                instruction = (task / "instruction.md").read_text()
                route = identify(instruction)
                module = importlib.import_module("team_agent." + files.module_name(route.family))
                files.prepare(module, root, work)
                data = {}
                for batch in json.loads((work / "manifest.json").read_text()):
                    self.assertTrue(all((work / name).stat().st_size for name in batch["images"]))
                    data.setdefault(batch["label"], {}).update(fake_facts(batch, root))
                files.publish(module, root, data, instruction, work)
                output = root / "output"
                answer = json.loads((output / "answer.json").read_text())
                self.assertTrue(answer)
                self.assertTrue(all(f'"{key}"' in instruction for key in answer))
                self.assertEqual(original, hashes(root))
                if "da_ap_dung" in answer:
                    self.assertEqual(answer["da_ap_dung"], ["YC-321"])
                    self.assertEqual(sorted(p.name for p in (root / "config").iterdir()),
                                     sorted(p.name for p in (output / "config").iterdir()))
                if "khong_chuyen" in answer:
                    moved = {r["tep"] for r in answer["tep_du_lieu_ca_nhan"]}
                    self.assertEqual(moved | set(answer["khong_chuyen"]),
                                     {str(p.relative_to(root / "chia_se")) for p in files.sources(root)})
                    for name in moved:
                        self.assertEqual(files.digest(root / "chia_se" / name), files.digest(output / "han_che" / name))
                if "tong_loi" in answer:
                    self.assertEqual(sum(answer["theo_dich_vu"].values()), answer["tong_loi"])


class AgentBatchTest(IsolatedAsyncioTestCase):
    async def test_retry_incomplete_keys_before_publishing(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from team_agent.agent import TeamAgent

        with TemporaryDirectory() as tmp:
            runtime = SimpleNamespace(root=tmp, libraries=["PIL", "openpyxl", "pypdf"])
            success = ("exit_code: 0\nstdout:\nD3 complete\n", None)
            agent = SimpleNamespace(logs_dir=Path(tmp), _runtime=runtime,
                                    _tool=AsyncMock(side_effect=[success, ("image", "data:image/png;base64,AA=="), success]))

            async def download(source, dest):
                dest.write_text(json.dumps([dict(prompt="facts", label="images", keys=["one"],
                                                 images=["scan.png"], names=["one"])]))

            async def upload(source, dest):
                self.assertEqual(json.loads(source.read_text()), {"images": {"one": []}})

            replies = iter(['{"other":[]}', '{"one":[]}'])

            async def model(record, **kwargs):
                record["content"] = next(replies)

            env = SimpleNamespace(download_file=download, upload_file=AsyncMock(side_effect=upload))
            result = await TeamAgent._run_d3(agent, "sample", env, float("inf"), [], model,
                                             "d3.ra-soat-du-lieu-ca-nhan")
            self.assertTrue(result)
            env.upload_file.assert_awaited_once()

    async def test_retry_invalid_value_type_before_publishing(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from team_agent.agent import TeamAgent

        with TemporaryDirectory() as tmp:
            runtime = SimpleNamespace(root=tmp, libraries=["PIL", "openpyxl", "pypdf"])
            success = ("exit_code: 0\nstdout:\nD3 complete\n", None)
            agent = SimpleNamespace(logs_dir=Path(tmp), _runtime=runtime,
                                    _tool=AsyncMock(side_effect=[success, ("image", "data:image/png;base64,AA=="), success]))

            async def download(source, dest):
                dest.write_text(json.dumps([dict(prompt="facts", label="images", keys=["one"],
                                                 images=["scan.png"], names=["one"])]))

            async def upload(source, dest):
                self.assertEqual(json.loads(source.read_text()), {"images": {"one": ["CCCD"]}})

            replies = iter(['{"one":"not-a-list"}', '{"one":["CCCD"]}'])

            async def model(record, **kwargs):
                record["content"] = next(replies)

            env = SimpleNamespace(download_file=download, upload_file=AsyncMock(side_effect=upload))
            result = await TeamAgent._run_d3(agent, "sample", env, float("inf"), [], model,
                                             "d3.ra-soat-du-lieu-ca-nhan")
            self.assertTrue(result)
            env.upload_file.assert_awaited_once()
