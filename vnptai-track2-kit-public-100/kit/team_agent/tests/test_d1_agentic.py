"""Integration tests for the 4-layer D1 Agentic Harness architecture."""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory

from team_agent import d1_tools
from team_agent.agent import (
    D1_SKILL_BY_FAMILY,
    SYSTEM,
    TeamAgent,
    _d1_system_guidance,
    _describe_catalog,
    _search_catalog,
)
from team_agent.oracle_routes import identify
from team_agent.runtime import D1_SKILLS, SKILLS, TaskRuntime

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


class D1ArchitectureTests(unittest.TestCase):
    def test_no_legacy_d1_oracle_short_circuits_or_files_remain(self):
        for attr in ("_run_prices", "_warehouse", "_vouchers"):
            self.assertFalse(hasattr(TeamAgent, attr), attr)
        for removed in (
            "oracle_prices.py",
            "oracle_dieu_chinh_ton_kho.py",
            "oracle_nhap_kho_theo_giao_hang.py",
            "oracle_duyet_phieu_chi_gui.py",
            "price_shop.py",
            "warehouse.py",
        ):
            self.assertFalse((ROOT / removed).exists(), removed)

    def test_system_prompt_has_no_d1_bloat_for_other_domains(self):
        self.assertNotIn("d1_tools", SYSTEM)
        self.assertNotIn("d1_cap_nhat_gia_hang_loat", SYSTEM)
        self.assertNotIn("xac_nhan=1", SYSTEM)
        for family, skill in D1_SKILL_BY_FAMILY.items():
            guidance = _d1_system_guidance(family)
            self.assertIn(skill, guidance)
            self.assertIn("d1_tools", guidance)
            self.assertIn("validate_d1_output", guidance)
            if family == "d1.duyet-phieu-chi-gui":
                self.assertIn("/app/.gui_token", guidance)
                self.assertIn("mark_pdf_opened", guidance)
            else:
                self.assertIn("/app/.session", guidance)
                self.assertIn("submit_form", guidance)

    def test_all_d1_skills_present_discoverable_and_loadable_in_code_mode(self):
        self.assertEqual(set(D1_SKILLS), set(D1_SKILL_BY_FAMILY.values()))
        self.assertTrue(set(D1_SKILLS).issubset(set(SKILLS)))
        for skill in D1_SKILLS:
            with self.subTest(skill=skill):
                skill_md = ROOT / "skills" / skill / "SKILL.md"
                self.assertTrue(skill_md.is_file())
                text = skill_md.read_text(encoding="utf-8")
                self.assertIn(f"name: {skill}", text)
                self.assertIn("d1_tools", text)
                self.assertIn("validate_d1_output", text)
                self.assertLess(len(text.splitlines()), 130)

                desc = _describe_catalog(skill, "skill")
                self.assertEqual(len(desc["matches"]), 1)
                self.assertEqual(desc["matches"][0]["read_with"], {"tool": "search_skill", "arguments": {"name": skill}})

                res = run_code_mode(f"print(len(tools.search_skill(name={skill!r})))")
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertGreater(int(res.stdout.strip()), 500)

        self.assertIn("d1_dieu_chinh_ton_kho", [r["name"] for r in _search_catalog("d1 kiem ke giu ho")["results"]])
        self.assertIn("d1_duyet_phieu_chi_gui", [r["name"] for r in _search_catalog("d1 gui phieu chi")["results"]])

    def test_all_public_d1_apis_searchable_and_examples_execute(self):
        examples = []
        for name, func in inspect.getmembers(d1_tools, inspect.isfunction):
            if name.startswith("_") or func.__module__ != d1_tools.__name__:
                continue
            with self.subTest(api=name):
                api = f"d1_tools.{name}"
                self.assertIn(api, [hit["name"] for hit in _search_catalog(api)["results"]])
                entries = _describe_catalog(api, "python_api")["matches"]
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["signature"], api + str(inspect.signature(func, eval_str=True)))
                self.assertEqual(_describe_catalog(f"tools.d1.{name}")["matches"], entries)
                examples.append(entries[0]["example"])
        self.assertFalse(_describe_catalog("d1_tools._norm_key")["matches"])

        res = run_code_mode(
            "import d1_tools\n"
            "assert tools.d1 is d1_tools or hasattr(tools.d1, 'erp_client')\n"
            "print(len(d1_tools.D1_FAMILIES))\n"
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "4")

        res = run_code_mode("\n".join(examples))
        self.assertEqual(res.returncode, 0, res.stderr)


