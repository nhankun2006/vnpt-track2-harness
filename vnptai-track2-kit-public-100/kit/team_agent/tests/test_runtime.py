"""Exercise real helper uploads in a disposable task directory without a model."""
import asyncio
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from team_agent.agent import TeamAgent, _describe_catalog
from team_agent.guidance import feedback
from team_agent.runtime import TaskRuntime
from team_agent.workspace import Workspace
from team_agent import task_tools


class LocalTask:
    def __init__(self):
        self.uploads = []

    async def upload_file(self, source, target):
        self.uploads.append(target)
        shutil.copyfile(source, target)

    async def exec(self, command, timeout_sec):
        proc = await asyncio.create_subprocess_shell(
            command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout_sec)
        return SimpleNamespace(stdout=out.decode(), stderr=err.decode(), return_code=proc.returncode)


class RuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_upload_once_and_reuse_across_python_processes(self):
        with tempfile.TemporaryDirectory() as folder:
            env = LocalTask()
            agent = TeamAgent(logs_dir=Path(folder))
            runtime = TaskRuntime()
            runtime.root = folder + "/runtime"
            with patch("team_agent.agent.TaskRuntime", return_value=runtime), \
                 patch("team_agent.runtime.dependency_archive", return_value=None):
                await agent.setup(env)
            self.assertEqual(len(env.uploads), 1)

            async def evaluate(code):
                result, _ = await agent._tool('execute', json.dumps({'code': code}), env, 10)
                return result

            self.assertIn("exit_code: 0", await evaluate("""
import tools
from tools import checkpoint
from oracle_interviews import solve
import d1_tools
assert len(d1_tools.D1_FAMILIES) == 4
assert solve({}, 2) == {}
assert 'batch_html' in tools.search_skill(name='batch_processing')
import d5_screen
assert 'd5_screen.capture' in tools.search_skill(name='d5_desktop')
import oracle_duyet_phieu_chi_gui as gui_shim
assert gui_shim.click is d1_tools.gui_click and gui_shim.desktop is d1_tools.gui_desktop_batch
assert not hasattr(gui_shim, 'Review') and not hasattr(gui_shim, 'PROMPT')
checkpoint('partial', {'rows': 4})
tools.save_script('calc', "value = tools.restore('partial')['rows'] * 2")
"""))
            self.assertIn("stdout:\n8", await evaluate("print(tools.run_script('calc')['value'])"))
            error = await evaluate("a,b=(1,2,3)\nprint(a+b)")
            self.assertIn("too many values to unpack", error)
            fixed = await evaluate("tools.patch_script('failed','a,b=', 'a,b,c=')\ntools.run_script('failed')")
            self.assertIn("stdout:\n3", fixed)
            text = await evaluate("print('x' * 10000)")
            self.assertLess(len(text), 2000)
            path = text.split("Full stdout: ")[1].split(". Aggregate")[0]
            self.assertEqual(len(Path(path).read_text().strip()), 10000)
            self.assertEqual(len(env.uploads), 1)

    async def test_dependency_archive_and_probe(self):
        import tarfile
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "fixture.tar.gz"
            source = Path(folder) / "test_module.py"
            source.write_text("value = 123")
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(source, arcname="test_module.py")
            runtime = TaskRuntime()
            runtime.root = folder + "/bootstrap"
            env = LocalTask()
            with patch("team_agent.runtime.dependency_archive", return_value=archive), \
                 patch("team_agent.runtime.IMPORTS", ("test_module", "module_not_installed_xyz")):
                await runtime.prepare(env)
            self.assertTrue(runtime.bundled)
            self.assertEqual(runtime.libraries, ["test_module"])
            self.assertEqual(len(env.uploads), 2)
            self.assertTrue((Path(runtime.root) / "batch_processing.md").exists())


class WorkspaceTest(unittest.TestCase):
    def test_batch_deduplicates_and_only_resumes_failed_links(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Workspace(folder, task_tools)
            path = Path(folder) / "saved.json"
            path.write_text("{}")
            meta = {"output_path": str(path)}
            options = dict(page_url="http://example.test/list", hrefs=["/a", "/a#title", "/b"], cache="items")
            with patch.object(task_tools, "inspect_html", side_effect=[meta, OSError(), meta]) as read:
                pages, failed = work.batch_html(**options)
                self.assertEqual(list(pages), ["http://example.test/a"])
                self.assertIn("http://example.test/b", failed)
                pages, failed = work.batch_html(**options)
                self.assertEqual(len(pages), 2)
                self.assertFalse(failed)
                self.assertEqual(read.call_count, 3)
                self.assertFalse(read.call_args.kwargs["follow_redirects"])
                with self.assertRaises(ValueError):
                    work.batch_html(page_url=options["page_url"], hrefs=["//other.test/b"], cookie_file="session")
                self.assertEqual(read.call_count, 3)

    def test_bad_patch_preserves_previous_script(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Workspace(folder, task_tools)
            work.save_script("calc", "v = 3 + 3")
            with self.assertRaises(ValueError):
                work.patch_script("calc", "3", "2")
            with self.assertRaises(SyntaxError):
                work.patch_script("calc", "+", "(")
            self.assertEqual(work.read_script("calc"), "v = 3 + 3")
            with self.assertRaises(ValueError):
                work.checkpoint("../escape", {})

    def test_guidance_detects_repeated_errors_and_pages(self):
        def step(name, result="", **args):
            return {"tool_calls": [{"name": name, "arguments": json.dumps(args), "result": result}]}
        a = step("inspect_html", url="http://site.test/orders/1")
        b = step("execute", code="tools.inspect_html(url='http://site.test/orders/2')")
        orders = step("inspect_html", url="http://site.test/admin/orders")
        users = step("inspect_html", url="http://site.test/admin/users")
        self.assertEqual(feedback([orders, users]), (None, None))
        self.assertEqual(feedback([a, a]), (None, None))
        self.assertEqual(feedback([a, b])[0], "batch")
        self.assertEqual(feedback([a, {**b, "guidance": "batch"}, a]), (None, None))
        error = "exit_code: 1\nValueError: too many values to unpack (expected 3)\nstderr:\n"
        tip, text = feedback([step("execute", error, code="x"), step("execute", error, code="y")])
        self.assertEqual(tip, "repeat_error")
        self.assertIn("tuple arity", text)
        self.assertTrue(_describe_catalog('batch_processing', 'skill')['matches'])
        self.assertTrue(_describe_catalog('batch_html', 'python_api')['matches'])

    def test_warn_only_about_repeated_literal_arithmetic(self):
        def classify(source):
            return feedback([dict(tool_calls=[dict(name="execute", arguments=json.dumps({"code": source}))])])[0]

        manual = "\n".join(f"totals['item{i}'] = totals.get('item{i}',0) + 3" for i in range(6))
        self.assertEqual(classify(manual), "manual_totals")
        self.assertIsNone(classify("for key, value in rows: totals[key] += value"))

    def test_long_html_preview_keeps_result_and_pagination_on_disk(self):
        output = dict(items=["x" * 2500], section="rows", total=2, next_offset=1)
        summary = task_tools._inline_html(output)
        path = Path(summary["result_path"])
        self.addCleanup(path.unlink)
        self.assertEqual(json.loads(path.read_text()), output)
        self.assertEqual(summary["next_offset"], 1)
        self.assertLess(len(json.dumps(summary)), 1000)
        snapshot = dict(output_path="snapshot.json", content="x" * 2000)
        self.assertIs(task_tools._inline_html(snapshot), snapshot)
