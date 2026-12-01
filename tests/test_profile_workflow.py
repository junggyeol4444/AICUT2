import json
import tempfile
import unittest
from pathlib import Path

from backend.database import Database
from backend.server import create_runtime


class ProfileWorkflowTest(unittest.TestCase):
    def test_delete_cascades_analysis_but_preserves_media_and_other_projects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / 'source.mkv'
            video.write_bytes(b'original')
            db = Database(root / 'test.db')
            project = db.create_project({'file_path': str(video)})
            other = db.create_project({'file_path': str(video)})
            pid = project['project_id']
            db.run_options(pid, {'render_output_directory': directory})
            db.save_pipeline_step(pid, 'PROBE', 'COMPLETE', 10, output={})
            self.assertEqual(db.get_project(pid)['render_output_directory'], directory)
            self.assertTrue(db.delete_project(pid)['deleted'])
            with self.assertRaises(KeyError):
                db.get_project(pid)
            self.assertEqual(db.pipeline_steps(pid), [])
            self.assertEqual(db.get_project(other['project_id'])['project_id'], other['project_id'])
            self.assertEqual(video.read_bytes(), b'original')

    def test_running_project_cannot_be_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory) / 'test.db')
            pid = db.create_project({'file_path': '/original.mkv'})['project_id']
            db.save_pipeline_step(pid, 'PROBE', 'RUNNING', 0)
            with self.assertRaises(ValueError):
                db.delete_project(pid)
            self.assertEqual(db.get_project(pid)['project_id'], pid)

    def test_pending_upload_including_retry_blocks_project_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory) / 'test.db')
            pid = db.create_project({'file_path': '/original.mkv'})['project_id']
            with db.connect() as connection:
                connection.execute("INSERT INTO episodes (episode_id,project_id,render_status,review_status,output_mp4_path) VALUES (?,?,'COMPLETE','APPROVED',?)", ('episode', pid, '/output.mp4'))
            job = db.queue_upload('episode')
            for status in ('QUEUED', 'UPLOADING', 'RETRY_QUEUED'):
                db.set_upload_status(job['upload_id'], status)
                with self.subTest(status=status), self.assertRaises(ValueError):
                    db.delete_project(pid)
                self.assertEqual(db.get_project(pid)['project_id'], pid)
                self.assertEqual(db.list_uploads()[0]['status'], status)
            db.set_upload_status(job['upload_id'], 'FAILED')
            self.assertTrue(db.delete_project(pid)['deleted'])

    def test_account_configuration_encrypted_and_restored_with_fresh_callback_port(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {'AICUT_DB': str(Path(directory) / 'test.db'), 'AICUT_ACCOUNT_KEY': 'test-encryption-key'}
            runtime = create_runtime(env)
            try:
                status = runtime.accounts.configure_youtube(runtime, {'client_id': 'client-id', 'client_secret': 'private-client-secret'}, 10001)
                self.assertTrue(status['youtube']['configured'])
                self.assertFalse(status['youtube']['connected'])
                self.assertNotIn('private-client-secret', json.dumps(status))
                self.assertNotIn('private-client-secret', (Path(directory) / 'account-settings.enc').read_text())
                with self.assertRaises(Exception):
                    runtime.youtube_oauth.exchange_callback('code', 'forged-state')
            finally:
                runtime.shutdown()
            restored = create_runtime(env)
            try:
                url = restored.accounts.start_youtube(restored, 10002)['authorization_url']
                self.assertIn('10002', url)
                self.assertNotIn('10001', url)
                self.assertNotIn('private-client-secret', url)
                restored.accounts.disconnect_youtube(restored)
                self.assertFalse(restored.accounts.status(restored)['youtube']['connected'])
            finally:
                restored.shutdown()

    def test_missing_encryption_key_blocks_credential_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = create_runtime({'AICUT_DB': str(Path(directory) / 'test.db')})
            try:
                with self.assertRaises(ValueError):
                    runtime.accounts.configure_youtube(runtime, {'client_id': 'x', 'client_secret': 'y'}, 10001)
            finally:
                runtime.shutdown()
