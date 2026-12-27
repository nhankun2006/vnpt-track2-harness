import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from team_agent.task_tools import inspect_html, LIMIT

HTML = '''<html><head><title>Report</title><base href="/app/"></head><body>
<h1>Sales <em>today</em></h1><script><h1>ignore</h1></script>
<a href="orders">Orders</a><form method="post" action="save"><input name="id" value="42">
<input type="password" name="pw" value="secret"><button>Save</button></form>
<table id="first"><caption>Sales</caption><tr><th>Item</th><th>Price</th></tr>
<tr><td>A</td><td>5</td></tr><tr><td>B</td><td>6</td></tr></table>
<table id="second"><tr><td>Other</td></tr></table></body></html>'''


class HtmlToolTests(unittest.TestCase):
    def test_http_extracts_structured_data_and_pages_table_rows(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.headers.get('Cookie') == 'session=test' else 403)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(HTML.encode())
            def log_message(self, *args):
                pass
        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                cookie = Path(folder) / 'cookie'
                cookie.write_text('session=test')
                args = {'url': f'http://127.0.0.1:{server.server_port}/report', 'cookie_file': str(cookie)}
                result = inspect_html(args)
                self.assertEqual(result['status'], 200)
                self.assertEqual(result['title'], 'Report')
                self.assertEqual(result['items'][0]['text'], 'Sales today')
                self.assertEqual(result['items'][1]['href'], f'http://127.0.0.1:{server.server_port}/app/orders')
                form = next(x for x in result['items'] if x['kind'] == 'form')
                self.assertEqual(form['method'], 'POST')
                self.assertEqual(form['controls'][1]['value'], '[redacted]')
                args.update(section='tables')
                self.assertEqual([x['row_count'] for x in inspect_html(args)['items']], [3, 1])
                args.update(section='rows', table_index=0, offset=1, count=1)
                page = inspect_html(args)
                self.assertEqual(page['items'][0]['cells'][0]['text'], 'A')
                self.assertEqual(page['next_offset'], 2)
                args['offset'] = page['next_offset']
                self.assertEqual(inspect_html(args)['items'][0]['cells'][0]['text'], 'B')
                args['table_index'] = 9
                with self.assertRaises(ValueError):
                    inspect_html(args)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_output_budget_and_continuation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.html'
            path.write_text('<title>x</title>' + ''.join(f'<a href="/{i}">{"x" * 300}</a>' for i in range(100)), encoding='utf-8')
            args = {'path': str(path), 'section': 'links', 'count': 100}
            seen = []
            while True:
                page = inspect_html(args)
                self.assertLessEqual(len(json.dumps(page, ensure_ascii=True)), LIMIT)
                seen.extend(page['items'])
                if page['next_offset'] is None:
                    break
                args['offset'] = page['next_offset']
            self.assertEqual(len(seen), 100)
            self.assertEqual(seen[-1]['href'], '/99')

    def test_source_and_size_validation(self):
        with self.assertRaises(ValueError):
            inspect_html({})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'big.html'
            path.write_bytes(b'x' * 2_000_001)
            with self.assertRaises(ValueError):
                inspect_html({'path': str(path)})


if __name__ == '__main__':
    unittest.main()
