import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from backend.editor_audio import prepare_editor_music, prepare_editor_sound_effects


class EditorAudioTest(unittest.TestCase):
    def test_overlapping_sound_effects_are_not_looped_or_merged(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'effect.wav';source.write_bytes(b'audio')
            cue={'path':str(source),'name':'반응','start_sec':0,'end_sec':1,'gain_db':-6,'fade_in_sec':0,'fade_out_sec':0}
            commands=[]
            def runner(command,**kwargs):
                commands.append(command);Path(command[-1]).write_bytes(b'audio')
                return SimpleNamespace(returncode=0,stderr='')
            with patch('backend.editor_audio.find_tool',return_value='ffmpeg'):
                result=prepare_editor_sound_effects([cue,cue],root/'out',30,60,runner)
            self.assertEqual(len(result),2)
            self.assertNotEqual(result[0]['path'],result[1]['path'])
            for command in commands:
                self.assertNotIn('-stream_loop',command)
                self.assertIn('apad',command)

    def test_lossless_clip_keeps_gain_and_fades_for_native_editing(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'chosen.wav';source.write_bytes(b'source')
            cue={'path':str(source),'start_sec':1.5,'end_sec':3.5,'gain_db':-8,'fade_in_sec':.2,'fade_out_sec':.3}
            commands=[]
            def runner(command,**kwargs):
                commands.append(command);Path(command[-1]).write_bytes(b'lossless audio')
                return SimpleNamespace(returncode=0,stderr='')
            with patch('backend.editor_audio.find_tool',return_value='ffmpeg'):
                result=prepare_editor_music([cue],root/'out',30,120,runner)
            self.assertEqual({k:v for k,v in result[0].items() if k!='path'},
                {'output_start_frame':45,'frame_count':60,'gain_db':-8,'fade_in_frames':6,'fade_out_frames':9})
            self.assertNotIn('-af',commands[0])
            self.assertIn('flac',commands[0])
            self.assertEqual(commands[0][commands[0].index('-t')+1],'2.0')
            self.assertEqual(source.read_bytes(),b'source')
            self.assertTrue(Path(result[0]['path']).is_file())

    def test_failure_preserves_previous_file_and_removes_temporary_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.wav';source.write_bytes(b'source')
            destination=root/'music-0000.flac';destination.write_bytes(b'previous')
            cue={'path':str(source),'start_sec':0,'end_sec':2,'gain_db':-6,'fade_in_sec':0,'fade_out_sec':0}
            def fail(command,**kwargs):
                Path(command[-1]).write_bytes(b'partial')
                return SimpleNamespace(returncode=1,stderr='failure')
            with patch('backend.editor_audio.find_tool',return_value='ffmpeg'),self.assertRaises(ValueError):
                prepare_editor_music([cue],root,30,60,fail)
            self.assertEqual(destination.read_bytes(),b'previous')
            self.assertFalse((root/'music-0000.tmp.flac').exists())

    def test_invalid_or_overlapping_music_fails_before_processing(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.wav';source.write_bytes(b'source')
            cue={'path':str(source),'start_sec':0,'end_sec':2,'gain_db':-6,'fade_in_sec':0,'fade_out_sec':0}
            runner=Mock()
            with patch('backend.editor_audio.find_tool',return_value='ffmpeg'):
                for cues in ([cue,cue],[{**cue,'end_sec':3}],[{**cue,'gain_db':float('nan')}],[{**cue,'fade_in_sec':3}]):
                    with self.assertRaises(ValueError):prepare_editor_music(cues,root/'out',30,60,runner)
            runner.assert_not_called()