class D1PublicCopyAndPerturbationTests(unittest.TestCase):
    @unittest.skipUnless(any(PUBLIC.glob("d1.*")), "Public dataset not installed")
    def test_public_copies_read_policies_build_views_and_preserve_sources(self):
        for task_dir in sorted(PUBLIC.glob("d1.*")):
            with self.subTest(task=task_dir.name), TemporaryDirectory() as tmp:
                work = Path(tmp)
                env_copy = work / "env"
                shutil.copytree(task_dir / "environment", env_copy)
                before = d1_tools.snapshot_hashes(env_copy)
                instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
                route = identify(instruction)
                self.assertIsNotNone(route)
                self.assertTrue(route.family.startswith("d1."))

                for pdf_path in sorted(env_copy.rglob("quy_*.pdf")):
                    parsed = d1_tools.read_pdf_text(pdf_path)
                    self.assertTrue(parsed["has_text"], pdf_path)

                pngs = sorted((env_copy / "files").rglob("*.png")) if (env_copy / "files").is_dir() else []
                if pngs:
                    preset = (
                        "stocktake" if route.family == "d1.dieu-chinh-ton-kho"
                        else "delivery_note" if route.family == "d1.nhap-kho-theo-giao-hang"
                        else "table_bands"
                    )
                    views = d1_tools.prepare_document_views(pngs, work / "views", preset=preset, scale=1.2)
                    self.assertEqual(len(views), len(pngs))
                    for view in views:
                        for meta in view["crops"].values():
                            self.assertTrue(Path(meta["path"]).is_file())
                            self.assertLessEqual(max(meta["size"]), d1_tools.MAX_SHEET_DIM)

                self.assertTrue(d1_tools.verify_files_untouched(env_copy, before)["ok"])

    def test_perturbed_data_proves_no_hardcoding(self):
        # Arbitrary changed SKUs, notes, refs, quantities — zero dependency on public IDs
        counts = d1_tools.clean_count_rows([
            ["STT", "Mã hàng", "Số đếm", "Ghi chú"],
            [1, "ZZ-9901", "1.250", ""],
            [2, "ZZ-9902", 8, "hàng giữ hộ đối tác Omega"],
        ])
        self.assertTrue(counts["valid"])
        self.assertEqual(counts["rows"][0]["qty"], 1250)
        self.assertEqual(counts["rows"][1]["sku"], "ZZ-9902")

        notes = d1_tools.normalize_delivery_notes([
            {"notes": [{"ref": "X-900", "vendor": "Cty Z", "tax": "0099887766", "final": True, "lines": [["DMH-9999", "ZZ-1", 40, 3]]}]},
            {"notes": [{"ref": "X-901", "vendor": "Cty Z", "tax": "0099887766", "final": False, "lines": [["DMH-9999", "ZZ-2", 12, ""]]}]},
        ], expected_count=2)
        self.assertTrue(notes["valid"])
        self.assertEqual(notes["notes"][0]["tax"], "0099887766")


