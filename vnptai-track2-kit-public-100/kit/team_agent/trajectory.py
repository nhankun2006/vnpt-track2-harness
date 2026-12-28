"""Render TeamAgent's in-memory log as a Harbor ATIF trajectory."""

import json


def to_atif(steps, *, agent_name, agent_version, model_name=None, plan=None, credential_guard=None):
    rendered = []
    for entry in steps:
        calls, results = [], []
        for call in entry.get('tool_calls') or []:
            raw_arguments = call.get('arguments', {})
            arguments = raw_arguments
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {'raw_arguments': arguments}
            if not isinstance(arguments, dict):
                arguments = {'value': arguments}
            call_extra = {k: v for k, v in call.items() if k not in {'id', 'name', 'arguments', 'result'}}
            call_extra['raw_arguments'] = raw_arguments
            calls.append({'tool_call_id': call['id'], 'function_name': call['name'],
                          'arguments': arguments, 'extra': call_extra})
            if 'result' in call:
                content = call['result']
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False)
                results.append({'source_call_id': call['id'], 'content': content})
        content = entry.get('content')
        message = content if isinstance(content, str) else ''
        if entry.get('error'):
            message += '\nAgent error:\n' + json.dumps(entry['error'], ensure_ascii=False, indent=2)
        step = {'step_id': len(rendered) + 1, 'source': 'agent', 'message': message,
                'extra': {k: v for k, v in entry.items() if k not in {'tool_calls', 'content', 'usage'}}}
        if entry.get('started_at'):
            step['timestamp'] = entry['started_at']
        if calls:
            step['tool_calls'] = calls
        if results:
            step['observation'] = {'results': results}
        usage = entry.get('usage') or {}
        metrics = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'cached_tokens', 'cost_usd') if usage.get(k) is not None}
        if metrics:
            step['metrics'] = metrics
            if usage.get('total_tokens') is not None:
                step['metrics']['extra'] = {'total_tokens': usage['total_tokens']}
        rendered.append(step)
        advisor = entry.get('advisor')
        if advisor:
            text = advisor.get('advice') or ('No advice returned.' if advisor.get('no_advice') else 'Advisor unavailable.' if advisor.get('unavailable') else 'Waiting for advisor.')
            advisor_step = {'step_id': len(rendered) + 1, 'source': 'agent', 'message': 'Advisor — ' + text,
                            'extra': {'kind': 'advisor', **advisor}}
            if advisor.get('started_at'):
                advisor_step['timestamp'] = advisor['started_at']
            rendered.append(advisor_step)
        verification = entry.get('batch_verification')
        if verification:
            text = verification.get('content')
            if not isinstance(text, str):
                text = verification.get('feedback') or ''
            message = 'Batch verifier — ' + str(verification.get('decision', 'pending')) + '\n\n' + text
            if verification.get('error'):
                message += '\nVerifier error:\n' + json.dumps(verification['error'], ensure_ascii=False, indent=2)
            verifier_step = {'step_id': len(rendered) + 1, 'source': 'agent', 'message': message,
                             'extra': {'kind': 'batch_verification', **verification}}
            if verification.get('started_at'):
                verifier_step['timestamp'] = verification['started_at']
            rendered.append(verifier_step)
    if not rendered:
        rendered.append({'step_id': 1, 'source': 'system', 'message': 'Waiting for the first model response.'})
    return {'schema_version': 'ATIF-v1.8',
            'agent': {'name': agent_name, 'version': agent_version, 'model_name': model_name},
            'steps': rendered,
            'extra': {'plan': plan, 'credential_guard': credential_guard or []}}
