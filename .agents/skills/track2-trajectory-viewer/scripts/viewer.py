#!/usr/bin/env python3
"""Watch Track 2 trajectories and retain the latest observed file per attempt."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid


def atomic_write(target, raw):
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.trajectory-', delete=False) as out:
        temporary = Path(out.name)
        try:
            out.write(raw)
            out.flush()
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


class AttemptArchive:
    def __init__(self, jobs, archive):
        self.jobs, self.archive = jobs, archive
        self.fallback_ids = {}
        self.last_contents = {}

    def forget_trial(self, trial):
        self.fallback_ids.pop(str(trial), None)
        for key in list(self.last_contents):
            if key == trial or trial in key.parents:
                del self.last_contents[key]

    def capture(self, source):
        try:
            resolved = source.resolve(strict=True)
            relative = resolved.relative_to(self.jobs)
            parts = relative.parts
            if len(parts) == 5 and parts[2:4] == ('agent', 'attempts') and source.suffix == '.json':
                job, trial, attempt = parts[0], parts[1], source.stem
            elif len(parts) == 4 and parts[2:] == ('agent', 'trajectory.json'):
                job, trial = parts[:2]
                if any((source.parent / 'attempts').glob('*.json')):
                    return
                attempt = self.fallback_ids.setdefault(str(self.jobs / job / trial), 'fallback-' + uuid.uuid4().hex)
            else:
                return
            raw = resolved.read_bytes()
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            digest = hashlib.sha256(raw).digest()
            if self.last_contents.get(resolved) == digest:
                return
            # The source's UUID identifies one attempt and survives Harbor retry restoration.
            archived = self.archive / 'attempts' / job / trial / f'{attempt}.json'
            atomic_write(archived, raw)
            self.materialize(job, trial, attempt, raw, data)
            self.last_contents[resolved] = digest
        except (OSError, ValueError, UnicodeError):
            return  # Harbor may delete a file before an event can be read.

    def materialize(self, job, trial, attempt, raw, data):
        if not isinstance(data.get('agent'), dict) or not isinstance(data.get('steps'), list):
            return
        view_job = self.archive / 'harbor-attempts' / job
        key = hashlib.sha256(attempt.encode()).hexdigest()[:16]
        view_trial = view_job / f'{trial}--attempt-{key}'
        try:
            config = json.loads((self.jobs / job / trial / 'config.json').read_text())
        except (OSError, ValueError):
            config = {'task': {'path': f'/snapshot/{trial}'}, 'agent': {'name': 'team-baseline'}}
        config['trial_name'] = view_trial.name
        config['trials_dir'] = str(view_job)
        atomic_write(view_trial / 'config.json', json.dumps(config, ensure_ascii=False).encode())
        atomic_write(view_trial / 'agent' / 'trajectory.json', raw)

    def scan(self):
        for pattern in ('*/**/agent/attempts/*.json', '*/**/agent/trajectory.json'):
            for source in self.jobs.glob(pattern):
                self.capture(source)

    def import_previous_attempts(self):
        # Keep old versioned snapshots untouched, while exposing the newest
        # available version of each UUID-named attempt in the new viewer.
        for directory in self.archive.glob('*/*/agent/attempts/*'):
            if not directory.is_dir():
                continue
            versions = sorted(directory.glob('*.json'))
            if not versions:
                continue
            job, trial = directory.relative_to(self.archive).parts[:2]
            attempt = directory.name
            target = self.archive / 'attempts' / job / trial / f'{attempt}.json'
            if target.exists():
                continue
            try:
                raw = versions[-1].read_bytes()
                data = json.loads(raw)
                atomic_write(target, raw)
                self.materialize(job, trial, attempt, raw, data)
            except (OSError, ValueError, UnicodeError, AttributeError):
                continue


class InotifyWatcher:
    """React to Linux directory events; never rely on periodic file polling."""
    CREATE = 0x100
    DELETE = 0x200
    MOVED_FROM = 0x40
    MOVED_TO = 0x80
    CLOSE_WRITE = 0x8
    ISDIR = 0x40000000
    IGNORED = 0x8000
    Q_OVERFLOW = 0x4000
    MASK = CREATE | DELETE | MOVED_FROM | MOVED_TO | CLOSE_WRITE

    def __init__(self, collector):
        self.collector = collector
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.inotify_init1.argtypes = [ctypes.c_int]
        self.libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        self.fd = self.libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        self.watches = {}
        self.paths = set()
        self.add_tree(collector.jobs)

    def add_tree(self, root):
        for parent, dirs, _ in os.walk(root, followlinks=False):
            dirs[:] = [name for name in dirs if not (Path(parent) / name).is_symlink()]
            path = Path(parent)
            if path in self.paths:
                continue
            wd = self.libc.inotify_add_watch(self.fd, os.fsencode(path), self.MASK)
            if wd < 0:
                error = ctypes.get_errno()
                if error in (2, 20):
                    continue
                raise OSError(error, f'inotify cannot watch {path}: {os.strerror(error)}')
            self.watches[wd] = path
            self.paths.add(path)

    def run(self, stop):
        self.collector.scan()
        while not stop.is_set():
            if not select.select([self.fd], [], [], 0.5)[0]:
                continue
            try:
                events = os.read(self.fd, 262144)
            except BlockingIOError:
                continue
            offset = 0
            needs_scan = False
            while offset < len(events):
                wd, mask, _, size = struct.unpack_from('iIII', events, offset)
                name = os.fsdecode(events[offset + 16:offset + 16 + size].split(b'\0', 1)[0])
                offset += 16 + size
                parent = self.watches.get(wd)
                if mask & self.Q_OVERFLOW:
                    print('Warning: inotify event queue overflow; some updates may have been missed.', file=sys.stderr, flush=True)
                    needs_scan = True
                    continue
                if parent is None:
                    continue
                if mask & self.IGNORED:
                    self.watches.pop(wd, None)
                    self.paths.discard(parent)
                    continue
                path = parent / name
                if mask & self.ISDIR:
                    if mask & (self.DELETE | self.MOVED_FROM):
                        self.collector.forget_trial(path)
                    if mask & (self.CREATE | self.MOVED_TO) and path.is_dir():
                        self.add_tree(path)
                        needs_scan = True
                elif mask & (self.CLOSE_WRITE | self.MOVED_TO):
                    if path.name == 'trajectory.json' or (path.parent.name == 'attempts' and path.suffix == '.json'):
                        self.collector.capture(path)
            if needs_scan:
                self.collector.scan()

    def close(self):
        os.close(self.fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jobs', type=Path, default=Path('vnptai-track2-kit-public-100/kit/jobs'))
    parser.add_argument('--archive', type=Path, default=Path('.trajectory-archive'))
    parser.add_argument('--harbor', type=Path, default=Path('vnptai-track2-kit-public-100/kit/.venv/bin/harbor'))
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('command', nargs=argparse.REMAINDER, help='Optional command after --')
    args = parser.parse_args()
    jobs, archive, harbor = args.jobs.resolve(), args.archive.resolve(), args.harbor.resolve()
    if not 1 <= args.port <= 65535:
        parser.error('port must be 1..65535')
    if archive == jobs or archive in jobs.parents or jobs in archive.parents:
        parser.error('archive must be separate from the jobs directory')
    if not jobs.is_dir() or not harbor.is_file():
        parser.error('jobs directory and Harbor executable must exist; use --jobs and --harbor to override')
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', args.port)) == 0:
            parser.error(f'port {args.port} is already in use')
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    (archive / 'harbor-attempts').mkdir(exist_ok=True, mode=0o700)
    collector = AttemptArchive(jobs, archive)
    collector.import_previous_attempts()
    try:
        watcher = InotifyWatcher(collector)
    except (AttributeError, OSError) as exc:
        parser.exit(1, f'Linux inotify is required: {exc}\n')
    stop = threading.Event()
    thread = threading.Thread(target=watcher.run, args=(stop,), daemon=True)
    thread.start()
    server = subprocess.Popen([str(harbor), 'view', str(archive / 'harbor-attempts'), '--host', '127.0.0.1', '--port', str(args.port), '--jobs'])
    child = None
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    try:
        for _ in range(200):
            if server.poll() is not None:
                return server.returncode or 1
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{args.port}/api/jobs', timeout=0.2):
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        else:
            print('Harbor View did not become ready.', file=sys.stderr, flush=True)
            return 1
        print(f'Harbor View: http://127.0.0.1:{args.port}/ | archive: {archive}', flush=True)
        if command:
            child = subprocess.Popen(command)
            def report():
                code = child.wait()
                print(f'Command exited with status {code}; Harbor View remains open (Ctrl-C to stop).', flush=True)
            threading.Thread(target=report, daemon=True).start()
        return server.wait()
    except KeyboardInterrupt:
        return 130
    finally:
        stop.set()
        thread.join()
        watcher.close()
        for process in (child, server):
            if process and process.poll() is None:
                process.terminate()
                process.wait()


if __name__ == '__main__':
    sys.exit(main())