class D1AgentLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_bundles_d1_tools_and_skills_without_legacy_oracles(self):
        with TemporaryDirectory() as tmp:
            runtime = TaskRuntime()
            runtime.root = tmp + "/rt"
            env = LocalTaskEnv()
            with patch("team_agent.runtime.dependency_archive", return_value=None):
                await runtime.prepare(env)
            rt = Path(runtime.root)
            self.assertTrue((rt / "d1_tools.py").is_file())
            for legacy in (
                "oracle_prices.py",
                "oracle_dieu_chinh_ton_kho.py",
                "oracle_nhap_kho_theo_giao_hang.py",
                "oracle_duyet_phieu_chi_gui.py",
                "price_shop.py",
                "warehouse.py",
            ):
                self.assertFalse((rt / legacy).exists(), legacy)
            for skill in D1_SKILLS:
                self.assertTrue((rt / f"{skill}.md").is_file())

    async def test_d1_web_erp_loop_with_quan_ly_2step_confirm_and_isolation(self):
        db = {"SP900001": {"cost": 10000, "price": 12000}}

        class ConfirmHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                raw = json.dumps(db).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8")).items()}
                if form.get("xac_nhan") != "1":
                    body = (
                        "<title>Xác nhận thao tác</title><form method='post' action='/quan-ly/hang-hoa/doi-gia'>"
                        f"<input type='hidden' name='ma' value='{form['ma']}'>"
                        f"<input type='hidden' name='gia_nhap' value='{form['gia_nhap']}'>"
                        f"<input type='hidden' name='gia_ban' value='{form['gia_ban']}'>"
                        "<input type='hidden' name='xac_nhan' value='1'></form>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                db[form["ma"]] = {"cost": int(form["gia_nhap"]), "price": int(form["gia_ban"])}
                self.send_response(303)
                self.send_header("Location", "/quan-ly/hang-hoa/xem?ma=" + form["ma"])
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), ConfirmHandler)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                cookie_file = root / ".session"
                cookie_file.write_text("session=mock", encoding="utf-8")
                out_json = root / "answer.json"
                runtime = TaskRuntime()
                runtime.root = tmp + "/rt"
                agent = TeamAgent(logs_dir=root / "logs")
                env = LocalTaskEnv()

                instruction = (
                    "Hãy cập nhật giá nhập và giá bán của các mặt hàng trên trang quản trị "
                    "theo quy_che_dinh_gia_ban.pdf; xuất da_doi_gia_ban và giu_gia_ban."
                )
                replies = [
                    _tool_response("r1", [("c1", "update_plan", {
                        "goal": "Update price on /quan-ly with confirmation and verify",
                        "mini_goals": [{"outcome": "Updated and verified", "done_when": "DB and answer.json match"}],
                    })]),
                    _tool_response("r2", [
                        ("c2", "search_skill", {"name": "d1_cap_nhat_gia_hang_loat"}),
                        ("c3", "execute", {"code": (
                            "import d1_tools\n"
                            f"with d1_tools.erp_client({url + '/quan-ly'!r}, {str(cookie_file)!r}) as c:\n"
                            "    res = c.submit_form('/quan-ly/hang-hoa/doi-gia', {'ma':'SP900001','gia_nhap':15000,'gia_ban':19000})\n"
                            "    assert res['confirmed'] and res['committed']\n"
                            "    after = c.get('/state')['json']\n"
                            "    assert after['SP900001'] == {'cost': 15000, 'price': 19000}\n"
                            f"d1_tools.write_json_checked({str(out_json)!r}, {{'da_doi_gia_ban':['SP900001'],'giu_gia_ban':[]}})\n"
                            f"print(d1_tools.validate_d1_output('d1.cap-nhat-gia-hang-loat', {str(out_json)!r}))\n"
                        )}),
                    ]),
                    _final_response("r3", "Updated SP900001 with 2-step confirmation and verified answer.json."),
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

                self.assertEqual(db["SP900001"], {"cost": 15000, "price": 19000})
                sys_prompt = create.await_args_list[0].kwargs["messages"][0]["content"]
                self.assertIn("[D1 Harness Strategy — d1.cap-nhat-gia-hang-loat", sys_prompt)
                traj = json.loads((root / "logs/trajectory.json").read_text(encoding="utf-8"))
                Trajectory.model_validate(traj)
                self.assertEqual(traj["steps"][0]["extra"]["oracle_family"], "d1.cap-nhat-gia-hang-loat")
                self.assertTrue(d1_tools.validate_d1_output("d1.cap-nhat-gia-hang-loat", out_json)["valid"])

                # Non-D1 prompt receives NO D1 guidance
                create2 = AsyncMock(side_effect=[
                    _tool_response("n1", [("nc1", "update_plan", {
                        "goal": "List files",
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
                    await agent2.run("Liệt kê /app/files.", env, AgentContext())
                non_d1_prompt = create2.await_args_list[0].kwargs["messages"][0]["content"]
                self.assertNotIn("[D1 Harness Strategy", non_d1_prompt)
                self.assertNotIn("d1_cap_nhat_gia_hang_loat", non_d1_prompt)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    async def test_d1_gui_loop_uses_guidance_and_normal_agent_orchestration(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_json = root / "answer.json"
            runtime = TaskRuntime()
            runtime.root = tmp + "/rt"
            agent = TeamAgent(logs_dir=root / "logs")
            env = LocalTaskEnv()
            instruction = (
                "Hãy xử lý tất cả phiếu chi của Phòng Kinh doanh đang chờ duyệt trên "
                "http://gui.local:8000 (token ở /app/.gui_token), duyệt phiếu chi và ghi /app/output/answer.json."
            )
            replies = [
                _tool_response("g1", [("c1", "update_plan", {
                    "goal": "Review pending vouchers on GUI",
                    "mini_goals": [{"outcome": "All reviewed", "done_when": "answer.json valid"}],
                })]),
                _tool_response("g2", [
                    ("c2", "search_skill", {"name": "d1_duyet_phieu_chi_gui"}),
                    ("c3", "execute", {"code": (
                        "import d1_tools\n"
                        f"d1_tools.write_json_checked({str(out_json)!r}, "
                        "{'da_duyet':['PC-101'],'tu_choi':{'PC-102':'THIEU_CHU_KY'},'tong_tien_duyet':2500000})\n"
                        f"print(d1_tools.validate_d1_output('d1.duyet-phieu-chi-gui', {str(out_json)!r}))\n"
                    )}),
                ]),
                _final_response("g3", "Reviewed vouchers and validated answer.json."),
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

            sys_prompt = create.await_args_list[0].kwargs["messages"][0]["content"]
            self.assertIn("[D1 Harness Strategy — d1.duyet-phieu-chi-gui", sys_prompt)
            self.assertIn("/app/.gui_token", sys_prompt)
            traj = json.loads((root / "logs/trajectory.json").read_text(encoding="utf-8"))
            Trajectory.model_validate(traj)
            self.assertEqual(traj["steps"][0]["extra"]["oracle_family"], "d1.duyet-phieu-chi-gui")


if __name__ == "__main__":
    unittest.main()
