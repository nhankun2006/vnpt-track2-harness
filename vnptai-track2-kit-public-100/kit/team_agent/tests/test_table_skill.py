import base64
import os
import tempfile
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TableSkillTests(unittest.TestCase):
    def test_example_filters_before_fetching_distinct_links(self):
        skill = ROOT / 'skills' / 'table_manipulate' / 'SKILL.md'
        example = skill.read_text().split('```python\n')[1].split('```')[0]
        fixture = """
from unittest.mock import MagicMock, patch
import urllib.request
pages = {
    '/orders': '<table><tr><th>ID</th><th>status</th></tr>' + ''.join(
        f'<tr><td><a href="/{key}">{key}</a></td><td>{state}</td></tr>'
        for key, state in [('01','done'), ('02','pending'), ('01','done'), ('03','done')]) + '</table>',
    '/01': '<table><tr><th>SKU</th></tr><tr><td>A</td></tr></table>',
    '/03': '<table><tr><th>SKU</th></tr><tr><td>B</td></tr></table>',
}
seen = []
def fetch(request, timeout):
    seen.append(request.selector)
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.geturl.return_value = request.full_url
    response.headers.get_content_charset.return_value = 'utf-8'
    response.read.return_value = pages[request.selector].encode()
    return response
patch('urllib.request.build_opener', return_value=MagicMock(open=fetch)).start()
"""
        source = fixture + example.replace("cookie_file='/app/.session'", "cookie_file=None")
        source += "\nassert seen == ['/orders', '/01', '/03'], seen\n"
        payload = base64.urlsafe_b64encode(source.encode()).decode()
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, ROOT / 'code_mode.py', ROOT / 'task_tools.py', skill, payload],
                                capture_output=True, text=True, timeout=15, env={**os.environ, 'TMPDIR': folder})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("'unique_skus': 2", result.stdout)
