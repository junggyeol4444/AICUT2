import json
import base64
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.edit_learning import EditLearningManager
from backend.environment import SettingsStore
from backend.media import source_file_identity


class VisualCandidatePreviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / 'source.mkv'
        self.output = self.root / 'output.mp4'
        self.source.write_bytes(b'source')
        self.output.write_bytes(b'output')
        self.db = Database(self.root / 'db')
        self.manager = EditLearningManager(self.db, SettingsStore(self.root / 'settings.json'))
        self.result = {
            'source_duration_sec': 100, 'output_duration_sec': 20,
            'input_identities': {'source': source_file_identity(self.source), 'output': source_file_identity(self.output)},
            'style_analysis': {'observations': [
                {'kind': 'visual_alignment_candidate', 'parameters': {'source_time_sec': 90.5, 'output_time_sec': 10}},
                {'kind': 'subtitle', 'parameters': {'source_time_sec': 1, 'output_time_sec': 1}},
            ]},
        }
        self.save_job()

    def tearDown(self):
        self.manager.shutdown()
        self.temp.cleanup()

    def save_job(self, status='REVIEW_PENDING', source=None):
        with self.db.connect() as connection:
            connection.execute('DELETE FROM edit_learning_jobs WHERE job_id=?', ('job',))
            connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                               ('job', source or str(self.source), str(self.output), status,
                                json.dumps(self.result), ''))

    def test_only_recorded_candidate_path_and_time_are_decoded_in_memory(self):
        fake = SimpleNamespace(returncode=0, stdout=b'\xff\xd8test')
        with patch('backend.edit_learning.shutil.which', return_value='ffmpeg'), patch('backend.edit_learning.subprocess.run', return_value=fake) as run:
            preview = self.manager.visual_candidate_preview('job', 0, 'source')
        command = run.call_args.args[0]
        self.assertEqual(command[command.index('-i') + 1], str(self.source))
        self.assertEqual(command[command.index('-ss') + 1], '90.5')
        self.assertIn('file,pipe', command)
        self.assertEqual(command[-1], '-')
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertTrue(preview['identity_verified'])
        self.assertTrue(preview['data_url'].startswith('data:image/jpeg;base64,'))
        self.assertEqual(self.source.read_bytes(), b'source')

    def test_unapproved_inputs_malformed_candidates_and_changed_file_are_rejected(self):
        with patch('backend.edit_learning.subprocess.run') as run:
            for index, role in [(True, 'source'), (-1, 'source'), (1, 'source'), (0, 'path'), (99, 'output')]:
                with self.subTest(index=index, role=role), self.assertRaises(ValueError):
                    self.manager.visual_candidate_preview('job', index, role)
            self.source.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, '변경'):
                self.manager.visual_candidate_preview('job', 0, 'source')
            self.save_job(status='RUNNING')
            with self.assertRaises(ValueError):
                self.manager.visual_candidate_preview('job', 0, 'output')
            run.assert_not_called()

    def test_legacy_warning_and_youtube_link_require_no_media_download(self):
        self.result.pop('input_identities')
        self.save_job()
        fake = SimpleNamespace(returncode=0, stdout=b'\xff\xd8test')
        with patch('backend.edit_learning.shutil.which', return_value='ffmpeg'), patch('backend.edit_learning.subprocess.run', return_value=fake):
            self.assertFalse(self.manager.visual_candidate_preview('job', 0, 'source')['identity_verified'])
        self.save_job(source='https://www.youtube.com/watch?v=abcdefghijk')
        with patch('backend.edit_learning.subprocess.run') as run:
            self.assertEqual(self.manager.visual_candidate_preview('job', 0, 'source'),
                             {'kind': 'youtube', 'url': 'https://www.youtube.com/watch?v=abcdefghijk&t=90'})
            run.assert_not_called()

    def test_uses_this_managers_selected_ffmpeg_directory(self):
        tools = self.root / 'selected-tools'
        tools.mkdir()
        executable = tools / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
        executable.touch()
        self.manager.settings.save({'ffmpeg_directory': str(tools)})
        fake = SimpleNamespace(returncode=0, stdout=b'\xff\xd8test')
        with patch('backend.edit_learning.shutil.which') as global_find, patch('backend.edit_learning.subprocess.run', return_value=fake) as run:
            self.manager.visual_candidate_preview('job', 0, 'source')
            self.assertEqual(run.call_args.args[0][0], str(executable))
            global_find.assert_not_called()

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg 필요')
    def test_local_fade_preview_decodes_selected_fractional_presentation_timestamp(self):
        from PIL import Image
        source = self.root / 'reference.y4m'
        # Raw uncompressed frames with distinct luminances. The third frame
        # is displayed at 2*1001/30000 seconds, rounded to 66733 microseconds.
        frames = [b'FRAME\n' + bytes([y])*256 + bytes([128])*128 for y in (16,64,160,235)]
        source.write_bytes(b'YUV4MPEG2 W16 H16 F30000:1001 Ip A1:1 C420jpeg\n' + b''.join(frames))
        self.result['input_identities']['source'] = source_file_identity(source)
        self.result['style_analysis']['observations'] = [{'kind':'transition','basis':'paired_fade_samples',
            'parameters':{'frame_samples':[{'source_time_sec':.033367, 'output_time_sec':4},
                                          {'source_time_sec':.066733, 'output_time_sec':4.1}]}}]
        self.save_job(source=str(source))
        preview = self.manager.visual_candidate_preview('job', 0, 'source', 1)
        image = Image.open(io.BytesIO(base64.b64decode(preview['data_url'].split(',',1)[1])))
        self.assertTrue(160 <= image.convert('L').getpixel((0,0)) <= 170)
        for index in (None, -1, 2, True):
            with self.assertRaises(ValueError):
                self.manager.visual_candidate_preview('job',0,'source',index)
        self.save_job(source='https://www.youtube.com/watch?v=abcdefghijk')
        with patch('backend.edit_learning.subprocess.run') as run:
            self.assertEqual(self.manager.visual_candidate_preview('job',0,'source',1)['url'],
                             'https://www.youtube.com/watch?v=abcdefghijk&t=0')
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
