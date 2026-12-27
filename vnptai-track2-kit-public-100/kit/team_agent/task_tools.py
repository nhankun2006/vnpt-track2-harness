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


def main():
    try:
        payload = json.loads(base64.urlsafe_b64decode(sys.argv[1]).decode())
        output = inspect_document(payload['args']) if payload['operation'] == 'inspect_document' else verify(payload['args'])
        print(json.dumps(output, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({'error': type(exc).__name__, 'message': str(exc)[:500]}, ensure_ascii=False))
        sys.exit(1)


if __name__ == '__main__':
    main()
