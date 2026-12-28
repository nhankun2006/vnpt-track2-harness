import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

import viewer


class ViewerTests(unittest.TestCase):
    def test_snapshot_survives_trial_deletion_and_new_attempt(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            jobs, archive = root / 'jobs', root / 'archive'
            source = jobs / 'job' / 'trial' / 'agent' / 'trajectory.json'
            source.parent.mkdir(parents=True)
            source.write_text('{"attempt": 1, "error": 429}')
            viewer.archive_scan(jobs, archive)
            viewer.archive_scan(jobs, archive)
            shutil.rmtree(jobs / 'job' / 'trial')
            source.parent.mkdir(parents=True)
            source.write_text('{"attempt": 2}')
            viewer.archive_scan(jobs, archive)
            snapshots = [json.loads(p.read_text()) for p in archive.rglob('*.json')]
            self.assertEqual(sorted(x['attempt'] for x in snapshots), [1, 2])
            self.assertEqual(json.loads(source.read_text()), {'attempt': 2})

    def test_server_serves_archive_and_blocks_path_traversal(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            jobs, archive = root / 'jobs', root / 'archive'
            source = jobs / 'job' / 'trial' / 'agent' / 'trajectory.json'
            source.parent.mkdir(parents=True)
            source.write_text('{"steps": ["hello"]}')
            # Bind a kernel-selected port, and reuse the same handler via a subprocess
            # with a port held only until the server starts.
            import socket
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            process = subprocess.Popen([sys.executable, viewer.__file__, '--jobs', str(jobs), '--archive', str(archive), '--port', str(port)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                line = process.stdout.readline()
                self.assertIn(f'127.0.0.1:{port}', line)
                base = f'http://127.0.0.1:{port}'
                items = json.load(urllib.request.urlopen(base + '/api/list', timeout=3))
                self.assertEqual(len(items), 1)
                from urllib.parse import quote
                data = json.load(urllib.request.urlopen(base + '/api/file?id=' + quote(items[0]['id']), timeout=3))
                self.assertEqual(data['steps'], ['hello'])
                from urllib.error import HTTPError
                with self.assertRaises(HTTPError) as error:
                    urllib.request.urlopen(base + '/api/file?id=../../outside.json', timeout=3)
                error.exception.close()
            finally:
                process.terminate()
                process.communicate(timeout=5)


if __name__ == '__main__':
    unittest.main()
