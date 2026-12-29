import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory
import httpx
import openai
from openai.types.chat import ChatCompletion
from team_agent.agent import TeamAgent, _advisor_trigger, _credential_paths, _trim_history, _RequestCoordinator, _rate_limit_delay, _retry_after_seconds, _response_diagnostics, COMPACT_TOOL_CHARS, COMPACT_ERROR_CHARS, MAX_ERROR_BODY_CHARS


def read_trajectory(folder):
    """Validate the saved ATIF and expose the model records to legacy behavior assertions."""
    data = json.loads((Path(folder) / 'trajectory.json').read_text())
    Trajectory.model_validate(data)
    records = []
    for step in data['steps']:
        if step['source'] != 'agent' or step.get('extra', {}).get('kind') == 'advisor':
            continue
        record = dict(step.get('extra') or {})
        record['content'] = step['message']
        if 'metrics' in step:
            record['usage'] = {k: v for k, v in step['metrics'].items() if k != 'extra'}
        record['tool_calls'] = []
        observations = {r['source_call_id']: r['content'] for r in step.get('observation', {}).get('results', [])}
        for call in step.get('tool_calls', []):
            detail = dict(call.get('extra') or {})
            detail.update({'id': call['tool_call_id'], 'name': call['function_name'], 'arguments': detail.pop('raw_arguments', call['arguments'])})
            if call['tool_call_id'] in observations:
                detail['result'] = observations[call['tool_call_id']]
            record['tool_calls'].append(detail)
        records.append(record)
    return {**data.get('extra', {}), 'steps': records}


def plan_response():
    arguments = json.dumps({"goal": "Complete the user task", "mini_goals": [{"outcome": "Verified deliverable", "done_when": "Required output passes checks"}]})
    call = SimpleNamespace(id="plan-1", function=SimpleNamespace(name="update_plan", arguments=arguments))
    message = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {
        "role": "assistant", "tool_calls": [{"id": "plan-1", "type": "function", "function": {"name": "update_plan", "arguments": arguments}}]})
    return SimpleNamespace(id="plan", choices=[SimpleNamespace(message=message, finish_reason="tool_calls")], usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2))


