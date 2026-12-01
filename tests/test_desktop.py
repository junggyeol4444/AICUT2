import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError


class DesktopSidecarTest(unittest.TestCase):
    def test_dynamic_port_authentication_and_parent_shutdown(self):
        with tempfile.TemporaryDirectory(prefix='aicut-한글-') as directory:
            root = Path(directory)
            process = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', '-m', 'backend.desktop'],
                cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                env={**os.environ, 'AICUT_DB': str(root / 'app.db'), 'AICUT_API_KEY': 'test-secret',
                     'AICUT_BACKUP_DIR': str(root / 'backups'), 'AICUT_OUTPUT_DIR': str(root / 'outputs')})
            try:
                # communicate supplies shutdown while preserving the startup handshake.
                # Readline is bounded by a watchdog so a startup regression cannot hang tests.
                import threading
                timer = threading.Timer(15, process.kill)
                timer.start()
                try:
                    line = process.stdout.readline()
                    port = json.loads(line)['port']
                    self.assertGreater(port, 0)
                    endpoint = f'http://127.0.0.1:{port}/api/projects'
                    with self.assertRaises(HTTPError) as error:
                        urlopen(endpoint, timeout=5)
                    self.assertEqual(error.exception.code, 401)
                    with urlopen(Request(endpoint, headers={'Authorization': 'Bearer test-secret'}), timeout=5) as response:
                        self.assertEqual(json.load(response), [])
                    _, stderr = process.communicate('shutdown\n', timeout=10)
                    self.assertEqual(process.returncode, 0, stderr)
                    self.assertTrue((root / 'app.db').is_file())
                finally:
                    timer.cancel()
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()
