import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.database import Database
from backend.pipeline import PipelineManager
from backend.server import ApiHandler


class ProjectRunOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'project database.db'
        self.db = Database(self.path)
        self.first = self.db.create_project({'file_path': 'first.mkv'})['project_id']
        self.second = self.db.create_project({'file_path': 'second.mkv'})['project_id']

    def manager(self):
        manager = PipelineManager(Database(self.path))
        self.addCleanup(manager.shutdown)
        return manager

    def test_queued_job_has_exclusive_admission_and_cancel_releases_ownership(self):
        owner = self.manager()
        other = self.manager()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def blocked(project_id, *args):
            self.assertEqual(project_id, self.first)
            entered.set()
            release.wait(10)
        with patch.object(owner, '_run', side_effect=blocked):
            try:
                self.assertTrue(owner.submit(self.first))
                self.assertTrue(entered.wait(5))
                self.assertTrue(owner.submit(self.second, options={'editing_style_id': 'owner'}))
                self.assertTrue(other.state(self.second)['running'])
                self.assertTrue(other.state(self.second)['external_owner'])
                self.assertFalse(other.state(self.second)['can_cancel'])
                self.assertTrue(other.has_running_jobs())
                self.assertFalse(other.cancel(self.second))
                self.assertFalse(other.submit(self.second, options={'editing_style_id': 'intruder'}))
                with self.assertRaisesRegex(RuntimeError, '이미 실행 중'):
                    other.run_sync(self.second, options={'editing_style_id': 'intruder'})
                self.assertEqual(self.db.run_options(self.second)['editing_style_id'], 'owner')
                with self.assertRaisesRegex(ValueError, '작업을 중단'):
                    self.db.delete_project(self.second)
                self.assertTrue(owner.cancel(self.second))
                self.assertFalse(other.state(self.second)['running'])
                with patch.object(other, '_run'):
                    self.assertTrue(other.run_sync(self.second)['done'])
            finally:
                release.set()
                owner.shutdown()

    def test_failed_option_write_and_worker_exception_release_the_claim(self):
        owner = self.manager()
        other = self.manager()
        with patch.object(owner.database, 'run_options', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                owner.submit(self.first)
        self.assertFalse(other.has_running_jobs())
        with patch.object(owner, '_run', side_effect=RuntimeError('worker failed')):
            with self.assertRaisesRegex(RuntimeError, 'worker failed'):
                owner.run_sync(self.first)
        self.assertFalse(other.has_running_jobs())

    def test_direct_requests_respect_an_active_run_and_release_the_slot_on_error(self):
        runtime = Mock()
        runtime.database = self.db
        runtime.model_selection.busy.return_value = False
        runtime.edit_learning.list.return_value = []
        runtime.tool_installer.status.return_value = {'status':'IDLE'}
        handler = object.__new__(ApiHandler)
        handler.server = SimpleNamespace(runtime=runtime)
        handler.headers = {}
        handler.json = Mock()
        handler.body = Mock(return_value={})
        handler.path = f'/api/projects/{self.first}/analysis'
        lease = self.db.project_locks.try_acquire(self.first)
        try:
            handler.do_POST()
            self.assertEqual(handler.json.call_args.args[1], 409)
            self.assertEqual(handler.json.call_args.args[0]['error'], 'project_busy')
        finally:
            lease.close()
        # The handler acquires the slot and discovers a bad manifest. A new
        # request can still start after this validation failure.
        handler.body.return_value = {'events':'invalid'}
        handler.do_POST()
        self.assertEqual(handler.json.call_args.args[1], 400)
        self.assertFalse(self.db.project_locks.active(self.first))

    def test_new_manager_leaves_live_process_steps_and_recovers_after_crash(self):
        source = '''
import os, sys
from backend.database import Database
from backend.pipeline import PipelineManager
db = Database(sys.argv[1])
manager = PipelineManager(db)
def run(project_id, *args):
    db.save_pipeline_step(project_id, 'TEST_STEP', 'RUNNING', 20)
    print('ready', flush=True)
    sys.stdin.readline()
    os._exit(23)
manager._run = run
manager.run_sync(sys.argv[2])
'''
        with subprocess.Popen([sys.executable, '-c', source, str(self.path), self.first],
                              cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
            try:
                marker = child.stdout.readline().strip()
                self.assertEqual(marker, 'ready', child.stderr.read() if not marker else marker)
                # An unrelated orphan may be recovered independently.
                self.db.save_pipeline_step(self.second, 'OTHER_STEP', 'RUNNING', 5)
                watcher = self.manager()
                self.assertEqual(watcher.recovered_steps, [{'project_id': self.second, 'step': 'OTHER_STEP'}])
                self.assertEqual(self.db.pipeline_steps(self.first)[0]['status'], 'RUNNING')
                self.assertTrue(watcher.state(self.first)['external_owner'])
                self.assertFalse(watcher.submit(self.first))
                child.communicate('\n', timeout=5)
                self.assertEqual(child.returncode, 23)
                self.assertFalse(watcher.has_running_jobs())
                # This process was already open at crash time. A new run still
                # recovers the abandoned step before entering its own worker.
                with patch.object(watcher, '_run'):
                    watcher.run_sync(self.first)
                self.assertEqual(self.db.pipeline_steps(self.first)[0]['status'], 'CANCELLED')
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
