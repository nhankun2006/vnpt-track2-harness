"""Integration tests for the 4-layer D3 Agentic Harness architecture."""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory

from team_agent import d3_tools
from team_agent.agent import (
    D3_SKILL_BY_FAMILY,
    SYSTEM,
    TeamAgent,
    _d3_system_guidance,
    _describe_catalog,
    _search_catalog,
)
from team_agent.oracle_routes import identify
from team_agent.runtime import D3_SKILLS, SKILLS, TaskRuntime

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = Path(__file__).resolve().parents[2] / "tasks/public"


class LocalTaskEnv:
    async def upload_file(self, source, target):
        shutil.copyfile(source, target)

    async def download_file(self, source, target):
        shutil.copyfile(source, target)

    async def exec(self, command, timeout_sec=60):
        proc = await asyncio.create_subprocess_shell(
            command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout_sec)
        return ExecResult(stdout=out.decode(), stderr=err.decode(), return_code=proc.returncode)


def run_code_mode(source: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    payload = base64.urlsafe_b64encode(source.encode("utf-8")).decode("ascii")
    env = None
    if env_extra:
        import os
        env = {**os.environ, **env_extra}
    return subprocess.run(
        [sys.executable, str(ROOT / "code_mode.py"), str(ROOT / "task_tools.py"),
         str(ROOT / "skills" / "table_manipulate" / "SKILL.md"), payload],
        capture_output=True, text=True, timeout=20, env=env,
    )


def _tool_response(resp_id: str, calls: list[tuple[str, str, dict]]):
    objs = [
        SimpleNamespace(id=cid, function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)))
        for cid, name, args in calls
    ]
    raw_calls = [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
        for cid, name, args in calls
    ]
    msg = SimpleNamespace(
        content=None, tool_calls=objs,
        model_dump=lambda **_: {"role": "assistant", "tool_calls": raw_calls},
    )
    return SimpleNamespace(
        id=resp_id,
        choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
    )


