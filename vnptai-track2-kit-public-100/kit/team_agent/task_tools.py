"""Bounded document inspection and explicit, read-only checks inside the task container."""
from __future__ import annotations

import base64
import csv
import json
import posixpath
import re
import subprocess
import sys
import urllib.error
import urllib.request
import urllib.parse
from html.parser import HTMLParser
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree

LIMIT = 6000


def bounded(text, args):
    start = int(args.get('char_offset', 0))
    if start < 0:
        raise ValueError('char_offset must be nonnegative')
    end = min(start + LIMIT, len(text))
    return {'text': text[start:end], 'truncated': end < len(text), 'next_char_offset': end if end < len(text) else None}


def inspect_document(args):
    path = Path(args['path'])
    offset = int(args.get('offset', 0))
    count = int(args.get('count', 30))
    if offset < 0 or not 1 <= count <= 100:
        raise ValueError('offset must be nonnegative and count must be 1..100')
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        # PDF offsets refer to zero-based pages, with a maximum of one page per request.
        result = subprocess.run(['pdftotext', '-f', str(offset + 1), '-l', str(offset + 1), '-layout', str(path), '-'], capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise ValueError(result.stderr[:500])
        text = result.stdout
        return {'unit': 'page', 'offset': offset, **bounded(text, args)}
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


def inspect_html(args):
    """Read a bounded static HTML snapshot. Offsets refer to records, not web pages."""
    source = args.get('url')
    path = args.get('path')
    if bool(source) == bool(path):
        raise ValueError('provide exactly one of url or path')
    section = args.get('section', 'overview')
    if section not in ('overview', 'headings', 'links', 'forms', 'tables', 'rows'):
        raise ValueError('invalid section')
    offset, count = int(args.get('offset', 0)), int(args.get('count', 20))
    if offset < 0 or not 1 <= count <= 100:
        raise ValueError('offset must be nonnegative and count must be 1..100')
    if source:
        if not source.startswith(('http://', 'https://')):
            raise ValueError('url must use HTTP(S)')
        headers = {}
        if args.get('cookie_file'):
            headers['Cookie'] = Path(args['cookie_file']).read_text(encoding='utf-8').strip()
        request = urllib.request.Request(source, headers=headers, method='GET')
        with urllib.request.urlopen(request, timeout=20) as response:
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
    title = _html_text(title_node)[:200] if title_node else ''
    tables = list(_nodes(root, {'table'}))

    def table_info(index, table):
        caption = next(_nodes(table, {'caption'}, {'table'}), None)
        rows = list(_nodes(table, {'tr'}, {'table'}))
        return {'index': index, 'id': (table.attrs.get('id') or '')[:160],
                'caption': _html_text(caption)[:200] if caption else '', 'row_count': len(rows)}

    def records():
        if section in ('overview', 'headings'):
            for node in _nodes(root, {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}, {'script', 'style', 'template', 'noscript'}):
                yield {'kind': 'heading', 'level': int(node.tag[1]), 'text': _html_text(node)[:300]}
        if section in ('overview', 'links'):
            for node in _nodes(root, {'a'}, {'script', 'style', 'template', 'noscript'}):
                if 'href' in node.attrs:
                    yield {'kind': 'link', 'text': _html_text(node)[:300], 'href': resolve(node.attrs['href'])[:500]}
        if section in ('overview', 'forms'):
            for index, form in enumerate(_nodes(root, {'form'})):
                controls = []
                for control in _nodes(form, {'input', 'select', 'textarea', 'button'}, {'form'}):
                    attrs = control.attrs
                    controls.append({'tag': control.tag, 'type': (attrs.get('type') or '')[:80],
                                     'name': (attrs.get('name') or '')[:160], 'id': (attrs.get('id') or '')[:160],
                                     'value': ('[redacted]' if (attrs.get('type') or '').lower() == 'password' else (attrs.get('value') or _html_text(control))[:160]),
                                     'checked': 'checked' in attrs, 'disabled': 'disabled' in attrs})
                yield {'kind': 'form', 'index': index, 'method': (form.attrs.get('method') or 'get').upper()[:20],
                       'action': resolve(form.attrs.get('action'))[:500], 'controls': controls[:12],
                       'controls_total': len(controls), 'controls_truncated': len(controls) > 12}
        if section in ('overview', 'tables'):
            for index, table in enumerate(tables):
                yield {'kind': 'table', **table_info(index, table)}
        if section == 'rows':
            index = args.get('table_index')
            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(tables):
                raise ValueError('rows requires a valid zero-based table_index; list tables first')
            for row_index, row in enumerate(_nodes(tables[index], {'tr'}, {'table'})):
                cells = list(_nodes(row, {'td', 'th'}, {'table', 'td', 'th'}))
                yield {'kind': 'row', 'index': row_index,
                       'cells': [{'text': _html_text(cell)[:200], 'header': cell.tag == 'th',
                                  'rowspan': (cell.attrs.get('rowspan') or '1')[:10],
                                  'colspan': (cell.attrs.get('colspan') or '1')[:10]} for cell in cells[:20]],
                       'cells_total': len(cells), 'cells_truncated': len(cells) > 20}
    all_records = list(records())
    result = {'source': (source or str(path))[:500], 'status': status, 'title': title, 'section': section,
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


def main():
    try:
        payload = json.loads(base64.urlsafe_b64decode(sys.argv[1]).decode())
        output = {'inspect_document': inspect_document, 'inspect_html': inspect_html, 'verify_evidence': verify}[payload['operation']](payload['args'])
        print(json.dumps(output, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({'error': type(exc).__name__, 'message': str(exc)[:500]}, ensure_ascii=False))
        sys.exit(1)


if __name__ == '__main__':
    main()