def advice_response(text):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(id='advisor', choices=[SimpleNamespace(message=message, finish_reason='stop')], usage=None)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Tool dispatch tests isolate setup. The real uploads run in test_runtime.
        runtime = patch("team_agent.agent.TaskRuntime.prepare", new_callable=AsyncMock)
        runtime.start()
        self.addCleanup(runtime.stop)
        for target, value in [("LLM_REQUEST_INTERVAL", 0), ("LLM_RPM", 1000), ("LLM_TPM", 10000000), ("LLM_BACKOFF_BASE", 0), ("LLM_RATE_LIMIT_RETRIES", 0), ("ADVISOR_ENABLED", False)]:
            patcher = patch("team_agent.agent." + target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("team_agent.agent.random.uniform", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_credential_paths_require_explicit_file_and_context(self):
        instruction = ('cookie phiên ở `/app/.session`\n'
                       'desktop token at /app/.gui_token\n'
                       'unrelated file /app/.settings\n'
                       'input /app/files/document.pdf')
        self.assertEqual(_credential_paths(instruction), ['/app/.session', '/app/.gui_token'])

    def test_advisor_triggers_on_errors_repeats_and_undiscovered_tables(self):
        def call(name, args, result='exit_code: 0\nstdout:\n{}\nstderr:\n'):
            return {'name': name, 'arguments': json.dumps(args), 'result': result}
        self.assertEqual(_advisor_trigger([{'tool_calls': [call('execute', {}, 'exit_code: 1\nerror')]}]), 'tool_error')
        self.assertEqual(_advisor_trigger([{'tool_calls': [call('verify_evidence', {}, 'exit_code: 0\nstdout:\n{"passed": false}\nstderr:\n')]}]), 'failed_evidence_check')
        same = call('inspect_html', {'url': 'http://example.local', 'section': 'content'})
        self.assertEqual(_advisor_trigger([{'tool_calls': [same]}, {'tool_calls': [same]}]), 'repeated_tool_call')
        steps = [{'tool_calls': [call('inspect_html', {'url': 'http://example.local', 'section': s})]} for s in ('content', 'forms', 'tables')]
        self.assertEqual(_advisor_trigger(steps), 'table_discovery')
        self.assertEqual(_advisor_trigger([{'tool_calls': [call('read_file', {'path': '/app/data.csv'})]}]), 'table_discovery')
        inspect = call('execute', {'code': "tools.inspect_html(url=url, section='tables')"})
        self.assertEqual(_advisor_trigger([{'tool_calls': [inspect]}]), 'table_discovery')
        self.assertEqual(_advisor_trigger([{'tool_calls': [call('execute', {'code': "rows = json.load(f)"})]}]), 'table_discovery')
        steps.insert(0, {'tool_calls': [call('search', {'query': 'table'}, '{"results": []}')]})
        self.assertEqual(_advisor_trigger(steps), 'table_discovery')
        steps[0]['tool_calls'][0]['result'] = '{"results": [{"name": "read_file"}]}'
        self.assertEqual(_advisor_trigger(steps), 'table_discovery')
        steps[0]['tool_calls'][0]['result'] = '{"results": [{"name": "table_manipulate"}]}'
        self.assertEqual(_advisor_trigger(steps), 'table_discovery')
        steps.insert(0, {'tool_calls': [call('search_skill', {'name': 'table_manipulate'}, 'exit_code: 1\nerror')]})
        self.assertEqual(_advisor_trigger(steps), 'table_discovery')
        steps[0]['tool_calls'][0]['result'] = 'exit_code: 0\nstdout:\nSkill guidance\nstderr:\n'
        self.assertIsNone(_advisor_trigger(steps))

    async def test_advisor_is_non_gating_and_reviews_original_task(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            def actor(command, call_id):
                arguments = json.dumps({'command': command})
                call = SimpleNamespace(id=call_id, function=SimpleNamespace(name='run_shell', arguments=arguments))
                message = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function', 'function': {'name': 'run_shell', 'arguments': arguments}}]})
                return SimpleNamespace(id=call_id, choices=[SimpleNamespace(message=message, finish_reason='tool_calls')], usage=None)
            advice = SimpleNamespace(id='advisor', choices=[SimpleNamespace(message=SimpleNamespace(content='Try search for table rows; do not stop.'), finish_reason='stop')], usage=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), actor('bad', 'a'), advice, actor('retry', 'b'), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            env = SimpleNamespace(exec=AsyncMock(side_effect=[ExecResult(stdout='', stderr='error', return_code=1), ExecResult(stdout='ok', stderr='', return_code=0)]))
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.ADVISOR_ENABLED', True):
                await agent.setup(env)
                await agent.run('Count records in the original task', env, AgentContext())
            self.assertEqual(create.await_count, 5)
            advisor_messages = create.await_args_list[2].kwargs['messages']
            self.assertIn('ORIGINAL TASK', advisor_messages[0]['content'])
            payload = json.loads(advisor_messages[1]['content'])
            self.assertEqual(payload['original_task'], 'Count records in the original task')
            self.assertNotIn('Complete the user task', advisor_messages[1]['content'])
            self.assertTrue(any('Optional advisor suggestion:' in str(m.get('content')) for m in create.await_args_list[3].kwargs['messages']))
            data = json.loads((Path(folder) / 'trajectory.json').read_text())
            Trajectory.model_validate(data)
            advisor_step = next(s for s in data['steps'] if s.get('extra', {}).get('kind') == 'advisor')
            self.assertEqual(advisor_step['extra']['trigger'], 'tool_error')
            self.assertEqual(data['steps'][-1]['message'], 'Done')

    async def test_advisor_reads_skill_and_shares_guidance_with_actor(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            actor_call = SimpleNamespace(id='actor', function=SimpleNamespace(name='run_shell', arguments='{"command":"bad"}'))
            actor_message = SimpleNamespace(content=None, tool_calls=[actor_call], model_dump=lambda **_: {
                'role': 'assistant', 'tool_calls': [{'id': 'actor', 'type': 'function', 'function':
                    {'name': 'run_shell', 'arguments': '{"command":"bad"}'}}]})
            actor = SimpleNamespace(id='actor', choices=[SimpleNamespace(message=actor_message, finish_reason='tool_calls')], usage=None)
            skill_call = SimpleNamespace(id='skill', function=SimpleNamespace(name='search_skill', arguments='{"name":"table_manipulate"}'))
            skill_message = SimpleNamespace(content=None, tool_calls=[skill_call], model_dump=lambda **_: {
                'role': 'assistant', 'tool_calls': [{'id': 'skill', 'type': 'function', 'function':
                    {'name': 'search_skill', 'arguments': '{"name":"table_manipulate"}'}}]})
            skill_response = SimpleNamespace(id='advisor-skill', choices=[SimpleNamespace(message=skill_message, finish_reason='tool_calls')], usage=None)
            advice = SimpleNamespace(id='advisor', choices=[SimpleNamespace(message=SimpleNamespace(content='Compute related answers in one batch.'), finish_reason='stop')], usage=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), actor, skill_response, advice, final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            env = SimpleNamespace(upload_file=AsyncMock(), exec=AsyncMock(side_effect=[
                ExecResult(stdout='', stderr='error', return_code=1),
                ExecResult(stdout='Skill guidance: batch shared sources', stderr='', return_code=0)]))
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.ADVISOR_ENABLED', True):
                await agent.setup(env)
                await agent.run('Analyze related tables', env, AgentContext())
            advisor_request = create.await_args_list[2].kwargs
            self.assertEqual(advisor_request['tools'][0]['function']['name'], 'search_skill')
            self.assertFalse(json.loads(advisor_request['messages'][1]['content'])['skill_read'])
            follow_up = create.await_args_list[3].kwargs['messages']
            self.assertTrue(any(m.get('role') == 'tool' and 'batch shared sources' in m['content'] for m in follow_up))
            actor_context = create.await_args_list[4].kwargs['messages']
            self.assertTrue(any('Skill guidance: batch shared sources' in str(m.get('content')) for m in actor_context))
            self.assertTrue(any('Compute related answers in one batch.' in str(m.get('content')) for m in actor_context))
            step = next(s for s in read_trajectory(folder)['steps'] if s.get('advisor'))
            self.assertEqual(step['advisor']['skill_reads'][0]['name'], 'search_skill')

    async def test_advisor_recovers_text_calls_and_shares_real_skill_once(self):
        for trigger, pseudo in [('table_discovery', 'read_skill("table_manipulate")'),
                                ('tool_error', 'read_skill: table_manipulate'), ('guidance_only', None)]:
            with self.subTest(trigger=trigger), tempfile.TemporaryDirectory() as folder:
                agent = TeamAgent(logs_dir=Path(folder))
                def response(**fields):
                    return ChatCompletion.model_validate(dict(id='test', created=0, model='model',
                        object='chat.completion', choices=[dict(index=0, finish_reason='tool_calls' if
                        'tool_calls' in fields else 'stop', message=dict(role='assistant', **fields))]))
                action = response(tool_calls=[dict(id='execute', type='function',
                    function=dict(name='execute', arguments=json.dumps({'code': 'df = pd.DataFrame()'})))])
                replies = [plan_response(), action]
                if pseudo:
                    replies.append(advice_response(pseudo))
                create = AsyncMock(side_effect=[*replies, response(content='Done')])
                client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
                env = SimpleNamespace(upload_file=AsyncMock(), exec=AsyncMock(side_effect=[
                    ExecResult(stdout='<table><tr>' if not pseudo else '', stderr='', return_code=int(trigger == 'tool_error')),
                    ExecResult(stdout='real guidance', stderr='', return_code=0)]))
                connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
                with patch.object(TeamAgent, 'model_connection', property(lambda _: connection)), \
                     patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.ADVISOR_ENABLED', True), \
                     patch('team_agent.agent.ADVISOR_MAX_CALLS', 2 if pseudo else 0):
                    await agent.setup(env)
                    await agent.run('Analyze tables', env, AgentContext())
                request = create.await_args_list[2].kwargs
                if trigger == 'table_discovery':
                    self.assertNotIn('tools', request)
                    payload = json.loads(request['messages'][1]['content'])
                    self.assertTrue(payload['skill_read'])
                    self.assertIn('real guidance', payload['skill_result'])
                context = create.await_args_list[-1].kwargs['messages']
                self.assertEqual(sum('real guidance' in str(m) for m in context), 1)
                advisor = read_trajectory(folder)['steps'][1]['advisor']
                if pseudo:
                    self.assertFalse(any(pseudo in str(m.get('content')) for m in context))
                    self.assertEqual(advisor['trigger'], trigger)
                    self.assertTrue(advisor['pseudo_call_ignored'])
                else:
                    self.assertTrue(advisor['guidance_only'])
                    self.assertEqual(create.await_count, 3)
                self.assertEqual([c['name'] for c in advisor['skill_reads']], ['search_skill'])
                self.assertEqual(env.exec.await_count, 2)

    async def test_advisor_429_does_not_stop_agent(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            arguments = json.dumps({'command': 'bad'})
            call = SimpleNamespace(id='bad', function=SimpleNamespace(name='run_shell', arguments=arguments))
            msg = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {'role': 'assistant', 'tool_calls': [{'id': 'bad', 'type': 'function', 'function': {'name': 'run_shell', 'arguments': arguments}}]})
            actor = SimpleNamespace(id='actor', choices=[SimpleNamespace(message=msg, finish_reason='tool_calls')], usage=None)
            http_response = httpx.Response(429, headers={'retry-after': '0'}, request=httpx.Request('POST', 'https://example.com'))
            error = openai.RateLimitError('limited', response=http_response, body=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), actor, error, final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            env = SimpleNamespace(exec=AsyncMock(return_value=ExecResult(stdout='', stderr='bad', return_code=1)))
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.ADVISOR_ENABLED', True):
                await agent.setup(env)
                await agent.run('Count records', env, AgentContext())
            data = json.loads((Path(folder) / 'trajectory.json').read_text())
            advisor = next(s['extra'] for s in data['steps'] if s.get('extra', {}).get('kind') == 'advisor')
            self.assertTrue(advisor['unavailable'])
            self.assertEqual(advisor['error']['status_code'], 429)
            self.assertTrue(advisor['rate_limits'][0]['cooldown_applied'])
            self.assertEqual(advisor['rate_limits'][0]['suggested_cooldown_seconds'], 0)
            self.assertEqual(data['steps'][-1]['message'], 'Done')
            self.assertEqual(create.await_count, 4)

    async def test_credential_guard_redacts_shell_output_and_advisor_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            session_value, gui_value = 'private-session-value', 'private-gui-token'
            sources = {'/app/.session': 'session=' + session_value, '/app/.gui_token': gui_value}
            async def download(source, destination):
                Path(destination).write_text(sources[source], encoding='utf-8')
            command = '{"command":"cat /app/.session /app/.gui_token"}'
            call = SimpleNamespace(id='read-secret', function=SimpleNamespace(name='run_shell', arguments=command))
            msg = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {'role': 'assistant', 'tool_calls': [{'id': 'read-secret', 'type': 'function', 'function': {'name': 'run_shell', 'arguments': command}}]})
            actor = SimpleNamespace(id='actor', choices=[SimpleNamespace(message=msg, finish_reason='tool_calls')], usage=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), actor, advice_response('Saw ' + gui_value), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            environment = SimpleNamespace(download_file=AsyncMock(side_effect=download), exec=AsyncMock(return_value=ExecResult(stdout='session=' + session_value + '\n' + gui_value, stderr='', return_code=1)))
            connection = SimpleNamespace(api_key='api-secret', model_id='model', resolved_base_url='https://example.com')
            instruction = 'cookie phiên ở /app/.session\ndesktop token ở /app/.gui_token'
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.ADVISOR_ENABLED', True):
                await agent.setup(environment)
                await agent.run(instruction, environment, AgentContext())
            trajectory_text = (Path(folder) / 'trajectory.json').read_text()
            self.assertNotIn(session_value, trajectory_text)
            self.assertNotIn(gui_value, trajectory_text)
            trajectory = read_trajectory(folder)
            self.assertTrue(all(item['loaded'] for item in trajectory['credential_guard']))
            result = trajectory['steps'][1]['tool_calls'][0]['result']
            self.assertIn('[REDACTED]', result)
            advisor_input = json.dumps(create.await_args_list[2].kwargs['messages'], ensure_ascii=False)
            self.assertNotIn(session_value, advisor_input)
            self.assertNotIn(gui_value, advisor_input)
            self.assertIn('Saw [REDACTED]', trajectory_text)
            self.assertNotIn(gui_value, json.dumps(create.await_args_list[3].kwargs['messages']))
            self.assertFalse(list(Path(folder).glob('credential-guard-*')))

    async def test_partial_and_failed_saves_are_valid_atif(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            await agent.setup(SimpleNamespace())
            snapshots = [[], [{'response_id': None, 'started_at': '2026-01-01T00:00:00Z', 'tool_calls': []}],
                         [{'response_id': 'r', 'tool_calls': [{'id': 't', 'name': 'run_shell', 'arguments': '{bad', 'status': 'pending'}]}],
                         [{'response_id': 'r', 'tool_calls': [], 'error': {'type': 'RateLimitError'}}]]
            for steps in snapshots:
                agent._save(steps, None)
                data = json.loads((Path(folder) / 'trajectory.json').read_text())
                Trajectory.model_validate(data)
            self.assertIn('RateLimitError', data['steps'][-1]['message'])

    async def test_retry_restores_separate_attempt_trajectories_after_harbor_deletes_logs(self):
        import shutil
        with tempfile.TemporaryDirectory() as folder:
            logs = Path(folder) / 'agent'
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            http_response = httpx.Response(429, request=httpx.Request('POST', 'https://example.com'))
            error = openai.RateLimitError('limited', response=http_response, body=None)
            final_message = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=final_message, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[error, plan_response(), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client):
                first = TeamAgent(logs_dir=logs)
                await first.setup(SimpleNamespace())
                with self.assertRaises(openai.RateLimitError):
                    await first.run('test', SimpleNamespace(), AgentContext())
                shutil.rmtree(logs)
                second = TeamAgent(logs_dir=logs)
                await second.setup(SimpleNamespace())
                restored = list((logs / 'attempts').glob('*.json'))
                self.assertEqual(len(restored), 1)
                self.assertIn('RateLimitError', restored[0].read_text())
                await second.run('test', SimpleNamespace(), AgentContext())
            snapshots = [json.loads(p.read_text()) for p in (logs / 'attempts').glob('*.json')]
            self.assertEqual(len(snapshots), 2)
            for snapshot in snapshots:
                Trajectory.model_validate(snapshot)
            self.assertTrue(any('RateLimitError' in json.dumps(s) for s in snapshots))
            self.assertTrue(any(s['steps'][-1]['message'] == 'Done' for s in snapshots))
            self.assertEqual(json.loads((logs / 'trajectory.json').read_text())['steps'][-1]['message'], 'Done')

    async def test_harbor_retry_queue_preserves_attempts_after_trial_deletion(self):
        from harbor.models.job.config import RetryConfig
        from harbor.trial.queue import TrialQueue

        with tempfile.TemporaryDirectory() as folder:
            trial_dir = Path(folder) / 'trial'
            logs = trial_dir / 'agent'
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            http_response = httpx.Response(429, request=httpx.Request('POST', 'https://example.com'))
            error = openai.RateLimitError('limited', response=http_response, body=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[error, plan_response(), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            trials = []

            async def create_trial(_config):
                number = len(trials)
                async def run():
                    agent = TeamAgent(logs_dir=logs)
                    await agent.setup(SimpleNamespace())
                    if number:
                        self.assertEqual(len(list((logs / 'attempts').glob('*.json'))), 1)
                    try:
                        await agent.run('test', SimpleNamespace(), AgentContext())
                    except openai.RateLimitError:
                        return SimpleNamespace(recorded_exceptions=lambda: [SimpleNamespace(exception_type='RateLimitError')])
                    return SimpleNamespace(recorded_exceptions=lambda: [])
                trial = SimpleNamespace(paths=SimpleNamespace(trial_dir=trial_dir), run=run)
                trials.append(trial)
                return trial

            queue = TrialQueue(1, RetryConfig(max_retries=1, include_exceptions={'RateLimitError'}, min_wait_sec=0, max_wait_sec=0))
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('harbor.trial.trial.Trial.create', side_effect=create_trial), patch.object(queue, '_setup_hooks'):
                await queue._execute_trial_with_retries(SimpleNamespace(trial_name='trial'))
            files = list((logs / 'attempts').glob('*.json'))
            self.assertEqual(len(files), 2)
            for file in files:
                self.assertRegex(file.stem, r'-[0-9a-f]{32}$')
                Trajectory.model_validate_json(file.read_text())
            contents = [file.read_text() for file in files]
            self.assertTrue(any('RateLimitError' in content for content in contents))
            self.assertTrue(any('Done' in content for content in contents))

    async def test_credential_guard_records_unavailable_sources(self):
        import time
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            environment = SimpleNamespace(download_file=AsyncMock(side_effect=OSError('unavailable')))
            await agent._load_credential_guard('cookie ở /app/.session', environment, time.monotonic() + 5)
            self.assertEqual(agent._credential_sources, [{'path': '/app/.session', 'loaded': False}])
            self.assertEqual(agent._credential_values, [])
            self.assertFalse(list(Path(folder).glob('credential-guard-*')))

    async def test_redaction_happens_before_output_is_clipped(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            agent._credential_values = ['private-credential-value']
            stdout = 'x' * 7995 + 'private-credential-value' + 'y' * 9000
            environment = SimpleNamespace(exec=AsyncMock(return_value=ExecResult(stdout=stdout, stderr='', return_code=0)))
            await agent.setup(environment)
            result, _ = await agent._tool('run_shell', '{"command":"echo data"}', environment, 10)
            self.assertNotIn('private-', result)
            self.assertIn('[output truncated]', result)

    async def test_tool_loop_and_trajectory(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            call = SimpleNamespace(id="call-1", function=SimpleNamespace(name="run_shell", arguments='{"command":"echo hello"}'))
            first = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {"role": "assistant", "content": None, "tool_calls": [{"id": "call-1", "type": "function", "function": {"name": "run_shell", "arguments": '{"command":"echo hello"}'}}]})
            last = SimpleNamespace(content="Done", tool_calls=None, model_dump=lambda **_: {"role": "assistant", "content": "Done"})
            def response(id, message, reason):
                return SimpleNamespace(id=id, choices=[SimpleNamespace(message=message, finish_reason=reason)], usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2))
            create = AsyncMock(side_effect=[plan_response(), response("r1", first, "tool_calls"), response("r2", last, "stop")])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            env = SimpleNamespace(exec=AsyncMock(return_value=ExecResult(stdout="hello\n", stderr="", return_code=0)))
            connection = SimpleNamespace(api_key="secret", model_id="model", resolved_base_url="https://example.com")
            context = AgentContext()
            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: connection)), patch("team_agent.agent.AsyncOpenAI", return_value=client):
                await agent.setup(env)
                await agent.run("test", env, context)
            env.exec.assert_awaited_once()
            self.assertEqual(context.n_input_tokens, 9)
            trajectory = read_trajectory(folder)
            saved = json.loads((Path(folder) / "trajectory.json").read_text())
            Trajectory.model_validate(saved)
            self.assertEqual([s['extra']['response_id'] for s in saved['steps']], ['plan', 'r1', 'r2'])
            self.assertEqual(saved['steps'][1]['tool_calls'][0]['arguments'], {'command': 'echo hello'})
            self.assertIn('hello', saved['steps'][1]['observation']['results'][0]['content'])
            self.assertEqual(saved['steps'][2]['message'], 'Done')
            self.assertEqual(trajectory["plan"]["goal"], "Complete the user task")
            steps = trajectory["steps"]
            self.assertEqual([step["response_id"] for step in steps], ["plan", "r1", "r2"])
            self.assertEqual(create.await_args_list[0].kwargs["tool_choice"]["function"]["name"], "update_plan")
            self.assertEqual(create.await_args_list[1].kwargs["tool_choice"], "auto")
            self.assertIn("hello", steps[1]["tool_calls"][0]["result"])
            for step in steps:
                self.assertLessEqual(datetime.fromisoformat(step["started_at"]), datetime.fromisoformat(step["finished_at"]))
                self.assertGreaterEqual(step["duration_ms"], 0)
                self.assertEqual(step["usage"]["prompt_tokens"], 3)
            tool = steps[1]["tool_calls"][0]
            self.assertLessEqual(datetime.fromisoformat(tool["started_at"]), datetime.fromisoformat(tool["finished_at"]))
            self.assertGreaterEqual(tool["duration_ms"], 0)
            self.assertTrue(any(message.get("tool_call_id") == "call-1" for message in create.await_args_list[2].kwargs["messages"]))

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
            entry = read_trajectory(folder)["steps"][0]
            self.assertEqual(entry["error"]["type"], "RateLimitError")
            self.assertEqual(entry["error"]["status_code"], 429)
            self.assertEqual(entry["error"]["retry_after"], "12")
            self.assertEqual(entry["error"]["response"]["headers"]["retry-after"], "12")
            self.assertEqual(create.await_count, 1)
            self.assertIsNone(entry["response_id"])
            self.assertIn("finished_at", entry)
            self.assertGreaterEqual(entry["duration_ms"], 0)

    async def test_rate_limit_retries_without_losing_task_state(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            http_response = httpx.Response(429, headers={"retry-after": "0", "x-ratelimit-limit-tokens": "1000", "set-cookie": "session=private"}, json={"error": {"message": "DIAGNOSTIC_ONLY quota reached", "api_key": "secret", "password": "another private value"}}, request=httpx.Request("POST", "https://example.com"))
            error = openai.RateLimitError("limited", response=http_response, body=None)
            msg = SimpleNamespace(content="Done", tool_calls=None, model_dump=lambda **_: {"role": "assistant", "content": "Done"})
            response = SimpleNamespace(id="ok", choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=None)
            create = AsyncMock(side_effect=[error, plan_response(), response])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key="secret", model_id="model", resolved_base_url="https://example.com")
            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: connection)), patch("team_agent.agent.AsyncOpenAI", return_value=client), patch("team_agent.agent.LLM_RATE_LIMIT_RETRIES", 1):
                await agent.setup(SimpleNamespace())
                await agent.run("original task", SimpleNamespace(), AgentContext())
            steps = read_trajectory(folder)["steps"]
            self.assertEqual(create.await_count, 3)
            self.assertEqual(steps[0]["rate_limits"][0]["retry_after"], "0")
            diagnostic = steps[0]["rate_limits"][0]["response"]
            self.assertIn("DIAGNOSTIC_ONLY quota reached", diagnostic["body"])
            self.assertNotIn("another private value", diagnostic["body"])
            self.assertNotIn("secret", diagnostic["body"])
            self.assertEqual(diagnostic["headers"]["x-ratelimit-limit-tokens"], "1000")
            self.assertNotIn("set-cookie", diagnostic["headers"])
            self.assertEqual(steps[0]["response_id"], "plan")
            self.assertEqual(create.await_args_list[1].kwargs["messages"][1]["content"], "original task")
            for call in create.await_args_list:
                self.assertNotIn("DIAGNOSTIC_ONLY", json.dumps(call.kwargs["messages"]))

    async def test_rate_limit_exhausts_request_retries_then_propagates(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            http_response = httpx.Response(429, headers={'retry-after': '0'}, request=httpx.Request('POST', 'https://example.com'))
            error = openai.RateLimitError('limited', response=http_response, body=None)
            create = AsyncMock(side_effect=error)
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.LLM_RATE_LIMIT_RETRIES', 2):
                await agent.setup(SimpleNamespace())
                with self.assertRaises(openai.RateLimitError):
                    await agent.run('test', SimpleNamespace(), AgentContext())
            self.assertEqual(create.await_count, 3)
            entry = read_trajectory(folder)['steps'][0]
            self.assertEqual(len(entry['rate_limits']), 3)
            self.assertEqual(entry['error']['type'], 'RateLimitError')

    def test_cooldown_uses_gateway_minute_when_retry_after_missing(self):
        for second in (32, 37, 39, 57):
            headers = {'date': f'Tue, 29 Dec 2026 04:17:{second} GMT'}
            self.assertEqual(_rate_limit_delay(headers, 0), 61 - second)
            self.assertEqual(_rate_limit_delay({**headers, 'retry-after': '90'}, 1), 90)
        with patch('team_agent.agent.time.time', return_value=130):
            self.assertEqual(_rate_limit_delay({'date': 'malformed'}, 0), 51)

    async def test_request_window_reserves_and_settles_tokens_and_counts_retries(self):
        now = 100.0
        async def sleep(delay):
            nonlocal now
            now += delay
        with patch('team_agent.agent.time', monotonic=lambda: now), \
             patch('team_agent.agent.asyncio.sleep', sleep), \
             patch('team_agent.agent.LLM_RPM', 5), patch('team_agent.agent.LLM_TPM', 60000):
            limiter = _RequestCoordinator()
            self.assertTrue(await limiter.acquire(300, 35000))
            limiter.settle(20000)
            now += 10
            self.assertTrue(await limiter.acquire(300, 40000))
            self.assertEqual(now, 110)
            self.assertFalse(await limiter.acquire(150, 10000))
            self.assertTrue(await limiter.acquire(300, 10000))
            self.assertEqual(now, 160)
            for _ in range(3):
                self.assertTrue(await limiter.acquire(300, 1000))
                limiter.settle(0)
            self.assertTrue(await limiter.acquire(300, 1000))
            self.assertEqual(now, 170)

    def test_discover_tables_from_snapshot_and_raw_html(self):
        for name, result in [('inspect_html', '{"table_count":2}'),
                             ('execute', '<html><table border="1"><tr>'),
                             ('run_shell', '<TR class="a">')]:
            step = {'tool_calls': [dict(name=name, result=result, arguments='{}')]}
            self.assertEqual(_advisor_trigger([step]), 'table_discovery')
        self.assertIsNone(_advisor_trigger([{'tool_calls': [
            dict(name='inspect_html', result='{"table_count":0}', arguments='{}')]}]))

    async def test_pressure_growth_and_rate_limit(self):
        with patch('team_agent.agent.time') as clock, patch('team_agent.agent.LLM_RPM', 5), patch('team_agent.agent.LLM_TPM', 60000):
            clock.monotonic.return_value = 100
            limiter = _RequestCoordinator()
            self.assertTrue(await limiter.acquire(300, 50000))
            limiter.settle(50000)
            self.assertFalse(await limiter.acquire(120, 20000))
            clock.monotonic.return_value = 161
            self.assertTrue(await limiter.acquire(300, 20000))
            self.assertEqual((limiter.rpm, limiter.tpm), (5, 75000))
            limiter.cooldown(30)
            self.assertEqual((limiter.rpm, limiter.tpm), (3, 45000))
            self.assertFalse(await limiter.acquire(180))

    async def test_cooldown_is_local_and_respects_deadline(self):
        first = _RequestCoordinator()
        second = _RequestCoordinator()
        first.cooldown(60)
        import time
        self.assertFalse(await first.acquire(time.monotonic() + 2))
        self.assertTrue(await second.acquire(time.monotonic() + 2))

    async def test_rate_limit_is_propagated_if_cooldown_exceeds_deadline(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            http_response = httpx.Response(429, headers={"retry-after": "1000"}, request=httpx.Request("POST", "https://example.com"))
            error = openai.RateLimitError("limited", response=http_response, body=None)
            create = AsyncMock(side_effect=error)
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key="secret", model_id="model", resolved_base_url="https://example.com")
            with patch.object(TeamAgent, "model_connection", new_callable=lambda: property(lambda _: connection)), patch("team_agent.agent.AsyncOpenAI", return_value=client):
                await agent.setup(SimpleNamespace())
                with self.assertRaises(openai.RateLimitError):
                    await agent.run("test", SimpleNamespace(), AgentContext())
            self.assertEqual(create.await_count, 1)
            entry = read_trajectory(folder)["steps"][0]
            self.assertEqual(entry["error"]["status_code"], 429)
            self.assertEqual(entry["rate_limits"][0]["cooldown_seconds"], 1000)

    def test_retry_after_header_formats(self):
        self.assertEqual(_retry_after_seconds({"retry-after-ms": "1500"}), 1.5)
        self.assertEqual(_retry_after_seconds({"retry-after": "4.5"}), 4.5)
        self.assertEqual(_retry_after_seconds({"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}), 0)
        self.assertIsNone(_retry_after_seconds({"retry-after": "nan"}))

    def test_gateway_diagnostics_bound_body_and_exclude_sensitive_headers(self):
        response = httpx.Response(500, headers={'authorization': 'Bearer private', 'x-request-id': 'req-1'}, text='x' * (MAX_ERROR_BODY_CHARS + 10))
        diagnostic = _response_diagnostics(response, 'key')
        self.assertEqual(diagnostic['status_code'], 500)
        self.assertEqual(len(diagnostic['body']), MAX_ERROR_BODY_CHARS)
        self.assertTrue(diagnostic['body_truncated'])
        self.assertEqual(diagnostic['headers']['x-request-id'], 'req-1')
        self.assertNotIn('authorization', diagnostic['headers'])

    async def test_stop_when_model_returns_final_without_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            final = SimpleNamespace(content="Done", tool_calls=None, model_dump=lambda **_: {"role": "assistant", "content": "Done"})
            response = SimpleNamespace(id='done', choices=[SimpleNamespace(message=final, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), response])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            environment = SimpleNamespace(exec=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client):
                await agent.setup(environment)
                await agent.run('test', environment, AgentContext())
            self.assertEqual(create.await_count, 2)
            environment.exec.assert_not_awaited()

    async def test_truncated_batch_is_never_executed_near_deadline(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            partial = plan_response()
            partial.choices[0].finish_reason = 'length'
            call = partial.choices[0].message.tool_calls[0]
            call.function.name = 'execute'
            call.function.arguments = '{"code": "print(1)"}'
            create = AsyncMock(side_effect=[plan_response(), partial, partial, partial])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            env = SimpleNamespace(upload_file=AsyncMock(), exec=AsyncMock())
            with patch.object(TeamAgent, 'model_connection', property(lambda _: connection)), \
                 patch('team_agent.agent.AsyncOpenAI', return_value=client), \
                 patch('team_agent.agent.MAX_SECONDS', 90), patch('team_agent.agent.ADVISOR_ENABLED', True):
                await agent.setup(env)
                await agent.run('test', env, AgentContext())
            env.exec.assert_not_awaited()
            self.assertEqual([c.kwargs['max_tokens'] for c in create.await_args_list], [2048, 4096, 4096, 4096])
            steps = read_trajectory(folder)['steps']
            self.assertTrue(steps[0]['deadline_warning'])
            self.assertEqual(steps[-1]['tool_calls'][0]['status'], 'skipped_truncated')

    async def test_retry_truncated_response_without_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            msg = SimpleNamespace(content='Partial', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Partial'})
            response = SimpleNamespace(id='length', choices=[SimpleNamespace(message=msg, finish_reason='length')], usage=None)
            done = SimpleNamespace(content='done', tool_calls=None, model_dump=lambda **_: {'role':'assistant','content':'done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), response, final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client):
                await agent.setup(SimpleNamespace())
                await agent.run('test', SimpleNamespace(), AgentContext())
            self.assertEqual([c.kwargs['max_tokens'] for c in create.await_args_list], [2048, 4096, 8192])
            steps = read_trajectory(folder)['steps']
            self.assertEqual(steps[-2]['finish_reason'], 'length')

    async def test_batch_parallel_reads_then_write_verification_before_model(self):
        import asyncio
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            names = [('read-a', 'read_file'), ('read-b', 'inspect_html'), ('check', 'verify_evidence'), ('write', 'run_shell')]
            calls = [SimpleNamespace(id=id, function=SimpleNamespace(name=name, arguments='{}')) for id, name in names]
            msg = SimpleNamespace(content=None, tool_calls=calls, model_dump=lambda **_: {'role': 'assistant', 'tool_calls': [{'id': c.id, 'type': 'function', 'function': {'name': c.function.name, 'arguments': c.function.arguments}} for c in calls]})
            batch = SimpleNamespace(id='batch', choices=[SimpleNamespace(message=msg, finish_reason='tool_calls')], usage=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='done', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), batch, advice_response('Recheck the written file.'), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            original = agent._tool
            both_started = asyncio.Event()
            starts, events = [], []
            async def run_tool(name, args, environment, remaining):
                if name == 'update_plan':
                    return await original(name, args, environment, remaining)
                if name in ('read_file', 'inspect_html'):
                    starts.append(name)
                    if len(starts) == 2:
                        both_started.set()
                    await asyncio.wait_for(both_started.wait(), timeout=1)
                    events.append(name)
                    return 'exit_code: 0\nstdout:\n{}\nstderr:\n', None
                if name == 'run_shell':
                    self.assertEqual(len(events), 2)
                    events.append('write')
                    return 'exit_code: 0\nstdout:\n\nstderr:\n', None
                self.assertIn('write', events)
                events.append('check')
                return 'exit_code: 0\nstdout:\n{"passed": false}\nstderr:\n', None
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch.object(agent, '_tool', side_effect=run_tool), patch('team_agent.agent.ADVISOR_ENABLED', True):
                await agent.setup(SimpleNamespace())
                await agent.run('test', SimpleNamespace(), AgentContext())
            self.assertEqual(events[-2:], ['write', 'check'])
            self.assertTrue(create.await_args_list[1].kwargs['parallel_tool_calls'])
            messages = create.await_args_list[3].kwargs['messages']
            self.assertEqual([m['tool_call_id'] for m in messages if m.get('tool_call_id') in dict(names)], [id for id, _ in names])
            check = next(m['content'] for m in messages if m.get('tool_call_id') == 'check')
            self.assertIn('\"passed\": false', check)
            trajectory = read_trajectory(folder)
            self.assertEqual(trajectory['steps'][1]['advisor']['trigger'], 'failed_evidence_check')
            self.assertTrue(any('Recheck the written file.' in str(m.get('content')) for m in messages))

    async def test_search_table_skill_reads_prepared_guidance(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            skill = Path(__file__).parents[1] / 'skills' / 'table_manipulate' / 'SKILL.md'
            env = SimpleNamespace(upload_file=AsyncMock(), exec=AsyncMock(return_value=ExecResult(stdout=skill.read_text(), stderr='', return_code=0)))
            await agent.setup(env)
            result, image = await agent._tool('search_skill', '{"name":"table_manipulate"}', env, 10)
            self.assertIn(agent._runtime.root + '/table_manipulate.md', env.exec.await_args.args[0])
            self.assertIn('inspect_html', result)
            self.assertIn('pandas', result)
            self.assertIsNone(image)
            missing, _ = await agent._tool('search_skill', '{"name":"../other"}', env, 10)
            self.assertIn('Skill not found', missing)
            env.upload_file.assert_not_awaited()

    async def test_five_read_calls_all_run_with_a_four_call_parallel_limit(self):
        import asyncio
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            calls = [SimpleNamespace(id=f'r{i}', function=SimpleNamespace(name='read_file', arguments='{}')) for i in range(5)]
            msg = SimpleNamespace(content=None, tool_calls=calls, model_dump=lambda **_: {'role': 'assistant', 'tool_calls': [{'id': c.id, 'type': 'function', 'function': {'name': c.function.name, 'arguments': c.function.arguments}} for c in calls]})
            batch = SimpleNamespace(id='batch', choices=[SimpleNamespace(message=msg, finish_reason='tool_calls')], usage=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='final', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), batch, final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            original = agent._tool
            active, peak, count = 0, 0, 0
            async def run_tool(name, args, env, remaining):
                nonlocal active, peak, count
                if name == 'update_plan':
                    return await original(name, args, env, remaining)
                if count == 4:
                    self.assertEqual(active, 0, 'fifth call must wait for the first group')
                active += 1
                count += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1
                return 'exit_code: 0\nstdout:\n{}\nstderr:\n', None
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch.object(agent, '_tool', side_effect=run_tool):
                await agent.setup(SimpleNamespace())
                await agent.run('test', SimpleNamespace(), AgentContext())
            self.assertEqual(count, 5)
            self.assertEqual(peak, 4)
            steps = read_trajectory(folder)['steps']
            self.assertEqual(len(steps[1]['tool_calls']), 5)

    async def test_advisor_response_records_provider_fields_and_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            response = ChatCompletion.model_validate({
                'id': 'advisor-null', 'object': 'chat.completion', 'created': 1, 'model': 'model',
                'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {
                    'role': 'assistant', 'content': None,
                    'reasoning_content': 'diagnostic-text private-session-value',
                    'tool_calls': [{'id': 'call-x', 'type': 'function',
                                    'function': {'name': 'example', 'arguments': '{}'}}]}}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14},
                'provider_extra': {'detail': 'api-secret'},
            })
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='done', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[plan_response(), plan_response(), response, advice_response("Check output"), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='api-secret', model_id='model', resolved_base_url='https://example.com')
            async def download(source, destination):
                Path(destination).write_text('session=private-session-value')
            env = SimpleNamespace(download_file=AsyncMock(side_effect=download))
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client), patch('team_agent.agent.ADVISOR_ENABLED', True), patch('team_agent.agent._advisor_trigger', side_effect=[None, 'tool_error']):
                await agent.setup(env)
                await agent.run('cookie at /app/.session', env, AgentContext())
            raw = (Path(folder) / 'trajectory.json').read_text()
            self.assertNotIn('private-session-value', raw)
            self.assertNotIn('api-secret', raw)
            data = json.loads(raw)
            record = next(s['extra'] for s in data['steps'] if s['extra'].get('kind') == 'advisor')
            self.assertEqual(record['finish_reason'], 'tool_calls')
            choice = record['gateway_response']['choices'][0]
            self.assertIsNone(choice['message']['content'])
            self.assertEqual(choice['message']['tool_calls'][0]['function']['name'], 'example')
            self.assertEqual(choice['message']['reasoning_content'], 'diagnostic-text [REDACTED]')
            self.assertEqual(record['gateway_response']['provider_extra']['detail'], '[REDACTED]')
            self.assertNotIn('diagnostic-text', json.dumps(create.await_args_list[4].kwargs['messages']))

    async def test_execute_dispatches_runner_and_preserves_source(self):
        import base64
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            env = SimpleNamespace(upload_file=AsyncMock(), exec=AsyncMock(return_value=ExecResult(stdout='result\n', stderr='', return_code=0)))
            await agent.setup(env)
            code = 'print("hello $(not a shell command)")'
            result, image = await agent._tool('execute', json.dumps({'code': code}), env, 10)
            env.upload_file.assert_not_awaited()
            command = env.exec.await_args.args[0]
            self.assertEqual(base64.urlsafe_b64decode(command.split()[-1]).decode(), code)
            self.assertNotIn('$(not a shell command)', command)
            self.assertIn('result', result)
            self.assertIsNone(image)
            rejected, _ = await agent._tool('execute', json.dumps({'code': 'x' * 12001}), env, 10)
            self.assertIn('Invalid tool arguments', rejected)
            env.upload_file.assert_not_awaited()

    async def test_tool_schemas_expand_only_for_described_functions(self):
        def turn(i, function=None, **args):
            calls = [] if not function else [{'id': str(i), 'type': 'function',
                                          'function': {'name': function, 'arguments': json.dumps(args)}}]
            return ChatCompletion.model_validate({
                'id': str(i), 'object': 'chat.completion', 'created': i, 'model': 'model',
                'choices': [{'index': 0, 'finish_reason': 'tool_calls' if calls else 'stop',
                             'message': {'role': 'assistant', 'content': None if calls else 'Done',
                                         'tool_calls': calls}}]})

        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            create = AsyncMock(side_effect=[plan_response(), turn(1, 'search', query='html'),
                turn(2, 'describe', name='inspect_html', kind='python_api'),
                turn(3, 'describe', name='inspect_html', kind='tool'), turn(4)])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client):
                await agent.setup(SimpleNamespace())
                await agent.run('Read the page', SimpleNamespace(), AgentContext())
            schemas = [{t['function']['name'] for t in call.kwargs['tools']} for call in create.await_args_list]
            core = {'update_plan', 'search', 'describe', 'search_skill', 'execute', 'view_image'}
            self.assertEqual(schemas, [{'update_plan'}, core, core, core, core | {'inspect_html'}])

    async def test_search_discovers_table_api_and_skill(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            env = SimpleNamespace()
            result, _ = await agent._tool('search', json.dumps({'query': 'table skill'}), env, 10)
            entries = json.loads(result)['results']
            skill = next(item for item in entries if item['kind'] == 'skill' and item['name'] == 'table_manipulate')
            self.assertEqual(skill['read_with'], {'tool': 'search_skill', 'arguments': {'name': 'table_manipulate'}})
            result, _ = await agent._tool('search', json.dumps({'query': 'table rows'}), env, 10)
            self.assertTrue(any(item['name'] == 'inspect_html' for item in json.loads(result)['results']))
            result, _ = await agent._tool('search', json.dumps({'query': 'bảng dữ liệu'}), env, 10)
            self.assertTrue(any(item['kind'] == 'skill' and item['name'] == 'table_manipulate' for item in json.loads(result)['results']))
            result, _ = await agent._tool('search', json.dumps({'query': 'pdf'}), env, 10)
            self.assertEqual(json.loads(result)['results'][0]['name'], 'read_file')
            result, _ = await agent._tool('search', json.dumps({'query': 'zznonexistentzz'}), env, 10)
            self.assertEqual(json.loads(result)['results'], [])
            result, _ = await agent._tool('search', json.dumps({'query': ''}), env, 10)
            self.assertIn('Invalid tool arguments', result)

    async def test_describe_returns_precise_api_and_handles_ambiguity(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            env = SimpleNamespace()
            text, _ = await agent._tool('describe', json.dumps({'name': 'tools.inspect_html', 'kind': 'python_api'}), env, 10)
            entry = json.loads(text)['matches'][0]
            self.assertIn('tools.inspect_html', entry['signature'])
            self.assertIn('tools.inspect_html(', entry['example'])
            text, _ = await agent._tool('describe', json.dumps({'name': 'inspect_html'}), env, 10)
            self.assertEqual({item['kind'] for item in json.loads(text)['matches']}, {'tool', 'python_api'})
            text, _ = await agent._tool('describe', json.dumps({'name': 'missing'}), env, 10)
            self.assertEqual(json.loads(text)['matches'], [])
            text, _ = await agent._tool('describe', json.dumps({'name': 'inspect_html', 'kind': 'unknown'}), env, 10)
            self.assertIn('Invalid tool arguments', text)

    async def test_inspect_html_dispatches_helper(self):
        import base64
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            env = SimpleNamespace(upload_file=AsyncMock(), exec=AsyncMock(return_value=ExecResult(stdout='{}', stderr='', return_code=0)))
            await agent.setup(env)
            result, image = await agent._tool('inspect_html', '{"path":"/tmp/page.html","section":"tables"}', env, 10)
            env.upload_file.assert_not_awaited()
            command = env.exec.await_args.args[0]
            payload = json.loads(base64.urlsafe_b64decode(command.split()[-1]))
            self.assertEqual(payload['operation'], 'inspect_html')
            self.assertEqual(payload['args']['section'], 'tables')
            self.assertIn('exit_code: 0', result)
            self.assertIsNone(image)

    async def test_plan_validation_and_updates(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            plan = {"goal": "Produce verified report", "mini_goals": [{"outcome": "Source data available", "done_when": "Required fields and coverage confirmed"}]}
            result, _ = await agent._tool("update_plan", json.dumps(plan), SimpleNamespace(), 10)
            self.assertEqual(json.loads(result)["mini_goal_count"], 1)
            self.assertEqual(agent._plan, plan)
            plan['mini_goals'][0]['outcome'] = 'Corrected source data available'
            result, _ = await agent._tool("update_plan", json.dumps(plan), SimpleNamespace(), 10)
            self.assertTrue(json.loads(result)['recorded'])
            result, _ = await agent._tool("update_plan", '{"goal": "x", "mini_goals": []}', SimpleNamespace(), 10)
            self.assertIn('Invalid tool arguments', result)

    async def test_execution_waits_for_initial_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            command = '{"command":"echo hello"}'
            call = SimpleNamespace(id='bad', function=SimpleNamespace(name='run_shell', arguments=command))
            message = SimpleNamespace(content=None, tool_calls=[call], model_dump=lambda **_: {'role': 'assistant', 'tool_calls': [{'id': 'bad', 'type': 'function', 'function': {'name': 'run_shell', 'arguments': command}}]})
            unplanned = SimpleNamespace(id='unplanned', choices=[SimpleNamespace(message=message, finish_reason='tool_calls')], usage=None)
            done = SimpleNamespace(content='Done', tool_calls=None, model_dump=lambda **_: {'role': 'assistant', 'content': 'Done'})
            final = SimpleNamespace(id='done', choices=[SimpleNamespace(message=done, finish_reason='stop')], usage=None)
            create = AsyncMock(side_effect=[unplanned, plan_response(), final])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), close=AsyncMock())
            env = SimpleNamespace(exec=AsyncMock())
            connection = SimpleNamespace(api_key='secret', model_id='model', resolved_base_url='https://example.com')
            with patch.object(TeamAgent, 'model_connection', new_callable=lambda: property(lambda _: connection)), patch('team_agent.agent.AsyncOpenAI', return_value=client):
                await agent.setup(env)
                await agent.run('test', env, AgentContext())
            env.exec.assert_not_awaited()
            steps = read_trajectory(folder)['steps']
            self.assertIn('initial plan', steps[0]['tool_calls'][0]['result'])
            self.assertEqual(create.await_args_list[1].kwargs['tool_choice']['function']['name'], 'update_plan')

    async def test_invalid_arguments_are_returned_to_model(self):
        with tempfile.TemporaryDirectory() as folder:
            agent = TeamAgent(logs_dir=Path(folder))
            result, image = await agent._tool("run_shell", "{", SimpleNamespace(), 10)
            self.assertIn("Invalid tool arguments", result)
            self.assertIsNone(image)

    def test_history_compacts_old_tools_and_preserves_recent_exchanges(self):
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        for i in range(6):
            messages.extend([
                {"role": "assistant", "tool_calls": [{"id": str(i), "function": {"name": "run_shell", "arguments": json.dumps({"command": f"echo {i}"})}}]},
                {"role": "tool", "tool_call_id": str(i), "content": "exit_code: 0\nstdout:\n" + "x" * 21000 + "\nstderr:\n"},
            ])
        recent = [dict(message) for message in messages[4:]]
        _trim_history(messages)
        self.assertEqual(messages[2]["tool_calls"][0]["function"]["arguments"], '{"command": "echo 0"}')
        self.assertIn("middle omitted", messages[3]["content"])
        self.assertTrue(messages[3]["content"].startswith("exit_code: 0\nstdout:"))
        self.assertTrue(messages[3]["content"].endswith("\nstderr:\n"))
        self.assertLessEqual(len(messages[3]["content"]), COMPACT_TOOL_CHARS)
        self.assertEqual(messages[4:], recent)

    def test_history_keeps_short_results_and_diagnostics_from_failed_commands(self):
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        results = [
            "exit_code: 0\nstdout:\n/tmp/quy_uoc-1.png\nstderr:\n",
            "exit_code: 1\nstdout:\n" + "x" * 12000 + "\nModuleNotFoundError: No module named 'requests'\nstderr:\n",
        ] + ["exit_code: 0\nstdout:\n" + "x" * 25000 + "\nstderr:\n"] * 5
        for i, result in enumerate(results):
            messages.extend([
                {"role": "assistant", "tool_calls": [{"id": str(i), "function": {"name": "run_shell", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": str(i), "content": result},
            ])
        _trim_history(messages)
        self.assertEqual(messages[3]["content"], results[0])
        self.assertIn("ModuleNotFoundError: No module named 'requests'", messages[5]["content"])
        self.assertIn("middle omitted", messages[5]["content"])
        self.assertLessEqual(len(messages[5]["content"]), COMPACT_ERROR_CHARS)
        before = [dict(message) for message in messages]
        _trim_history(messages)
        self.assertEqual(messages, before)

    def test_history_preserves_old_tool_errors(self):
        messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        for i in range(6):
            messages.extend([
                {"role": "assistant", "tool_calls": [{"id": str(i), "function": {"name": "run_shell", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": str(i), "content": "Tool failed: broken" if i == 0 else "x" * 25000},
            ])
        _trim_history(messages)
        self.assertEqual(messages[3]["content"], "Tool failed: broken")


if __name__ == "__main__":
    unittest.main()
