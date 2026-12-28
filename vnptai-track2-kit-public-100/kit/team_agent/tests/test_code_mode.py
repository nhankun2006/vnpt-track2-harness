import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from team_agent.agent import _describe_catalog

ROOT = Path(__file__).resolve().parents[1]


def run_code(source):
    payload = base64.urlsafe_b64encode(source.encode()).decode()
    return subprocess.run([sys.executable, str(ROOT / 'code_mode.py'), str(ROOT / 'task_tools.py'),
                           str(ROOT / 'skills' / 'table_manipulate' / 'SKILL.md'), payload],
                          capture_output=True, text=True, timeout=10)


class CodeModeTests(unittest.TestCase):
    def test_composes_table_and_document_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            html = folder / 'orders.html'
            html.write_text('<table><tr><th>ID</th><th>Amount</th></tr>' +
                            ''.join(f'<tr><td>{i:03}</td><td>{i}</td></tr>' for i in range(150)) +
                            '</table>', encoding='utf-8')
            note = folder / 'rules.txt'
            note.write_text('Use all rows\n', encoding='utf-8')
            source = f'''
import json
tables = tools.inspect_html(path={str(html)!r}, section='tables')
output = {str(folder / 'rows.json')!r}
summary = tools.inspect_html(path={str(html)!r}, section='rows', table_index=tables['items'][0]['index'], output_path=output)
with open(output, encoding='utf-8') as f:
    table = json.load(f)
assert summary['exported_count'] == table['total'] == len(table['items'])
rows = table['items'][1:]
rules = tools.inspect_document(path={str(note)!r})
check = tools.verify_evidence(kind='file', path={str(note)!r})
print(json.dumps({{'count': len(rows), 'sum': sum(int(r['cells'][1]['text']) for r in rows),
                   'first_id': rows[0]['cells'][0]['text'], 'rule': rules['text'], 'check': check}}))
'''
            result = run_code(source)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output['count'], 150)
            self.assertEqual(output['sum'], sum(range(150)))
            self.assertEqual(output['first_id'], '000')
            self.assertIn('Use all rows', output['rule'])
            self.assertTrue(output['check']['passed'])

    def test_code_errors_return_failure(self):
        result = run_code("tools.inspect_html(path='/missing.html', section='tables')")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FileNotFoundError', result.stderr)

    def test_removed_table_rows_is_not_available(self):
        result = run_code("print(hasattr(tools, 'table_rows'))")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'False')
        self.assertEqual(_describe_catalog('table_rows', 'python_api')['matches'], [])

    def test_published_python_api_examples_execute(self):
        for name in ('inspect_html', 'inspect_document', 'verify_evidence', 'search_skill'):
            with self.subTest(name=name):
                entry = _describe_catalog(name, 'python_api')['matches'][0]
                result = run_code(entry['example'])
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_skill_can_be_read_in_code_and_unknown_skill_is_rejected(self):
        result = run_code("print('pandas' in tools.search_skill(name='table_manipulate'))")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'True')
        result = run_code("tools.search_skill(name='../other')")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Skill not found', result.stderr)
