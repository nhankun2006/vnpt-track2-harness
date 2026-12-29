"""Bounded document inspection and explicit, read-only checks inside the task container."""
from __future__ import annotations

import base64
import csv
import json
import os
import posixpath
import re
import secrets
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import urllib.parse
from html.parser import HTMLParser
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree

LIMIT = 6000
PDF_PREVIEW_BATCH = 30
PDF_PREVIEW_TEXT_LIMIT = 2500
PDF_RESPONSE_LIMIT = 14000


def bounded(text, args):
    start = int(args.get('char_offset', 0))
    if start < 0:
        raise ValueError('char_offset must be nonnegative')
    end = min(start + LIMIT, len(text))
    return {'text': text[start:end], 'truncated': end < len(text), 'next_char_offset': end if end < len(text) else None}


def _pdf_page_preview(text):
    """Approximate the first two sentences; keep numbered headings together."""
    normalized = re.sub(r'\s+', ' ', text).strip()
    parts = re.split(r'(?<=[.!?])\s+', normalized) if normalized else []
    if len(parts) > 1 and re.fullmatch(r'(?:Điều|Article|Section|Mục)\s+\d+[.?!]', parts[0], re.IGNORECASE):
        parts[:2] = [parts[0] + ' ' + parts[1]]
    preview = ' '.join(parts[:2])
    result = {'text': preview[:PDF_PREVIEW_TEXT_LIMIT], 'truncated': len(preview) > PDF_PREVIEW_TEXT_LIMIT}
    if not normalized:
        result['warning'] = 'No text extracted; inspect the page image if relevant.'
    return result


