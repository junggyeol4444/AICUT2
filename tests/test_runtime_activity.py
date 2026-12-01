"""What the desktop app reads to keep the PC awake during long work."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from backend.server import create_runtime, create_server


class RuntimeActivityTest(unittest.TestCase):
    def test_reports_each_kind_of_long_work_and_idle(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = create_runtime({'AICUT_DB': str(Path(directory) / 'test.db'), 'AICUT_API_KEY': 'k'})
            server = create_server('127.0.0.1', 0, runtime)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def activity():
                request = Request(f'http://127.0.0.1:{server.server_port}/api/runtime/activity',
                                  headers={'Authorization': 'Bearer k'})
                with urlopen(request) as response:
                    return json.load(response)
            try:
                self.assertEqual(activity(), {'busy': False, 'kinds': []})
                runtime.reference_queue.working = True
                runtime.uploads._active.add('u1')
                with runtime.requests_in_flight:
                    self.assertEqual(activity(), {'busy': True, 'kinds': ['reference', 'upload', 'request']})
                runtime.reference_queue.working = False
                runtime.uploads._active.clear()
                self.assertEqual(activity(), {'busy': False, 'kinds': []})
                runtime.edit_learning.cancelled['job'] = threading.Event()
                with runtime.database.connect() as db:
                    db.execute("INSERT INTO edit_learning_jobs VALUES('job','s','o','RUNNING','{}','')")
                self.assertEqual(activity()['kinds'], ['learning'])
                with runtime.database.connect() as db:
                    db.execute("UPDATE edit_learning_jobs SET status='READY'")
                self.assertFalse(activity()['busy'])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
