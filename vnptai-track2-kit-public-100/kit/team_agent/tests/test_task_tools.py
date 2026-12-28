import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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

    def test_pdf_reports_all_pages_and_reads_d1_second_page(self):
        path = Path(__file__).resolve().parents[2] / 'tasks/examples/d1.tra-cuu-doanh-so.s0001/environment/files/quy_uoc_bao_cao_doanh_so.pdf'
        first = inspect_document({'path': str(path)})
        self.assertEqual(first['total_pages'], 2)
        self.assertEqual(first['offset'], 0)
        self.assertEqual(first['next_page_offset'], 1)
        self.assertFalse(first['truncated'])
        self.assertEqual(len(first['next_pages_preview']), 1)
        self.assertEqual(first['next_pages_preview'][0]['offset'], 1)
        self.assertIn('Điều 7', first['next_pages_preview'][0]['text'])
        self.assertIn('Nội bộ', first['next_pages_preview'][0]['text'])
        self.assertIsNone(first['next_preview_offset'])
        second = inspect_document({'path': str(path), 'offset': first['next_page_offset']})
        self.assertIn('Điều 7', second['text'])
        self.assertIn('Nội bộ', second['text'])
        self.assertIsNone(second['next_page_offset'])
        with self.assertRaisesRegex(ValueError, 'out of range'):
            inspect_document({'path': str(path), 'offset': 2})

    def test_pdf_long_page_tracks_character_and_page_offsets_separately(self):
        def run(command, **kwargs):
            text = 'Pages: 2\n' if command[0] == 'pdfinfo' else 'a' * 7000
            return SimpleNamespace(returncode=0, stdout=text, stderr='')
        with patch('team_agent.task_tools.subprocess.run', side_effect=run):
            first = inspect_document({'path': '/tmp/example.pdf'})
            self.assertTrue(first['truncated'])
            self.assertEqual(first['next_char_offset'], 6000)
            self.assertEqual(first['next_page_offset'], 1)
            rest = inspect_document({'path': '/tmp/example.pdf', 'offset': 0, 'char_offset': 6000})
            self.assertEqual(len(rest['text']), 1000)
            self.assertFalse(rest['truncated'])
            self.assertEqual(rest['next_page_offset'], 1)

    def test_pdf_empty_text_warns_to_inspect_image(self):
        def run(command, **kwargs):
            return SimpleNamespace(returncode=0, stdout='Pages: 1\n' if command[0] == 'pdfinfo' else '\f', stderr='')
        with patch('team_agent.task_tools.subprocess.run', side_effect=run):
            result = inspect_document({'path': '/tmp/scanned.pdf'})
            self.assertIn('rendered image', result['warning'])

    def test_pdf_preview_pagination_and_scanned_page_warning(self):
        def run(command, **kwargs):
            if command[0] == 'pdfinfo':
                text = 'Pages: 35\n'
            else:
                first = int(command[command.index('-f') + 1])
                last = int(command[command.index('-l') + 1])
                text = ''.join(('' if n == 3 else f'Page {n}. Next sentence. Third.') + '\f' for n in range(first, last + 1))
            return SimpleNamespace(returncode=0, stdout=text, stderr='')
        with patch('team_agent.task_tools.subprocess.run', side_effect=run):
            first = inspect_document({'path': '/tmp/many.pdf'})
            self.assertEqual(len(first['next_pages_preview']), 30)
            self.assertEqual(first['next_preview_offset'], 31)
            self.assertIn('warning', first['next_pages_preview'][1])
            self.assertNotIn('Third', first['next_pages_preview'][0]['text'])
            rest = inspect_document({'path': '/tmp/many.pdf', 'preview_offset': first['next_preview_offset']})
            self.assertEqual([p['offset'] for p in rest['next_pages_preview']], [31, 32, 33, 34])
            self.assertIsNone(rest['next_preview_offset'])

    def test_xlsx_fixture_reads_sheet_and_rows_without_external_packages(self):
        path = Path(__file__).resolve().parents[2] / 'tasks/examples/d2.tra-nhieu-ma.s0004/environment/files/data.xlsx'
        self.assertIn('Sheet1', inspect_document({'path': str(path)})['sheets'])
        result = inspect_document({'path': str(path), 'sheet': 'Sheet1', 'offset': 4, 'count': 2})
        rows = json.loads(result['text'])
        self.assertEqual([row['row'] for row in rows], [5, 6])
        self.assertIn('C5', rows[0]['cells'])


if __name__ == '__main__':
    unittest.main()
