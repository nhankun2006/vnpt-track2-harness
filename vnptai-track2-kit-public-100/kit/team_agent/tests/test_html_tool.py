import base64
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from team_agent.task_tools import download_attachment, extract_snapshot, inspect_html, LIMIT

HTML = '''<html><head><title>Report</title><base href="/app/"></head><body>
<h1>Sales <em>today</em></h1><script><h1>ignore</h1></script>
<a href="orders">Orders</a><form method="post" action="save"><input name="id" value="42">
<input type="password" name="pw" value="secret"><button>Save</button></form>
<table id="first"><caption>Sales</caption><tr><th>Item</th><th>Price</th></tr>
<tr><td>A</td><td>5</td></tr><tr><td>B</td><td>6</td></tr></table>
<table id="second"><tr><td>Other</td></tr></table></body></html>'''


class HtmlToolTests(unittest.TestCase):
    def snapshot(self, html):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.html'
            path.write_text(html)
            meta = inspect_html({'path': str(path)})
            self.addCleanup(Path(meta['output_path']).unlink)
            return meta

    def test_navigation_refs_are_scoped_and_read_only(self):
        meta = self.snapshot(HTML)
        link, form = meta['navigation']
        self.assertEqual(link['label'], 'Orders')
        self.assertNotIn('secret', json.dumps(meta))
        self.assertEqual(extract_snapshot(path=meta['output_path'], ref=link['ref'])['href'], '/app/orders')
        controls = extract_snapshot(path=meta['output_path'], ref=form['ref'])['controls']
        self.assertEqual(controls[1]['value'], '[redacted]')
        other = self.snapshot(HTML)
        with self.assertRaisesRegex(ValueError, 'stale'):
            extract_snapshot(path=other['output_path'], ref=link['ref'])
        with self.assertRaisesRegex(ValueError, 'Missing snapshot'):
            extract_snapshot(path=meta['output_path'], ref=link['ref'][:-1] + '9')

    def test_schema_extracts_all_rows_and_keeps_detail_links_out_of_navigation(self):
        meta = self.snapshot('<table><tr><th>Mã</th><th>State</th></tr>' +
            ''.join(f'<tr><td><a href="/detail/{i}">{i:05}</a></td><td>ok</td></tr>'
                    for i in range(2646)) + '</table><a href="/next">Next</a>')
        self.assertLess(len(json.dumps(meta)), 800)
        self.assertNotIn('detail', json.dumps(meta))
        self.assertEqual([n['label'] for n in meta['navigation']], ['Next'])
        path = meta['output_path']
        self.assertEqual(extract_snapshot(path=path, ref=meta['navigation'][0]['ref'])['href'], '/next')
        rows = extract_snapshot(path=path, ref=meta['tables'][0]['ref'], fields={
            'id': 'Mã', 'url': {'column': 0, 'attr': 'href'}})
        self.assertEqual(len(rows), 2646)
        self.assertEqual(rows[0], {'id': '00000', 'url': '/detail/0'})
        self.assertEqual(rows[-1]['url'], '/detail/2645')

    def test_explicit_fields_for_ambiguous_tables(self):
        meta = self.snapshot('<table><tr><td>first</td><td><a href="/a">A</a>'
                             '<a href="/b">B</a></td></tr></table>'
                             '<table><tr><th>x</th><th>x</th></tr><tr><td>1</td><td>2</td></tr></table>'
                             '<table><tr><th>ID</th></tr><tr><td colspan="2">1</td></tr></table>')
        def read(i, fields=None):
            return extract_snapshot(path=meta['output_path'], ref=meta['tables'][i]['ref'], fields=fields)
        with self.assertRaisesRegex(ValueError, 'indices'):
            read(0)
        self.assertEqual(read(0, {'id': 0}), [{'id': 'first'}])
        self.assertEqual(len(read(0, {'all': {'column': 1, 'attr': 'links'}})[0]['all']), 2)
        with self.assertRaisesRegex(ValueError, 'Multiple links'):
            read(0, {'link': {'column': 1, 'attr': 'href'}})
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            read(1, {'id': 'x'})
        self.assertEqual(read(1, {'id': 1}), [{'id': '2'}])
        with self.assertRaisesRegex(ValueError, 'merged'):
            read(2)

    def test_summary_limits_navigation_and_exposes_truncation(self):
        meta = self.snapshot(''.join(f'<a href="/{i}">Link {i}</a>' for i in range(20)))
        self.assertEqual(len(meta['navigation']), 10)
        self.assertTrue(meta['navigation_truncated'])
        self.assertEqual(len(json.loads(Path(meta['output_path']).read_text())['links']), 20)
        self.assertLessEqual(len(json.dumps(meta)), LIMIT)

    def test_download_attachment(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.headers.get('Cookie') == 'session=test' else 403)
                self.send_header('Content-Type', 'application/pdf' if self.path == '/file' else 'text/html')
                self.end_headers()
                self.wfile.write(b'%PDF-1.4' if self.path == '/file' else b'<html>Login</html>')

            def log_message(self, *args):
                pass

        with HTTPServer(('127.0.0.1', 0), Handler) as server, tempfile.TemporaryDirectory() as folder:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                cookie = Path(folder) / 'cookie'
                cookie.write_text('session=test')
                page = f'http://127.0.0.1:{server.server_port}/inbox'
                path = Path(download_attachment(page_url=page, href='/file', cookie_file=cookie))
                self.addCleanup(path.unlink)
                self.assertEqual(path.suffix, '.pdf')
                self.assertEqual(path.read_bytes(), b'%PDF-1.4')
                for href in ('/login', '//other.invalid/file', 'file:///tmp/file'):
                    with self.assertRaises(ValueError):
                        download_attachment(page_url=page, href=href, cookie_file=cookie)
            finally:
                server.shutdown()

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
                args = {'url': f'http://127.0.0.1:{server.server_port}/report', 'cookie_file': str(cookie), 'section': 'overview'}
                result = inspect_html(args)
                self.assertEqual(result['status'], 200)
                self.assertEqual(result['title'], 'Report')
                self.assertEqual(result['items'][0]['text'], 'Sales today')
                self.assertEqual(next(x for x in result['items'] if x['kind'] == 'link')['href'], f'http://127.0.0.1:{server.server_port}/app/orders')
                form = next(x for x in result['items'] if x['kind'] == 'form')
                self.assertEqual(form['method'], 'POST')
                self.assertEqual(form['controls'][1]['value'], '[redacted]')
                plain = inspect_html({'url': args['url'], 'cookie_file': str(cookie), 'section': 'content'})
                self.assertIn(f'Orders link: http://127.0.0.1:{server.server_port}/app/orders', plain['text'])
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

    def test_default_snapshot_keeps_all_sections_and_rows_outside_context(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.html'
            long_value = 'A' * 700
            path.write_text(HTML.replace('<td>A</td>', f'<td><a href="orders/1">{long_value}</a></td>')
                                .replace('</body>', f'<p>{long_value}</p></body>'))
            meta = inspect_html({'path': str(path)})
            other = inspect_html({'path': str(path)})
            for result in (meta, other):
                self.addCleanup(Path(result['output_path']).unlink)
            self.assertNotEqual(meta['output_path'], other['output_path'])
            path.unlink()
            self.assertNotIn(long_value, json.dumps(meta))
            self.assertNotIn('rows', meta['tables'][0])
            self.assertEqual(meta['tables'][0]['headers'], ['Item', 'Price'])
            self.assertEqual(meta['table_count'], 2)
            snapshot = Path(meta['output_path'])
            self.assertEqual(snapshot.stat().st_mode & 0o077, 0)
            page = json.loads(snapshot.read_text())
            self.assertIn(long_value, page['content'])
            self.assertEqual(page['text'][0]['text'], long_value)
            self.assertEqual(page['headings'][0]['text'], 'Sales today')
            self.assertEqual(page['forms'][0]['controls'][1]['value'], '[redacted]')
            self.assertEqual(page['links'][0]['href'], '/app/orders')
            self.assertEqual([len(t['rows']) for t in page['tables']], [3, 1])
            cell = page['tables'][0]['rows'][1]['cells'][0]
            self.assertEqual(cell['text'], long_value)
            self.assertEqual(cell['links'][0]['href'], '/app/orders/1')

    def test_explicit_plain_content_strips_tags_keeps_text_and_link_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.html'
            path.write_text('<html><head><title>Title</title><style>noise</style></head><body>'
                            '<div>Hello <strong>world</strong> &amp; team <a href="/orders"><span>Orders</span></a></div>'
                            '<table><tr><td>One</td><td>Two</td></tr></table>'
                            '<script>hidden script</script><template>hidden template</template></body></html>', encoding='utf-8')
            result = inspect_html({'path': str(path), 'section': 'content'})
            self.assertEqual(result['section'], 'content')
            self.assertEqual(result['table_count'], 1)
            self.assertEqual(result['title'], 'Title')
            self.assertIn('Hello world & team Orders link: /orders', result['text'])
            self.assertIn('One', result['text'])
            self.assertIn('Two', result['text'])
            self.assertNotIn('<strong>', result['text'])
            self.assertNotIn('hidden script', result['text'])
            self.assertNotIn('hidden template', result['text'])
            self.assertIsNone(result['next_char_offset'])

    def test_explicit_plain_content_continues_without_losing_text(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'long.html'
            expected = 'Việt Nam ' * 1500 + 'end'
            path.write_text('<body><div>' + expected + '</div></body>', encoding='utf-8')
            args = {'path': str(path), 'section': 'content'}
            pages = []
            while True:
                page = inspect_html(args)
                self.assertLessEqual(len(json.dumps(page, ensure_ascii=True)), LIMIT)
                pages.append(page['text'])
                if page['next_char_offset'] is None:
                    break
                self.assertGreater(page['next_char_offset'], args.get('char_offset', 0))
                args['char_offset'] = page['next_char_offset']
            self.assertGreater(len(pages), 1)
            self.assertEqual(''.join(pages), expected)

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

    def test_filter_and_export_all_rows_without_preview_truncation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.html'
            target = Path(folder) / 'rows.json'
            text = 'X' * 350
            path.write_text('<table><tr><th>Name</th><th>Status</th></tr>' +
                            ''.join(f'<tr><td><a href="/items/{i}">{text}{i}</a></td><td>{"Done" if i % 2 == 0 else "New"}</td></tr>' for i in range(10)) + '</table>', encoding='utf-8')
            args = {'path': str(path), 'section': 'rows', 'table_index': 0, 'filter_text': 'done',
                    'filter_column': 1, 'count': 1, 'output_path': str(target)}
            result = inspect_html(args)
            self.assertEqual(result['total'], 5)
            self.assertEqual(result['exported_count'], 5)
            self.assertNotIn('items', result)
            self.assertNotIn('next_offset', result)
            self.assertEqual(result['headers'], ['Name', 'Status'])
            self.assertEqual(result['row_count'], 11)
            self.assertEqual(result['output_path'], str(target))
            self.assertNotIn(text, json.dumps(result))
            export = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(len(export['items']), 5)
            self.assertEqual(export['items'][0]['cells'][0]['text'], text + '0')
            self.assertEqual(export['items'][0]['cells'][0]['links'][0]['href'], '/items/0')
            with self.assertRaises(FileExistsError):
                inspect_html(args)
            args['output_path'] = str(path)
            with self.assertRaises(ValueError):
                inspect_html(args)

    def test_redirect_does_not_send_cookie_to_another_origin(self):
        seen = []
        class Destination(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get('Cookie'))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'<title>Done</title>')
            def log_message(self, *args):
                pass
        destination = HTTPServer(('127.0.0.1', 0), Destination)
        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header('Location', f'http://127.0.0.1:{destination.server_port}/')
                self.end_headers()
            def log_message(self, *args):
                pass
        redirect = HTTPServer(('127.0.0.1', 0), Redirect)
        threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (redirect, destination)]
        for thread in threads:
            thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                cookie = Path(folder) / 'cookie'
                cookie.write_text('session=secret')
                result = inspect_html({'url': f'http://127.0.0.1:{redirect.server_port}/', 'cookie_file': str(cookie)})
                self.addCleanup(Path(result['output_path']).unlink)
                self.assertEqual(result['title'], 'Done')
                self.assertEqual(seen, [None])
        finally:
            for server in (redirect, destination):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join()

    def test_overview_includes_prose_and_table_headers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'page.html'
            path.write_text('<h1>Report</h1><p>Figures exclude refunds.</p><table><tr><th>Month</th><th>Total</th></tr></table>', encoding='utf-8')
            items = inspect_html({'path': str(path), 'section': 'overview'})['items']
            self.assertEqual(next(x for x in items if x['kind'] == 'text')['text'], 'Figures exclude refunds.')
            self.assertEqual(next(x for x in items if x['kind'] == 'table')['headers'], ['Month', 'Total'])

    def test_helper_cli_exports_rows_in_one_call(self):
        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / 'page.html'
            export = Path(folder) / 'out.json'
            page.write_text('<table><tr><td>hello</td></tr></table>', encoding='utf-8')
            payload = {'operation': 'inspect_html', 'args': {'path': str(page), 'section': 'rows', 'table_index': 0, 'output_path': str(export)}}
            encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
            helper = Path(__file__).resolve().parents[1] / 'task_tools.py'
            completed = subprocess.run([sys.executable, str(helper), encoded], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(completed.stdout)['exported_count'], 1)
            self.assertEqual(json.loads(export.read_text())['items'][0]['cells'][0]['text'], 'hello')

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
