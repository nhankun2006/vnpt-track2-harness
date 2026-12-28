#!/usr/bin/env python3
"""Archive observed Track 2 trajectory versions and serve a local read-only viewer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PAGE = '''<!doctype html><html lang="vi"><meta charset="utf-8"><title>Track 2 trajectory archive</title>
<style>body{font:15px system-ui;margin:0;background:#111827;color:#e5e7eb}header{padding:18px 24px;background:#1f2937}main{display:flex;gap:20px;padding:20px}aside{width:38%;max-height:85vh;overflow:auto}button{display:block;width:100%;text-align:left;padding:9px;margin:4px 0;background:#253247;color:#fff;border:0;cursor:pointer}article{flex:1;min-width:0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#1f2937;padding:16px;border-radius:6px}small{color:#aab8cc}</style>
<header><strong>Track 2 trajectory archive</strong> <small> · bản sao cục bộ · tự cập nhật mỗi 2 giây</small></header><main><aside><div id="status"></div><div id="list"></div></aside><article><h3 id="title">Chọn một snapshot</h3><pre id="content"></pre></article></main>
<script>
let selected=''; async function refresh(){try{let r=await fetch('/api/list',{cache:'no-store'});let data=await r.json();document.querySelector('#status').textContent=data.length+' snapshot';let list=document.querySelector('#list');list.replaceChildren();for(let item of data){let b=document.createElement('button');b.textContent=item.id;b.onclick=()=>show(item.id);list.appendChild(b)}}catch(e){document.querySelector('#status').textContent='Không kết nối được viewer: '+e}}
async function show(id){selected=id;document.querySelector('#title').textContent=id;let r=await fetch('/api/file?id='+encodeURIComponent(id),{cache:'no-store'});document.querySelector('#content').textContent=await r.text()}refresh();setInterval(refresh,2000);
</script></html>'''


def archive_scan(jobs, archive):
    """Copy each distinct complete JSON observed; never change the source job."""
    for source in jobs.glob('*/**/agent/trajectory.json'):
        capture(source, jobs, archive)
    for source in jobs.glob('*/**/agent/attempts/*.json'):
        capture(source, jobs, archive)


def capture(source, jobs, archive):
    try:
        # Do not follow links out of the job tree.
        resolved = source.resolve(strict=True)
        relative = resolved.relative_to(jobs)
        raw = resolved.read_bytes()
        json.loads(raw)
        digest = hashlib.sha256(raw).hexdigest()
        destination = archive / relative.parent / relative.stem
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        if any(destination.glob(f'*-{digest}.json')):
            return
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        target = destination / f'{stamp}-{digest}.json'
        with tempfile.NamedTemporaryFile(dir=destination, prefix='.snapshot-', delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(raw)
                out.flush()
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError, UnicodeError):
        # A retry can remove the file between discovery and reading; try next scan.
        return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jobs', type=Path, default=Path('vnptai-track2-kit-public-100/kit/jobs'))
    parser.add_argument('--archive', type=Path, default=Path('.trajectory-archive'))
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--interval', type=float, default=0.1, help='Polling interval in seconds')
    parser.add_argument('command', nargs=argparse.REMAINDER, help='Optional command after --; viewer remains open after it exits')
    args = parser.parse_args()
    jobs, archive = args.jobs.resolve(), args.archive.resolve()
    if args.interval <= 0 or args.port < 1 or args.port > 65535:
        parser.error('interval must be positive and port must be 1..65535')
    if archive == jobs or archive in jobs.parents or jobs in archive.parents:
        parser.error('archive must be separate from the jobs directory')
    if not jobs.is_dir():
        parser.error(f'jobs directory does not exist: {jobs}')
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            if url.path == '/':
                content, mime = PAGE.encode(), 'text/html; charset=utf-8'
            elif url.path == '/api/list':
                paths = sorted(archive.rglob('*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)
                content = json.dumps([{'id': str(p.relative_to(archive))} for p in paths], ensure_ascii=False).encode()
                mime = 'application/json; charset=utf-8'
            elif url.path == '/api/file':
                try:
                    path = (archive / parse_qs(url.query)['id'][0]).resolve(strict=True)
                    if archive not in path.parents or path.suffix != '.json':
                        raise ValueError('invalid path')
                    content = path.read_bytes()
                    mime = 'application/json; charset=utf-8'
                except (OSError, ValueError, KeyError, IndexError):
                    self.send_error(404)
                    return
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    def watch():
        while not stop.is_set():
            archive_scan(jobs, archive)
            stop.wait(args.interval)
    archive_scan(jobs, archive)
    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    child = None
    print(f'Viewer: http://127.0.0.1:{args.port}/ | archive: {archive}', flush=True)
    if command:
        try:
            child = subprocess.Popen(command)
        except OSError as exc:
            stop.set()
            server.server_close()
            parser.exit(1, f'Cannot start command: {exc}\n')
        def report():
            code = child.wait()
            archive_scan(jobs, archive)
            print(f'Command exited with status {code}; viewer remains open (Ctrl-C to stop).', flush=True)
        threading.Thread(target=report, daemon=True).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        thread.join()
        server.server_close()
        if child and child.poll() is None:
            child.terminate()
            child.wait()
    return child.returncode if child and child.returncode is not None else 0


if __name__ == '__main__':
    sys.exit(main())
