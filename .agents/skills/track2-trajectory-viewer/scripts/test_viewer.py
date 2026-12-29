import json
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

import viewer

HARBOR = Path(__file__).resolve().parents[4] / 'vnptai-track2-kit-public-100/kit/.venv/bin/harbor'


def trajectory(message):
    return {'schema_version': 'ATIF-v1.8', 'agent': {'name': 'test', 'version': '1'}, 'steps': [{'step_id': 1, 'source': 'agent', 'message': message}]}


def wait_for(check):
    for _ in range(100):
        if check():
            return
        time.sleep(.05)
    raise AssertionError('Expected event was not observed')


class ViewerTests(unittest.TestCase):
    def test_event_watch_keeps_last_state_of_each_attempt(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            jobs, archive = root / 'jobs', root / 'archive'
            jobs.mkdir()
            collector = viewer.AttemptArchive(jobs, archive)
            watcher = viewer.InotifyWatcher(collector)
            stop = threading.Event()
            thread = threading.Thread(target=watcher.run, args=(stop,))
            thread.start()
            try:
                source = jobs / 'job' / 'trial' / 'agent' / 'attempts' / 'first.json'
                source.parent.mkdir(parents=True)
                viewer.atomic_write(source, json.dumps(trajectory('working')).encode())
                saved = archive / 'attempts/job/trial/first.json'
                wait_for(saved.exists)
                viewer.atomic_write(source, json.dumps(trajectory('429')).encode())
                wait_for(lambda: json.loads(saved.read_text())['steps'][0]['message'] == '429')
                import shutil
                shutil.rmtree(jobs / 'job/trial')
                source = jobs / 'job' / 'trial' / 'agent' / 'attempts' / 'second.json'
                source.parent.mkdir(parents=True)
                viewer.atomic_write(source, json.dumps(trajectory('done')).encode())
                second = archive / 'attempts/job/trial/second.json'
                wait_for(second.exists)
                self.assertEqual(len(list(saved.parent.glob('*.json'))), 2)
                self.assertEqual(json.loads(saved.read_text())['steps'][0]['message'], '429')
                self.assertEqual(json.loads(second.read_text())['steps'][0]['message'], 'done')
                trials = list((archive / 'harbor-attempts/job').iterdir())
                self.assertEqual(len(trials), 2)
            finally:
                stop.set()
                thread.join(3)
                watcher.close()

    def test_actual_harbor_lists_and_serves_attempt(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            jobs, archive = root / 'jobs', root / 'archive'
            source = jobs / 'job' / 'trial' / 'agent' / 'attempts' / 'first.json'
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps(trajectory('hello')))
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            process = subprocess.Popen([sys.executable, viewer.__file__, '--jobs', str(jobs), '--archive', str(archive), '--harbor', str(HARBOR), '--port', str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                base = f'http://127.0.0.1:{port}'
                def ready():
                    try:
                        with urllib.request.urlopen(base + '/api/jobs', timeout=1) as response:
                            return any(item['name'] == 'job' for item in json.load(response)['items'])
                    except OSError:
                        return False
                wait_for(ready)
                with urllib.request.urlopen(base + '/api/jobs/job/trials', timeout=3) as response:
                    trials = json.load(response)['items']
                self.assertEqual(len(trials), 1)
                with urllib.request.urlopen(base + '/api/jobs/job/trials/' + trials[0]['name'] + '/trajectory', timeout=3) as response:
                    data = json.load(response)
                self.assertEqual(data['steps'][0]['message'], 'hello')
            finally:
                process.send_signal(signal.SIGINT)
                process.wait(timeout=10)


if __name__ == '__main__':
    unittest.main()