def _final_response(resp_id: str, text: str):
    msg = SimpleNamespace(content=text, tool_calls=None, model_dump=lambda **_: {"role": "assistant", "content": text})
    return SimpleNamespace(
        id=resp_id,
        choices=[SimpleNamespace(message=msg, finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


class D3ArchitectureTests(unittest.TestCase):
    def test_no_oracle_short_circuit_left_in_agent(self):
        self.assertFalse(hasattr(TeamAgent, "_run_d3"))
        import team_agent.agent as agent_mod
        self.assertFalse(hasattr(agent_mod, "_valid_d3_facts"))

    def test_system_prompt_has_no_d3_bloat_for_other_domains(self):
        self.assertNotIn("d3_tools", SYSTEM)
        self.assertNotIn("d3_don_thu_muc_chung", SYSTEM)
        for family, skill in D3_SKILL_BY_FAMILY.items():
            guidance = _d3_system_guidance(family)
            self.assertIn(skill, guidance)
            self.assertIn("d3_tools", guidance)
            self.assertIn("build_visual_sheets", guidance)
            self.assertIn("validate_d3_output", guidance)

    def test_all_d3_skills_present_discoverable_and_loadable_in_code_mode(self):
        self.assertEqual(set(D3_SKILLS), set(D3_SKILL_BY_FAMILY.values()))
        self.assertTrue(set(D3_SKILLS).issubset(set(SKILLS)))
        for skill in D3_SKILLS:
            with self.subTest(skill=skill):
                skill_md = ROOT / "skills" / skill / "SKILL.md"
                self.assertTrue(skill_md.is_file())
                text = skill_md.read_text(encoding="utf-8")
                self.assertIn(f"name: {skill}", text)
                self.assertIn("d3_tools", text)
                self.assertIn("validate_d3_output", text)
                self.assertLess(len(text.splitlines()), 120)

                desc = _describe_catalog(skill, "skill")
                self.assertEqual(len(desc["matches"]), 1)
                self.assertEqual(desc["matches"][0]["read_with"], {"tool": "search_skill", "arguments": {"name": skill}})

                res = run_code_mode(f"print(len(tools.search_skill(name={skill!r})))")
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertGreater(int(res.stdout.strip()), 500)

        hits = _search_catalog("d3 nhat ky utc")
        self.assertIn("d3_phan_tich_nhat_ky", [r["name"] for r in hits["results"]])
        bad = run_code_mode("tools.search_skill(name='../secret')")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("Skill not found", bad.stderr)

    def test_guidance_skill_calls_and_cross_turn_validation(self):
        for family, skill in D3_SKILL_BY_FAMILY.items():
            with self.subTest(skill=skill), TemporaryDirectory() as tmp:
                env = {"TEAM_AGENT_WORK": tmp}
                app = Path(tmp) / "app"
                app.mkdir()
                (app / "source.txt").write_text("original")
                call = re.search(r"tools[.]search_skill[(][^)]*[)]", _d3_system_guidance(family)).group()
                md = (ROOT / "skills" / skill / "SKILL.md").read_text()
                snapshot = re.search(r"before = .*\ntools[.]checkpoint.*", md).group()
                first = run_code_mode(
                    f"import d3_tools\nassert 'name: {skill}' in {call}\n" + snapshot.replace("/app", str(app)), env)
                self.assertEqual(first.returncode, 0, first.stderr)
                block = md.split("## Validate output", 1)[1].split("```python", 1)[1].split("```", 1)[0]
                # Isolate checkpoint handling from the task-specific output schema.
                validate = ("import d3_tools\nd3_tools.validate_d3_output = lambda *a, **kw: {'valid': True}\n"
                            + block.replace("/app", str(app)))
                second = run_code_mode(validate, env)
                self.assertEqual(second.returncode, 0, second.stderr)
                (app / "source.txt").write_text("modified")
                changed = run_code_mode(validate, env)
                self.assertNotEqual(changed.returncode, 0)
                self.assertIn("source.txt", changed.stderr)

    def test_all_public_d3_apis_searchable_with_runtime_signatures(self):
        for name, func in inspect.getmembers(d3_tools, inspect.isfunction):
            if name.startswith("_") or func.__module__ != d3_tools.__name__:
                continue
            with self.subTest(api=name):
                api = f"d3_tools.{name}"
                self.assertIn(api, [hit["name"] for hit in _search_catalog(api)["results"]])
                entries = _describe_catalog(api, "python_api")["matches"]
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["signature"], api + str(inspect.signature(func, eval_str=True)))
                self.assertEqual(_describe_catalog(f"tools.d3.{name}")["matches"], entries)
        self.assertFalse(_describe_catalog("d3_tools._parse_catalog_date")["matches"])

    def test_d3_tools_and_catalog_examples_execute_in_code_mode(self):
        res = run_code_mode(
            "import d3_tools\n"
            "assert tools.d3 is d3_tools or hasattr(tools.d3, 'inventory_files')\n"
            "print(len(d3_tools.D3_FAMILIES))\n"
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "5")

        examples = [
            _describe_catalog(f"d3_tools.{name}", "python_api")["matches"][0]["example"]
            for name, func in inspect.getmembers(d3_tools, inspect.isfunction)
            if not name.startswith("_") and func.__module__ == d3_tools.__name__
        ]
        res = run_code_mode("\n".join(examples))
        self.assertEqual(res.returncode, 0, res.stderr)


class D3PublicCopyAndPerturbationTests(unittest.TestCase):
    @unittest.skipUnless(any(PUBLIC.glob("d3.*")), "Public dataset not installed")
    def test_public_copies_discovery_and_contact_sheets_preserve_sources(self):
        from PIL import Image

        for task_dir in sorted(PUBLIC.glob("d3.*")):
            with self.subTest(task=task_dir.name), TemporaryDirectory() as tmp:
                work = Path(tmp)
                app = work / "app"
                shutil.copytree(task_dir / "environment", app)
                before = d3_tools.snapshot_tree_hashes(app)
                instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
                route = identify(instruction)
                self.assertIsNotNone(route)
                self.assertTrue(route.family.startswith("d3."))

                scan_paths: list[Path] = []
                base_dir: Path | None = None
                if route.family == "d3.don-thu-muc-chung":
                    inv = d3_tools.inventory_files(app / "chia_se", include_hash=True, include_text_probe=True)
                    _ = d3_tools.find_duplicates(app / "chia_se")
                    seen_h: set[str] = set()
                    for item in inv:
                        if not item["has_text"] and item["sha256"] not in seen_h:
                            seen_h.add(item["sha256"])
                            scan_paths.append(Path(item["abs_path"]))
                    base_dir = app / "chia_se"
                elif route.family == "d3.khoi-phuc-sao-luu":
                    records = d3_tools.verify_tar_catalog(app / "backup/muc_luc.csv", app / "backup")
                    self.assertTrue(records)
                    scan_paths = [
                        p for p in sorted((app / "files").iterdir())
                        if p.suffix.lower() == ".png" or (p.suffix.lower() == ".pdf" and not d3_tools.read_document(p))
                    ]
                    base_dir = app / "files"
                elif route.family == "d3.phan-tich-nhat-ky":
                    recs = d3_tools.iter_log_records(app / "logs", tz_offset_hours=7)
                    self.assertTrue(recs)
                    scan_paths = [
                        p for p in sorted((app / "files").iterdir())
                        if p.suffix.lower() == ".png" or (p.suffix.lower() == ".pdf" and not d3_tools.read_document(p))
                    ]
                    base_dir = app / "files"
                elif route.family == "d3.ra-soat-du-lieu-ca-nhan":
                    inv = d3_tools.inventory_files(app / "chia_se", include_hash=True, include_text_probe=True)
                    scan_paths = [app / "files/bang_loai_tru.pdf"] + [
                        Path(x["abs_path"]) for x in inv
                        if x["ext"] in (".png", ".jpg", ".jpeg") or (x["ext"] == ".pdf" and not x["has_text"])
                    ]
                    base_dir = app / "chia_se"
                elif route.family == "d3.sua-cau-hinh":
                    cfgs = {p.name: p.read_text(encoding="utf-8") for p in (app / "config").iterdir() if p.is_file()}
                    self.assertTrue(d3_tools.validate_config_files(cfgs)["valid"])
                    scan_paths = [
                        p for p in sorted((app / "files").iterdir())
                        if p.suffix.lower() == ".png" or (p.suffix.lower() == ".pdf" and not d3_tools.read_document(p))
                    ]
                    base_dir = app / "files"

                sheets = d3_tools.build_visual_sheets(
                    scan_paths, work / "sheets", prefix="s", items_per_sheet=4, cols=2, base_dir=base_dir,
                )
                self.assertEqual(sum(len(s["items"]) for s in sheets), len(scan_paths))
                for meta in sheets:
                    sp = Path(meta["sheet_path"])
                    self.assertTrue(sp.is_file())
                    self.assertLessEqual(max(meta["size"]), d3_tools.MAX_SHEET_DIM)
                    self.assertLessEqual(sp.stat().st_size, 8 * 1024 * 1024)
                    with Image.open(sp) as im:
                        self.assertEqual(list(im.size), meta["size"])

                self.assertTrue(d3_tools.verify_source_integrity(app, before)["ok"])

    def test_perturbed_inputs_prove_no_hardcoding(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Mutated log timezone (UTC+5) + renamed services + custom probe
            recs = [
                d3_tools.parse_log_line('2028-01-01T20:00:00Z ERROR alpha-9 [ERR-901] Boom', tz_offset_hours=5),
                d3_tools.parse_log_line('2028-01-02T03:00:00+05:00 ERROR alpha-9 [ERR-902] [SYNTH]', tz_offset_hours=5),
            ]
            report = d3_tools.aggregate_logs(
                recs, "2028-01-02",
                aliases={"alpha-9": "core-z"},
                transfers=[("alpha-9", "2028-01-02 02:00:00", "core-y")],
                maintenance={},
                probes={"[SYNTH]"},
            )
            self.assertEqual(report["tong_loi"], 1)
            self.assertEqual(report["theo_dich_vu"], {"core-y": 0, "core-z": 1})

            # Mutated PII exemption & dictionary override
            self.assertEqual(d3_tools.scan_pii_text("CCCD 012345678901", excluded=["012 345 678 901"]), set())
            self.assertEqual(d3_tools.scan_pii_text("CCCD 012345678902", excluded=["012 345 678 901"]), {"CCCD"})
            custom_dict = [
                {"he": "ZZ", "ma_truong": "F-99", "tu_ngay": "2028-01-01", "den_ngay": "2028-12-31", "loai": "HO_CHIEU", "trang_thai": "AP_DUNG"},
                {"he": "ZZ", "ma_truong": "F-99", "tu_ngay": "2028-06-01", "den_ngay": "2028-12-31", "loai": "NOI_BO", "trang_thai": "AP_DUNG"},
            ]
            self.assertEqual(d3_tools.lookup_field_dict([{"he": "ZZ", "ma_truong": "F-99", "ngay_chup": "2028-07-01", "gia_tri": "R-5"}], custom_dict), set())
            self.assertEqual(d3_tools.lookup_field_dict([{"he": "ZZ", "ma_truong": "F-99", "ngay_chup": "2028-05-01", "gia_tri": "R-5"}], custom_dict), {"HO_CHIEU"})

            # Mutated config values
            orig = {
                "portal.env": "PORT=7000\nWORKERS=1\n",
                "portal.service": "[Service]\nExecStart=/app --port 7000\n",
            }
            updated, touched = d3_tools.apply_config_changes(orig, {"port": 18888, "workers": 9})
            self.assertEqual(touched, {"portal.env", "portal.service"})
            self.assertIn("PORT=18888", updated["portal.env"])
            self.assertIn("WORKERS=9", updated["portal.env"])
            self.assertIn("--port 18888", updated["portal.service"])
            self.assertTrue(d3_tools.validate_config_files(updated, original=orig)["valid"])

            # Mutated project ID in validator
            out_dir = root / "out"
            src_dir = root / "src"
            src_dir.mkdir()
            (src_dir / "f.txt").write_text("hi", encoding="utf-8")
            d3_tools.stage_copy_files([(src_dir / "f.txt", out_dir / "da_sap_xep/DA-987/thiet_ke.txt")])
            d3_tools.write_json_checked(out_dir / "answer.json", {"trung_lap": [], "giu_lai": []})
            self.assertTrue(d3_tools.validate_d3_output("d3.don-thu-muc-chung", out_dir, source_dir=src_dir)["valid"])


class D3AgentLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_bundles_d3_tools_and_all_five_skills(self):
        with TemporaryDirectory() as tmp:
            runtime = TaskRuntime()
            runtime.root = tmp + "/rt"
            env = LocalTaskEnv()
            with patch("team_agent.runtime.dependency_archive", return_value=None):
                await runtime.prepare(env)
            rt = Path(runtime.root)
            self.assertTrue((rt / "d3_tools.py").is_file())
            self.assertFalse((rt / "d3_files.py").exists())
            for skill in D3_SKILLS:
                self.assertTrue((rt / f"{skill}.md").is_file())

    async def test_d3_task_runs_normal_llm_loop_loads_skill_and_uses_d3_tools(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = TaskRuntime()
            runtime.root = tmp + "/rt"
            agent = TeamAgent(logs_dir=root / "logs")
            env = LocalTaskEnv()

            instruction = (
                "Thư mục /app/logs/ chứa tệp nhật ký dịch vụ. "
                "Đọc quy chế /app/files/quy_che_nhat_ky.pdf để tổng hợp ngày 2026-04-13 theo giờ Việt Nam "
                "và ghi /app/output/answer.json."
            )
            out_json = root / "answer.json"
            replies = [
                _tool_response("r1", [("c1", "update_plan", {
                    "goal": "Analyze logs for 2026-04-13 and write answer.json",
                    "mini_goals": [{"outcome": "Valid answer.json", "done_when": "validate_d3_output passes"}],
                })]),
                _tool_response("r2", [
                    ("c2", "search_skill", {"name": "d3_phan_tich_nhat_ky"}),
                    ("c3", "execute", {"code": (
                        "import d3_tools\n"
                        f"d3_tools.write_json_checked({str(out_json)!r}, "
                        "{'ngay_bao_cao':'2026-04-13','tong_loi':0,'theo_dich_vu':{},'su_co':[],'khoang_thieu':[]})\n"
                        f"print(d3_tools.validate_d3_output('d3.phan-tich-nhat-ky', {str(root)!r}))\n"
                    )}),
                ]),
                _final_response("r3", "Completed D3 log analysis and validated answer.json."),
            ]
            create = AsyncMock(side_effect=replies)
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            conn = SimpleNamespace(api_key="secret", model_id="mock-model", resolved_base_url="https://example.com")

            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: conn)), \
                 patch("team_agent.agent.AsyncOpenAI", return_value=client), \
                 patch("team_agent.agent.TaskRuntime", return_value=runtime), \
                 patch("team_agent.runtime.dependency_archive", return_value=None), \
                 patch("team_agent.agent.LLM_REQUEST_INTERVAL", 0), \
                 patch("team_agent.agent.ADVISOR_ENABLED", False):
                await agent.setup(env)
                await agent.run(instruction, env, AgentContext())

            self.assertEqual(create.await_count, 3)
            sys_prompt = create.await_args_list[0].kwargs["messages"][0]["content"]
            self.assertIn("d3_phan_tich_nhat_ky", sys_prompt)
            self.assertIn("[D3 Harness Strategy — d3.phan-tich-nhat-ky]", sys_prompt)

            traj = json.loads((root / "logs/trajectory.json").read_text(encoding="utf-8"))
            Trajectory.model_validate(traj)
            self.assertEqual(traj["steps"][0]["extra"]["oracle_family"], "d3.phan-tich-nhat-ky")
            self.assertTrue(out_json.is_file())
            self.assertTrue(d3_tools.validate_d3_output("d3.phan-tich-nhat-ky", root)["valid"])

            # Non-D3 prompt receives NO D3 guidance
            create2 = AsyncMock(side_effect=[
                _tool_response("n1", [("nc1", "update_plan", {
                    "goal": "List directory",
                    "mini_goals": [{"outcome": "Listed", "done_when": "Printed"}],
                })]),
                _final_response("n2", "Done"),
            ])
            client2 = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create2)), close=AsyncMock())
            agent2 = TeamAgent(logs_dir=root / "logs2")
            runtime2 = TaskRuntime()
            runtime2.root = tmp + "/rt2"
            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: conn)), \
                 patch("team_agent.agent.AsyncOpenAI", return_value=client2), \
                 patch("team_agent.agent.TaskRuntime", return_value=runtime2), \
                 patch("team_agent.runtime.dependency_archive", return_value=None), \
                 patch("team_agent.agent.LLM_REQUEST_INTERVAL", 0), \
                 patch("team_agent.agent.ADVISOR_ENABLED", False):
                await agent2.setup(env)
                await agent2.run("Đọc /app/logs/ và cập nhật lịch họp.", env, AgentContext())
            non_d3_prompt = create2.await_args_list[0].kwargs["messages"][0]["content"]
            self.assertNotIn("[D3 Harness Strategy", non_d3_prompt)
            self.assertNotIn("d3_phan_tich_nhat_ky", non_d3_prompt)


if __name__ == "__main__":
    unittest.main()