def read_file(args):
    path = Path(args['path'])
    offset = int(args.get('offset', 0))
    count = int(args.get('count', 30))
    if offset < 0 or not 1 <= count <= 100:
        raise ValueError('offset must be nonnegative and count must be 1..100')
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        # PDF offsets refer to zero-based pages, with a maximum of one page per request.
        info = subprocess.run(['pdfinfo', str(path)], capture_output=True, text=True, timeout=30,
                              env={**os.environ, 'LC_ALL': 'C'})
        if info.returncode:
            raise ValueError(f'Could not inspect PDF metadata: {info.stderr[:400]}')
        match = re.search(r'^Pages:\s*(\d+)\s*$', info.stdout, re.MULTILINE)
        if not match or int(match.group(1)) < 1:
            raise ValueError('Could not determine PDF page count from pdfinfo')
        total_pages = int(match.group(1))
        if offset >= total_pages:
            raise ValueError(f'PDF page offset {offset} is out of range; total_pages={total_pages}')
        result = subprocess.run(['pdftotext', '-f', str(offset + 1), '-l', str(offset + 1), '-layout', str(path), '-'], capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise ValueError(result.stderr[:500])
        text = result.stdout
        page = {'unit': 'page', 'offset': offset, 'total_pages': total_pages,
                'next_page_offset': offset + 1 if offset + 1 < total_pages else None,
                **bounded(text, args),
                'next_pages_preview': [], 'next_preview_offset': None,
                'note': 'truncated and next_char_offset refer only to this page. Previews approximate the first two sentences of later pages; use next_preview_offset to continue a limited preview list. Read relevant pages in full. Scan/image PDFs require visual inspection.'}
        if not text.strip('\x0c \t\r\n'):
            page['warning'] = 'No text extracted from this page; inspect a rendered image for scanned or image-only content.'
        preview_start = int(args.get('preview_offset', offset + 1))
        if not offset + 1 <= preview_start <= total_pages:
            raise ValueError('preview_offset must refer to a later page or total_pages')
        if preview_start < total_pages:
            preview_end = min(total_pages, preview_start + PDF_PREVIEW_BATCH)
            previews = subprocess.run(['pdftotext', '-f', str(preview_start + 1), '-l', str(preview_end), '-layout', str(path), '-'], capture_output=True, text=True, timeout=30)
            if previews.returncode:
                raise ValueError(f'Could not extract PDF page previews: {previews.stderr[:400]}')
            chunks = previews.stdout.split('\x0c')
            if len(chunks) < preview_end - preview_start:
                raise ValueError('Could not separate PDF page previews')
            for index, chunk in enumerate(chunks[:preview_end - preview_start], preview_start):
                page['next_pages_preview'].append({'offset': index, **_pdf_page_preview(chunk)})
                if len(json.dumps(page, ensure_ascii=False)) > PDF_RESPONSE_LIMIT:
                    page['next_pages_preview'].pop()
                    page['next_preview_offset'] = index
                    break
            else:
                if preview_end < total_pages:
                    page['next_preview_offset'] = preview_end
        return page
    if suffix in ('.xlsx', '.xlsm'):
        ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
              'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
              'p': 'http://schemas.openxmlformats.org/package/2006/relationships'}
        with zipfile.ZipFile(path) as archive:
            workbook = ElementTree.fromstring(archive.read('xl/workbook.xml'))
            sheets = workbook.findall('s:sheets/s:sheet', ns)
            names = [s.get('name') for s in sheets]
            if not args.get('sheet'):
                return {'sheets': names, 'note': 'Specify sheet to inspect rows; cached formula values may be missing.'}
            sheet = next((s for s in sheets if s.get('name') == args['sheet']), None)
            if sheet is None:
                raise ValueError('sheet not found')
            rels = ElementTree.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
            rel_id = sheet.get('{%s}id' % ns['r'])
            target = next((r.get('Target') for r in rels if r.get('Id') == rel_id), None)
            if not target:
                raise ValueError('sheet relationship missing')
            target = target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join('xl', target))
            if not target.startswith('xl/'):
                raise ValueError('invalid worksheet path')
            shared = []
            if 'xl/sharedStrings.xml' in archive.namelist():
                strings = ElementTree.fromstring(archive.read('xl/sharedStrings.xml'))
                shared = [''.join(t.text or '' for t in si.findall('.//s:t', ns)) for si in strings.findall('s:si', ns)]
            root = ElementTree.fromstring(archive.read(target))
            rows = []
            for row in root.findall('s:sheetData/s:row', ns):
                row_num = int(row.get('r', '0'))
                if not offset < row_num <= offset + count:
                    continue
                cells = {}
                for cell in row.findall('s:c', ns):
                    ref = cell.get('r', '')
                    match = re.match(r'([A-Z]+)', ref)
                    if not match:
                        continue
                    col = 0
                    for ch in match.group(1):
                        col = col * 26 + ord(ch) - 64
                    if col > 30:
                        continue
                    value = cell.findtext('s:v', default='', namespaces=ns)
                    formula = cell.findtext('s:f', namespaces=ns)
                    if formula is not None and not args.get('data_only', True):
                        value = '=' + formula
                    elif cell.get('t') == 's' and value:
                        value = shared[int(value)]
                    elif cell.get('t') == 'inlineStr':
                        value = ''.join(t.text or '' for t in cell.findall('.//s:t', ns))
                    cells[ref] = value[:300]
                rows.append({'row': row_num, 'cells': cells})
            text = json.dumps(rows, ensure_ascii=False)
            return {'unit': 'row', 'offset': offset, **bounded(text, args), 'note': 'At most 30 columns; values are raw, dates may be serial numbers and formula caches may be missing.'}
    if suffix == '.docx':
        with zipfile.ZipFile(path) as archive:
            root = ElementTree.fromstring(archive.read('word/document.xml'))
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        lines = [''.join(n.text or '' for n in p.findall('.//w:t', ns)) for p in root.findall('.//w:p', ns)]
    elif suffix in ('.txt', '.md', '.csv', '.json', '.jsonl', '.log'):
        with path.open(encoding='utf-8-sig', errors='replace') as stream:
            import itertools
            lines = list(itertools.islice(stream, offset, offset + count))
        offset_for_slice = 0
    else:
        raise ValueError('supported: PDF, XLSX/XLSM, DOCX, TXT, MD, CSV, JSON, JSONL, LOG')
    selected = lines[offset_for_slice if suffix != '.docx' else offset:][:count]
    text = '\n'.join(line.rstrip('\n') for line in selected)
    return {'unit': 'paragraph' if suffix == '.docx' else 'line', 'offset': offset, **bounded(text, args)}


