import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from team_agent.task_tools import inspect_document, verify


class TaskToolsTests(unittest.TestCase):
    def test_file_checks_structure_and_reports_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'answer.json'
            path.write_text('{"q1": 5}', encoding='utf-8')
            result = verify({'kind': 'file', 'path': str(path), 'format': 'json', 'required_keys': ['q1', 'q2']})
            self.assertFalse(result['passed'])
            self.assertFalse(result['checks']['required_keys'])
            self.assertTrue(verify({'kind': 'file', 'path': str(path), 'format': 'json', 'required_keys': ['q1']})['passed'])
            self.assertFalse(verify({'kind': 'file', 'path': str(path / 'missing')})['passed'])

    def test_data_check_uses_decimal_and_detects_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'values.csv'
            path.write_text('amount\n0.1\n0.2\n', encoding='utf-8')
            args = {'kind': 'data', 'path': str(path), 'column': 'amount', 'expected_sum': '0.3'}
            self.assertTrue(verify(args)['passed'])
            args['expected_sum'] = '0.4'
            self.assertFalse(verify(args)['passed'])

    def test_web_reads_with_cookie_and_checks_status_and_content(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.headers.get('Cookie') == 'session=test' else 403)
                self.end_headers()
                self.wfile.write(b'updated')
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                cookie = Path(folder) / 'cookie'
                cookie.write_text('session=test')
                args = {'kind': 'web', 'url': f'http://127.0.0.1:{server.server_port}/', 'cookie_file': str(cookie), 'contains': 'updated'}
                self.assertTrue(verify(args)['passed'])
                args['contains'] = 'not present'
                self.assertFalse(verify(args)['passed'])
                del args['cookie_file']
                args['expected_status'] = 403
                args.pop('contains')
                self.assertTrue(verify(args)['passed'])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_document_output_is_bounded_and_can_continue(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'long.txt'
            path.write_text('a' * 7000, encoding='utf-8')
            first = inspect_document({'path': str(path)})
            self.assertEqual(len(first['text']), 6000)
            self.assertTrue(first['truncated'])
            second = inspect_document({'path': str(path), 'char_offset': first['next_char_offset']})
            self.assertEqual(second['text'], 'a' * 1000)
            self.assertFalse(second['truncated'])

    def test_xlsx_fixture_reads_sheet_and_rows_without_external_packages(self):
        path = Path(__file__).resolve().parents[2] / 'tasks/examples/d2.tra-nhieu-ma.s0004/environment/files/data.xlsx'
        self.assertIn('Sheet1', inspect_document({'path': str(path)})['sheets'])
        result = inspect_document({'path': str(path), 'sheet': 'Sheet1', 'offset': 4, 'count': 2})
        rows = json.loads(result['text'])
        self.assertEqual([row['row'] for row in rows], [5, 6])
        self.assertIn('C5', rows[0]['cells'])


if __name__ == '__main__':
    unittest.main()
