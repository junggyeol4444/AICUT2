import tempfile
import threading
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from types import SimpleNamespace
from backend.learning_media import learning_input, prepare_youtube, fetch_learning_media, cleanup_downloads
from backend.edit_learning import EditLearningManager
from backend.database import Database
from backend.environment import SettingsStore


class LearningMediaTest(unittest.TestCase):
    def test_youtube_urls_normalize_and_reject_other_targets(self):
        expected = 'https://www.youtube.com/watch?v=BaW_jenozKc'
        for url in ['https://youtu.be/BaW_jenozKc?t=1', 'https://www.youtube.com/watch?v=BaW_jenozKc&list=x',
                    'https://youtube.com/shorts/BaW_jenozKc', 'https://youtube.com/live/BaW_jenozKc']:
            self.assertEqual(learning_input(url), expected)
        for url in ['', 'https://youtube.com/playlist?list=x', 'https://youtube.com.evil.test/watch?v=BaW_jenozKc',
                    'http://127.0.0.1/video', 'https://user@youtube.com/watch?v=BaW_jenozKc']:
            with self.assertRaises(ValueError):
                learning_input(url)

    def test_download_output_is_confined_and_local_files_remain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = root / 'original.mkv'
            local.write_bytes(b'original')
            self.assertEqual(learning_input(str(local)), str(local.resolve()))
            folder = root / 'downloads' / 'source'
            def runner(command, **kwargs):
                self.assertIn('--no-playlist', command)
                self.assertIn('--ignore-config', command)
                media = folder / 'media.mkv'
                media.write_bytes(b'test')
                return CompletedProcess(command, 0, str(media.resolve()), '')
            fetch_learning_media('https://www.youtube.com/watch?v=BaW_jenozKc',folder,{'python_executable':'python'},runner)
            cleanup_downloads(root)
            self.assertTrue(local.is_file())
            self.assertFalse((root/'downloads').exists())
            with self.assertRaises(ValueError):
                fetch_learning_media('https://www.youtube.com/watch?v=BaW_jenozKc',folder,{'python_executable':'python'},
                                     lambda *a,**k: CompletedProcess([],0,str(local),' '))

    def test_prepared_downloader_does_not_require_python_on_path_again(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / 'downloads'
            def runner(command, **kwargs):
                self.assertEqual(command[:2], ['resolved-python', 'downloader'])
                media = folder / 'media.mkv'
                media.write_bytes(b'test')
                return CompletedProcess(command, 0, str(media.resolve()), '')
            with patch('backend.learning_media.shutil.which', return_value=None):
                result = fetch_learning_media('https://www.youtube.com/watch?v=BaW_jenozKc',
                    folder, {}, runner, ['resolved-python', 'downloader'])
            self.assertEqual(result, str((folder / 'media.mkv').resolve()))

    def test_youtube_tool_accepts_discovered_python3(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / 'youtube'
            def runner(command, **kwargs):
                self.assertEqual(command[0], 'python3-path')
                destination.mkdir()
                return CompletedProcess(command, 0, '', '')
            with patch('backend.learning_media.shutil.which', side_effect=lambda name: 'python3-path' if name == 'python3' else None):
                downloader = prepare_youtube({}, destination, runner)
            self.assertEqual(downloader[0], 'python3-path')
            self.assertTrue((destination / '.aicut-ready').is_file())

    def test_mixed_input_success_and_failure_cleanup(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                db = Database(root/'db.sqlite3')
                manager = EditLearningManager(db, SettingsStore(root/'settings.json'))
                local = root/'source.mkv'
                local.write_bytes(b'keep')
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',('job',str(local),'https://youtu.be/BaW_jenozKc','QUEUED','{}',''))
                def download(value, folder, *args):
                    folder.mkdir(parents=True)
                    path = folder/'media.mkv'
                    path.write_bytes(b'download')
                    if fail:
                        raise ValueError('download failed')
                    return str(path)
                try:
                    with patch('backend.edit_learning.prepare_youtube', return_value=['resolved-python']) as prepare, patch('backend.edit_learning.fetch_learning_media',side_effect=download) as fetch, patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=5,audio_tracks=1)), patch('backend.edit_learning.transcribe_learning_track',return_value=[{'text':'hello','start_sec':0,'end_sec':5}]):
                        manager._run('job',str(local),'https://youtu.be/BaW_jenozKc',{'stt_executable':['resolved-python']},threading.Event())
                    self.assertEqual(prepare.call_args.args[0]['python_executable'], 'resolved-python')
                    self.assertEqual(fetch.call_args.args[2]['python_executable'], 'resolved-python')
                    self.assertEqual(manager.list()[0]['status'], 'FAILED' if fail else 'REVIEW_PENDING')
                    self.assertFalse((root/'learning/job/downloads').exists())
                    self.assertTrue(local.is_file())
                    self.assertEqual(manager.list()[0]['output_path'],'https://youtu.be/BaW_jenozKc')
                finally:
                    manager.shutdown()