def verify(args):
    kind = args['kind']
    if kind == 'file':
        path = Path(args['path'])
        checks = {'is_file': path.is_file()}
        if checks['is_file']:
            checks['nonempty'] = path.stat().st_size > 0
            fmt = args.get('format')
            if fmt == 'json':
                with path.open(encoding='utf-8-sig') as f:
                    value = json.load(f)
                keys = args.get('required_keys', [])
                checks['required_keys'] = isinstance(value, dict) and all(k in value for k in keys)
            elif fmt == 'csv':
                with path.open(encoding='utf-8-sig', newline='') as f:
                    reader = csv.reader(f)
                    header = next(reader, [])
                    rows = sum(1 for _ in reader)
                checks['header'] = not args.get('columns') or header == args['columns']
                if 'row_count' in args:
                    checks['row_count'] = rows == args['row_count']
            elif fmt in ('xlsx', 'docx', 'pdf'):
                if fmt == 'pdf':
                    with path.open('rb') as f:
                        checks['format'] = f.read(5) == b'%PDF-'
                else:
                    with zipfile.ZipFile(path) as archive:
                        checks['format'] = ('xl/workbook.xml' if fmt == 'xlsx' else 'word/document.xml') in archive.namelist()
            elif fmt is not None:
                raise ValueError('unsupported format')
        return {'kind': kind, 'checks': checks, 'passed': all(checks.values()), 'scope': 'Only the specified existence, format and structure checks; content correctness is not established.'}
    if kind == 'web':
        url = args['url']
        if not url.startswith(('http://', 'https://')):
            raise ValueError('web verification requires an HTTP(S) URL')
        headers = {}
        if args.get('cookie_file'):
            headers['Cookie'] = Path(args['cookie_file']).read_text(encoding='utf-8').strip()
        req = urllib.request.Request(url, headers=headers, method='GET')
        try:
            response = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            body = response.read(1000001)
            checks = {'status': response.status == int(args.get('expected_status', 200))}
        if args.get('contains') is not None:
            if len(body) > 1000000:
                raise ValueError('response too large for a complete contains check')
            checks['contains'] = args['contains'] in body.decode('utf-8', errors='replace')
        return {'kind': kind, 'checks': checks, 'passed': all(checks.values()), 'scope': 'Read-only GET; confirms only the specified status and text, not the full task.'}
    if kind == 'data':
        path = Path(args['path'])
        with path.open(encoding='utf-8-sig', newline='') as f:
            rows = list(csv.DictReader(f))
        column = args['column']
        if not rows or column not in rows[0]:
            raise ValueError('CSV is empty or column is missing')
        try:
            numbers = [Decimal(row[column]) for row in rows]
            expected = Decimal(str(args['expected_sum']))
        except (InvalidOperation, TypeError, KeyError):
            raise ValueError('column values and expected_sum must be decimal numbers')
        if not expected.is_finite() or any(not n.is_finite() for n in numbers):
            raise ValueError('numbers must be finite')
        total = sum(numbers, Decimal(0))
        return {'kind': kind, 'checks': {'sum_matches': total == expected}, 'actual_sum': str(total), 'row_count': len(rows), 'passed': total == expected, 'scope': 'Checks only the specified CSV column sum; source completeness and business rules are not established.'}
    raise ValueError('kind must be file, web, or data')


