import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.media import source_file_identity
from backend.pipeline import PipelineManager


def segment(text):
    return {'track_index':0, 'start_sec':1, 'end_sec':2, 'speaker_tag':'A',
            'text':text, 'confidence':None, 'words':[]}


class ImportedTranscriptTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root/'original.mkv'
        self.source.write_bytes(b'local test source')
        self.db = Database(self.root/'app.db')
        self.project = self.db.create_project({'file_path':str(self.source)})['project_id']
        self.options = {'stt_executable':['example'], 'audio_paths':[str(self.root/'audio.wav')],
                        'output_directory':str(self.root/'analysis')}
        self.manager = PipelineManager(self.db, probe=lambda _:SimpleNamespace(to_dict=lambda:{
            'duration_sec':10, 'width':1920, 'height':1080, 'audio_tracks':1}))
        self.addCleanup(self.manager.shutdown)

    def test_resume_reads_the_imported_text_even_with_an_old_stt_checkpoint(self):
        with patch.object(self.manager, '_transcribe_chunk', return_value={'segments':[segment('모델 대사')]}) as stt:
            self.manager.run_sync(self.project, options=self.options)
            self.db.replace_transcript(self.project, [segment('직접 수정한 대사')], imported_source=source_file_identity(self.source))
            self.assertFalse(self.manager.run_sync(self.project, options=self.options)['failed'])
            self.assertEqual(stt.call_count, 1)
            data = self.db.analysis_input(self.project)
            self.assertEqual([row['text'] for row in data['transcript']], ['직접 수정한 대사'])
            self.assertFalse(any(row['kind']=='imported_transcript' for row in data['artifacts']))
            self.assertIsNone(self.db.transcript_source_identity(self.project))
            self.source.write_bytes(b'different project file at the same name')
            self.assertFalse(self.manager.run_sync(self.project, options=self.options)['failed'])
            self.assertEqual(stt.call_count, 2)
            self.assertIsNone(self.db.imported_transcript(self.project))

    def test_new_import_during_recognition_survives_until_next_resume(self):
        def recognition(*args, **kwargs):
            self.db.replace_transcript(self.project, [segment('새 수정')], imported_source=source_file_identity(self.source))
            return {'segments':[segment('이전 인식 결과')]}
        with patch.object(self.manager, '_transcribe_chunk', side_effect=recognition) as stt:
            self.assertTrue(self.manager.run_sync(self.project, options=self.options)['failed'])
            self.assertIn('입력한 대사를 보존', self.db.get_project(self.project)['error_message'])
            self.assertFalse(self.manager.run_sync(self.project, options=self.options)['failed'])
            self.assertEqual(stt.call_count, 1)
        self.assertEqual(self.db.analysis_input(self.project)['transcript'][0]['text'], '새 수정')
