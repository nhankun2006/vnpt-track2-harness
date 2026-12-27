import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
import httpx
import openai
from team_agent.agent import TeamAgent, _trim_history


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_loop_and_trajectory(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            call = SimpleNamespace(id="call-1", function=SimpleNamespace(name="run_shell", arguments='{"command":"echo hello"}'))
            first = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {"role": "assistant", "content": None, "tool_calls": [{"id": "call-1", "type": "function", "function": {"name": "run_shell", "arguments": '{"command":"echo hello"}'}}]})
            last = SimpleNamespace(content="Done", tool_calls=None, model_dump=lambda **_: {"role": "assistant", "content": "Done"})
            def response(id, message, reason):
                return SimpleNamespace(id=id, choices=[SimpleNamespace(message=message, finish_reason=reason)], usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2))
            create = AsyncMock(side_effect=[response("r1", first, "tool_calls"), response("r2", last, "stop")])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            env = SimpleNamespace(exec=AsyncMock(return_value=ExecResult(stdout="hello\n", stderr="", return_code=0)))
            connection = SimpleNamespace(api_key="secret", model_id="model", resolved_base_url="https://example.com")
            context = AgentContext()
            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: connection)), patch("team_agent.agent.AsyncOpenAI", return_value=client):
                await agent.setup(env)
                await agent.run("test", env, context)
            env.exec.assert_awaited_once()
            self.assertEqual(context.n_input_tokens, 6)
            steps = json.loads((Path(folder) / "trajectory.json").read_text())["steps"]
            self.assertEqual([step["response_id"] for step in steps], ["r1", "r2"])
            self.assertIn("hello", steps[0]["tool_calls"][0]["result"])
            for step in steps:
                self.assertLessEqual(datetime.fromisoformat(step["started_at"]), datetime.fromisoformat(step["finished_at"]))
                self.assertGreaterEqual(step["duration_ms"], 0)
                self.assertEqual(step["usage"]["prompt_tokens"], 3)
            tool = steps[0]["tool_calls"][0]
            self.assertLessEqual(datetime.fromisoformat(tool["started_at"]), datetime.fromisoformat(tool["finished_at"]))
            self.assertGreaterEqual(tool["duration_ms"], 0)
            self.assertEqual(create.await_args_list[1].kwargs["messages"][-2]["tool_call_id"], "call-1")

    async def test_rate_limit_is_logged_and_propagated(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            response = httpx.Response(429, headers={"retry-after": "12"}, request=httpx.Request("POST", "https://example.com"))
            error = openai.RateLimitError("limited", response=response, body=None)
            create = AsyncMock(side_effect=error)
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key="secret", model_id="model", resolved_base_url="https://example.com")
            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: connection)), patch("team_agent.agent.AsyncOpenAI", return_value=client):
                await agent.setup(SimpleNamespace())
                with self.assertRaises(openai.RateLimitError):
                    await agent.run("test", SimpleNamespace(), AgentContext())
            entry = json.loads((Path(folder) / "trajectory.json").read_text())["steps"][0]
            self.assertEqual(entry["error"], {"type": "RateLimitError", "status_code": 429, "retry_after": "12"})
            self.assertIsNone(entry["response_id"])
            self.assertIn("finished_at", entry)
            self.assertGreaterEqual(entry["duration_ms"], 0)

    async def test_invalid_arguments_are_returned_to_model(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            result, image = await agent._tool("run_shell", "{", SimpleNamespace(), 10)
            self.assertIn("Invalid tool arguments", result)
            self.assertIsNone(image)

    def test_history_trimming_keeps_tool_exchange_together(self):
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        messages.extend([{"role": "assistant", "content": "a" * 120001}, {"role": "tool", "content": "old", "tool_call_id": "1"}, {"role": "assistant", "content": "latest"}, {"role": "tool", "content": "new", "tool_call_id": "2"}])
        _trim_history(messages)
        self.assertEqual([m.get("content") for m in messages], ["system", "task", "latest", "new"])


if __name__ == "__main__":
    unittest.main()