class _HTMLNode:
    def __init__(self, tag='', attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []


class _HTMLTree(HTMLParser):
    VOID = set('area base br col embed hr img input link meta param source track wbr'.split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _HTMLNode()
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _HTMLNode(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _nodes(root, tags, stop=()):
    stack = list(reversed(root.children))
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            continue
        if node.tag in tags:
            yield node
        if node.tag not in stop:
            stack.extend(reversed(node.children))


def _html_text(node):
    parts, stack = [], list(reversed(node.children))
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            parts.append(item)
        elif item.tag not in ('script', 'style', 'template', 'noscript'):
            stack.extend(reversed(item.children))
    return ' '.join(' '.join(parts).split())


def _plain_html(root, resolve):
    """Extract static body text in document order, preserving href targets."""
    body = next(_nodes(root, {'body'}), root)
    blocks = {'address', 'article', 'aside', 'blockquote', 'br', 'dd', 'div',
              'dl', 'dt', 'footer', 'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
              'header', 'hr', 'li', 'main', 'nav', 'ol', 'p', 'pre', 'section',
              'table', 'td', 'th', 'tr', 'ul'}
    ignored = {'head', 'title', 'script', 'style', 'template', 'noscript'}
    parts, stack = [], [(body, False)]
    while stack:
        item, closing = stack.pop()
        if isinstance(item, str):
            parts.append(item)
            continue
        if item.tag in ignored:
            continue
        if closing:
            if item.attrs.get('href') is not None:
                parts.append(' link: ' + resolve(item.attrs['href']) + ' ')
            if item.tag in blocks:
                parts.append('\n')
            continue
        if item.tag in blocks:
            parts.append('\n')
        stack.append((item, True))
        stack.extend((child, False) for child in reversed(item.children))
    return '\n'.join(line for line in (' '.join(line.split()) for line in ''.join(parts).splitlines()) if line)


def _plain_page(text, args, source, status, title, table_count):
    start = int(args.get('char_offset', 0))
    if start < 0:
        raise ValueError('char_offset must be nonnegative')
    start = min(start, len(text))
    result = {'source': source[:200], 'status': status, 'title': title, 'section': 'content',
              'char_offset': start, 'text': '', 'next_char_offset': None, 'table_count': table_count,
              'note': 'Static HTML; no JavaScript or CSS visibility. Text and links only.'}
    low, high = start, min(len(text), start + LIMIT)
    while low < high:
        middle = (low + high + 1) // 2
        result['text'] = text[start:middle]
        result['next_char_offset'] = middle if middle < len(text) else None
        if len(json.dumps(result, ensure_ascii=True)) <= LIMIT:
            low = middle
        else:
            high = middle - 1
    result['text'] = text[start:low]
    result['next_char_offset'] = low if low < len(text) else None
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _origin(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
        raise ValueError('Expected HTTP(S) task URL without credentials')
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


def same_origin_url(page_url, href):
    if not isinstance(href, str) or not href.strip():
        raise ValueError("Expected a nonempty link")
    url = urllib.parse.urljoin(page_url, href)
    if _origin(url) != _origin(page_url):
        raise ValueError("Link must have the same origin as the page")
    return urllib.parse.urldefrag(url).url


def download_attachment(*, page_url, href, cookie_file=None):
    """Fetch a same-origin link without following redirects or exposing cookies."""
    url = same_origin_url(page_url, href)
    request = urllib.request.Request(url)
    if cookie_file:
        cookie = Path(cookie_file).read_text(encoding='utf-8').strip()
        if len(cookie.splitlines()) != 1:
            raise ValueError('Expected a single Cookie header value')
        request.add_unredirected_header('Cookie', cookie)
    limit = 20 * 1024 * 1024
    with urllib.request.build_opener(_NoRedirect()).open(request, timeout=20) as response:
        content_type = response.headers.get_content_type()
        data = response.read(limit + 1)
        filename = response.headers.get_filename() or urllib.parse.urlsplit(url).path
    if len(data) > limit:
        raise ValueError('Attachment exceeds 20 MiB')
    if not data or content_type in ('text/html', 'application/xhtml+xml') or data.lstrip().lower().startswith((b'<!doctype html', b'<html')):
        raise ValueError('Expected attachment, check login and link')
    suffix = Path(filename).suffix.lower()
    if data.startswith(b'%PDF-'):
        suffix = '.pdf'
    elif suffix == '.pdf' or content_type == 'application/pdf':
        raise ValueError('Invalid PDF, check login and link')
    elif not re.fullmatch(r'\.[a-z0-9]{1,10}', suffix):
        suffix = '.bin'
    with tempfile.NamedTemporaryFile(dir='/tmp', suffix=suffix, delete=False) as stream:
        stream.write(data)
        return stream.name


class _SafeHTMLRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            def origin(url):
                parts = urllib.parse.urlsplit(url)
                return parts.scheme.lower(), (parts.hostname or '').lower(), parts.port or (443 if parts.scheme.lower() == 'https' else 80)
            if origin(req.full_url) != origin(newurl):
                redirected.remove_header('Cookie')
        return redirected


def extract_snapshot(*, path, ref, fields=None):
    """Resolve one snapshot-local reference without network access."""
    page = json.loads(Path(path).read_text(encoding='utf-8'))
    match = re.fullmatch(r'@([a-f0-9]{8}):([tlf])(0|[1-9][0-9]{0,8})', ref) if isinstance(ref, str) else None
    if not match or match[1] != page.get('snapshot_id'):
        raise ValueError('Invalid or stale ref. Use the ref and output_path from one snapshot.')
    kind = {'t': 'tables', 'l': 'links', 'f': 'forms'}[match[2]]
    index = int(match[3])
    if index >= len(page[kind]) or page[kind][index].get('ref') != ref:
        raise ValueError('Missing snapshot element')
    element = page[kind][index]
    if kind != 'tables':
        if fields is not None:
            raise ValueError('fields applies only to tables')
        return element

    rows = element['rows']
    if not rows or len(rows) != element['row_count']:
        raise ValueError('Empty or incomplete table')
    first = rows[0]['cells']
    if not first or any(c['header'] for c in first) != all(c['header'] for c in first):
        raise ValueError('Mixed or empty header. Inspect saved cells directly.')
    has_header = all(c['header'] for c in first)
    headers = [c['text'] for c in first] if has_header else []
    if fields is None:
        if not headers or not all(headers) or len(set(headers)) != len(headers):
            raise ValueError('Supply fields with zero-based indices for missing or duplicate headers')
        fields = {h: h for h in headers}
    if not isinstance(fields, dict) or not fields:
        raise ValueError('fields must map output names to columns')
    selectors = []
    for name, spec in fields.items():
        if not isinstance(name, str) or not name:
            raise ValueError('Output names must be nonempty strings')
        attr = 'text'
        if isinstance(spec, dict):
            if set(spec) - {'column', 'attr'}:
                raise ValueError('Expected column and optional attr')
            attr = spec.get('attr', 'text')
            spec = spec.get('column')
        if isinstance(spec, str):
            if headers.count(spec) != 1:
                raise ValueError(f'Missing or ambiguous header {spec!r}. Check headers or use an index.')
            spec = headers.index(spec)
        if type(spec) is not int or not 0 <= spec < len(first) or attr not in ('text', 'href', 'links'):
            raise ValueError('Expected a zero-based column and text, href or links')
        selectors.append((name, spec, attr))

    records = []
    for i, row in enumerate(rows):
        cells = row['cells']
        if len(cells) != len(first) or any(c['rowspan'] != '1' or c['colspan'] != '1' for c in cells):
            raise ValueError(f'Irregular or merged cells at row {i}. Inspect saved cells directly.')
        if has_header and i == 0:
            continue
        item = {}
        for name, column, attr in selectors:
            cell = cells[column]
            if attr == 'href':
                links = cell['links']
                if len(links) > 1:
                    raise ValueError(f'Multiple links at row {i}, column {column}. Use attr=links.')
                item[name] = links[0]['href'] if links else None
            else:
                item[name] = cell[attr]
        records.append(item)
    return records


def _snapshot_summary(page, path):
    summary = {'section': 'snapshot', 'output_path': path, 'status': page['status'],
               'title': page['title'], 'table_count': len(page['tables']), 'tables': [],
               'link_count': len(page['links']), 'form_count': len(page['forms']),
               'tables_truncated': False, 'navigation': [], 'navigation_truncated': False}
    if not page['tables']:
        summary['text'] = page['content'][:300]
        summary['text_truncated'] = len(page['content']) > 300
    for table in page['tables']:
        headers = table['headers']
        item = {k: table[k] for k in ('ref', 'index', 'row_count')}
        item['headers'] = [h[:100] for h in headers[:20]]
        item['headers_truncated'] = item['headers'] != headers
        summary['tables'].append(item)
        if len(json.dumps(summary)) > LIMIT:
            item.update(headers=[], headers_truncated=True)
            if len(json.dumps(summary)) > LIMIT:
                summary['tables'].pop()
            summary['tables_truncated'] = len(summary['tables']) < len(page['tables'])
            break
    for element in page['links'] + page['forms']:
        if 'ref' not in element:
            continue
        item = {'ref': element['ref'], 'kind': element['kind']}
        if element['kind'] == 'link':
            item['label'] = element['text'][:80]
        else:
            item['method'] = element['method'][:12]
            item['controls_total'] = element['controls_total']
        summary['navigation'].append(item)
        if len(summary['navigation']) > 10 or len(json.dumps(summary)) > LIMIT:
            summary['navigation'].pop()
            summary['navigation_truncated'] = True
            break
    return summary


def inspect_html(args, *, follow_redirects=True):
    """Read a bounded static HTML snapshot. Offsets refer to records, not web pages."""
    source = args.get('url')
    path = args.get('path')
    if bool(source) == bool(path):
        raise ValueError('provide exactly one of url or path')
    section = args.get('section', 'content' if 'char_offset' in args else 'snapshot')
    if section not in ('snapshot', 'content', 'overview', 'headings', 'text', 'links', 'forms', 'tables', 'rows'):
        raise ValueError('invalid section')
    offset, count = int(args.get('offset', 0)), int(args.get('count', 20))
    if offset < 0 or not 1 <= count <= 100:
        raise ValueError('offset must be nonnegative and count must be 1..100')
    filter_text = args.get('filter_text')
    filter_column = args.get('filter_column')
    output_path = args.get('output_path')
    if (filter_text is not None or filter_column is not None or output_path is not None) and section != 'rows':
        raise ValueError('filter_text, filter_column and output_path require section=rows')
    if filter_text is not None and (not isinstance(filter_text, str) or not filter_text or len(filter_text) > 500):
        raise ValueError('filter_text must be a nonempty string of at most 500 characters')
    if filter_column is not None and (filter_text is None or not isinstance(filter_column, int) or isinstance(filter_column, bool) or filter_column < 0):
        raise ValueError('filter_column requires filter_text and a nonnegative zero-based index')
    if output_path is not None and (not isinstance(output_path, str) or not output_path or not Path(output_path).is_absolute()):
        raise ValueError('output_path must be an absolute path')
    if source:
        if not source.startswith(('http://', 'https://')):
            raise ValueError('url must use HTTP(S)')
        headers = {}
        if args.get('cookie_file'):
            headers['Cookie'] = Path(args['cookie_file']).read_text(encoding='utf-8').strip()
        request = urllib.request.Request(source, headers=headers, method='GET')
        redirects = _SafeHTMLRedirect() if follow_redirects else _NoRedirect()
        with urllib.request.build_opener(redirects).open(request, timeout=20) as response:
            data = response.read(2_000_001)
            source = response.geturl()
            encoding = response.headers.get_content_charset() or 'utf-8'
            status = response.status
    else:
        with Path(path).open('rb') as stream:
            data = stream.read(2_000_001)
        encoding, status = 'utf-8-sig', None
    if len(data) > 2_000_000:
        raise ValueError('HTML exceeds 2 MB; save a smaller snapshot')
    parser = _HTMLTree()
    parser.feed(data.decode(encoding, errors='replace'))
    root = parser.root
    base = next(_nodes(root, {'base'}), None)
    base_url = urllib.parse.urljoin(source or '', base.attrs.get('href', '')) if base else source or ''
    resolve = lambda value: urllib.parse.urljoin(base_url, value or '')
    title_node = next(_nodes(root, {'title'}), None)
    title = _html_text(title_node)[:120] if title_node else ''
    tables = list(_nodes(root, {'table'}, {'script', 'style', 'template', 'noscript'}))
    if section == 'content':
        return _plain_page(_plain_html(root, resolve), args, source or str(path), status, title, len(tables))

    # Keep complete values in the private snapshot, bound only inline previews.
    full = section == 'snapshot'
    # Keep links on data rows out of the compact navigation even on large pages.
    ignored = {'script', 'style', 'template', 'noscript'}
    nav = set(_nodes(root, {'a', 'form'}, ignored | {'table'})) if full else set()
    snapshot_id = secrets.token_hex(4) if full else None

    def clip(value, limit):
        return value if full else value[:limit]

    def table_info(index, table):
        caption = next(_nodes(table, {'caption'}, {'table'}), None)
        rows = list(_nodes(table, {'tr'}, {'table'}))
        headers = []
        if rows:
            headers = [_html_text(cell) for cell in _nodes(rows[0], {'th'}, {'table', 'td', 'th'})]
        return {'index': index, 'id': clip(table.attrs.get('id') or '', 160),
                'caption': clip(_html_text(caption), 200) if caption else '', 'row_count': len(rows),
                'headers': headers if full else [h[:100] for h in headers[:20]],
                'headers_truncated': not full and (len(headers) > 20 or any(len(h) > 100 for h in headers))}

    def records(section, index=None):
        if section in ('overview', 'headings'):
            for node in _nodes(root, {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}, {'script', 'style', 'template', 'noscript'}):
                yield {'kind': 'heading', 'level': int(node.tag[1]), 'text': clip(_html_text(node), 300)}
        if section in ('overview', 'text'):
            for node in _nodes(root, {'p', 'li'}, {'script', 'style', 'template', 'noscript', 'table'}):
                text = _html_text(node)
                if text:
                    yield {'kind': 'text', 'tag': node.tag, 'text': clip(text, 300)}
        if section in ('overview', 'forms'):
            for index, form in enumerate(_nodes(root, {'form'}, {'script', 'style', 'template', 'noscript'})):
                controls = []
                for control in _nodes(form, {'input', 'select', 'textarea', 'button'}, {'form'}):
                    attrs = control.attrs
                    controls.append({'tag': control.tag, 'type': clip((attrs.get('type') or ''), 80),
                                     'name': clip((attrs.get('name') or ''), 160), 'id': clip((attrs.get('id') or ''), 160),
                                     'value': ('[redacted]' if (attrs.get('type') or '').lower() == 'password' else clip((attrs.get('value') or _html_text(control)), 160)),
                                     'checked': 'checked' in attrs, 'disabled': 'disabled' in attrs})
                item = {'kind': 'form', 'index': index, 'method': clip((form.attrs.get('method') or 'get').upper(), 20),
                       'action': clip(resolve(form.attrs.get('action')), 500), 'controls': clip(controls, 12),
                       'controls_total': len(controls), 'controls_truncated': not full and len(controls) > 12}
                if form in nav:
                    item['ref'] = f'@{snapshot_id}:f{index}'
                yield item
        if section in ('overview', 'tables'):
            for index, table in enumerate(tables):
                yield {'kind': 'table', **table_info(index, table)}
        if section in ('overview', 'links'):
            links = (n for n in _nodes(root, {'a'}, ignored) if 'href' in n.attrs)
            for i, node in enumerate(links):
                item = {'kind': 'link', 'text': clip(_html_text(node), 300),
                        'href': clip(resolve(node.attrs['href']), 500)}
                if node in nav:
                    item['ref'] = f'@{snapshot_id}:l{i}'
                yield item
        if section == 'rows':
            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(tables):
                raise ValueError('rows requires a valid zero-based table_index; list tables first')
            for row_index, row in enumerate(_nodes(tables[index], {'tr'}, {'table'})):
                cells = list(_nodes(row, {'td', 'th'}, {'table', 'td', 'th'}))
                texts = [_html_text(cell) for cell in cells]
                if filter_text is not None:
                    search = texts if filter_column is None else texts[filter_column:filter_column + 1]
                    if not any(filter_text.casefold() in text.casefold() for text in search):
                        continue
                yield {'kind': 'row', 'index': row_index,
                       'cells': [{'text': text, 'header': cell.tag == 'th',
                                  'rowspan': cell.attrs.get('rowspan') or '1',
                                  'colspan': cell.attrs.get('colspan') or '1',
                                  'links': [{'text': _html_text(link), 'href': resolve(link.attrs['href'])}
                                            for link in _nodes(cell, {'a'}, {'table'}) if 'href' in link.attrs]}
                                 for cell, text in zip(cells, texts)]}
    if full:
        page = {'snapshot_id': snapshot_id, 'source': source or str(path),
                'status': status, 'title': title,
                'content': _plain_html(root, resolve)}
        for key in ('headings', 'text', 'links', 'forms', 'tables'):
            page[key] = list(records(key))
        for table in page['tables']:
            table['ref'] = f"@{page['snapshot_id']}:t{table['index']}"
            table['rows'] = list(records('rows', table['index']))
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='page-',
                                         suffix='.json', delete=False) as stream:
            try:
                json.dump(page, stream, ensure_ascii=False, separators=(',', ':'))
            except Exception:
                Path(stream.name).unlink(missing_ok=True)
                raise
        return _snapshot_summary(page, stream.name)

    all_records = list(records(section, args.get('table_index')))
    if output_path:
        destination = Path(output_path)
        if path and destination.resolve() == Path(path).resolve():
            raise ValueError('output_path must not overwrite the input HTML')
        index = args['table_index']
        info = table_info(index, tables[index])
        summary = {'source': (source or str(path))[:200], 'status': status, 'section': section,
                   'table_index': index, 'headers': info['headers'], 'row_count': info['row_count'],
                   'total': len(all_records), 'exported_count': len(all_records), 'output_path': output_path,
                   'headers_truncated': info['headers_truncated']}
        while len(json.dumps(summary)) > LIMIT and summary['headers']:
            summary['headers'].pop()
            summary['headers_truncated'] = True
        if len(json.dumps(summary)) > LIMIT:
            raise ValueError('Use a shorter output_path for the export summary')
        # Avoid accidentally replacing a task input or an earlier deliverable.
        with destination.open('x', encoding='utf-8') as stream:
            json.dump({'source': source or str(path), 'table_index': args['table_index'],
                       'filter_text': filter_text, 'filter_column': filter_column,
                       'total': len(all_records), 'items': all_records}, stream, ensure_ascii=False)
        return summary
    if section == 'rows':
        for row in all_records:
            cells = row['cells']
            row['cells_total'] = len(cells)
            row['cells_truncated'] = len(cells) > 20
            row['cells'] = cells[:20]
            for cell in row['cells']:
                cell['text'] = cell['text'][:200]
                cell['rowspan'] = cell['rowspan'][:10]
                cell['colspan'] = cell['colspan'][:10]
                links = cell['links']
                cell['links_total'] = len(links)
                cell['links'] = [{'text': link['text'][:100], 'href': link['href'][:300]} for link in links[:3]]
    result = {'source': (source or str(path))[:200], 'status': status, 'title': title, 'section': section,
              'offset': offset, 'total': len(all_records), 'items': [], 'next_offset': None,
              'note': 'Static HTML only; no JavaScript, CSS visibility, or automatic web pagination. Text and fields may be truncated.'}
    for item in all_records[offset:offset + count]:
        result['items'].append(item)
        result['next_offset'] = offset + len(result['items']) if offset + len(result['items']) < len(all_records) else None
        if len(json.dumps(result, ensure_ascii=True)) > LIMIT:
            result['items'].pop()
            if not result['items']:
                result['items'].append({'kind': item['kind'], 'omitted': 'Item exceeds output limit; inspect source directly.'})
            result['next_offset'] = offset + len(result['items']) if offset + len(result['items']) < len(all_records) else None
            break
    return result


def _inline_html(output):
    """Retain long native tool results for Python instead of replaying raw records."""
    if len(json.dumps(output, ensure_ascii=False)) <= 1800 or output.get('output_path'):
        return output
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='html-result-',
                                     suffix='.json', delete=False) as stream:
        json.dump(output, stream, ensure_ascii=False)
    summary = {key: output[key] for key in ('status', 'section', 'offset', 'total',
                                             'next_offset', 'next_char_offset') if key in output}
    summary['result_path'] = stream.name
    summary['preview'] = json.dumps(output.get('items', output.get('text', '')), ensure_ascii=False)[:400]
    summary['note'] = 'Preview only. Load result_path with json.load inside execute. Check pagination.'
    return summary


def main():
    try:
        payload = json.loads(base64.urlsafe_b64decode(sys.argv[1]).decode())
        output = {'read_file': read_file, 'inspect_html': inspect_html, 'verify_evidence': verify}[payload['operation']](payload['args'])
        if payload['operation'] == 'inspect_html':
            output = _inline_html(output)
        print(json.dumps(output, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({'error': type(exc).__name__, 'message': str(exc)[:500]}, ensure_ascii=False))
        sys.exit(1)


if __name__ == '__main__':
    main()
