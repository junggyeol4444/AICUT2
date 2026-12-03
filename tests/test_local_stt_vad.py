import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from backend import local_ai


class LocalSttVadTest(unittest.TestCase):
    """The faster-whisper worker must skip non-speech before Whisper writes text over it."""

    def run_worker(self, segments, decode_audio=None):
        calls = []

        class Model:
            def __init__(self, *args, **kwargs):
                calls.append(('init', args, kwargs))

            def transcribe(self, audio, **kwargs):
                calls.append(('transcribe', kwargs))
                return iter(segments), SimpleNamespace(language='ko')

        modules = {'faster_whisper': SimpleNamespace(WhisperModel=Model),
                   'faster_whisper.audio': SimpleNamespace(decode_audio=decode_audio or (
                       lambda path: np.zeros(16000 * 20, dtype=np.float32)))}
        with tempfile.TemporaryDirectory() as directory, patch.dict('sys.modules', modules):
            args = SimpleNamespace(audio=str(Path(directory) / 'track.wav'), model='m', device='cpu',
                                   language='ko', output_dir=directory)
            local_ai.transcribe(args)
            payload = json.loads((Path(directory) / 'track.json').read_text(encoding='utf-8'))
        return calls, payload

    def test_vad_filter_is_requested_and_recorded(self):
        calls, payload = self.run_worker([])
        transcribe = [call for call in calls if call[0] == 'transcribe']
        self.assertEqual(len(transcribe), 1)
        self.assertIs(transcribe[0][1]['vad_filter'], True)
        self.assertIs(transcribe[0][1]['word_timestamps'], True)
        self.assertEqual(payload['vad_filter'], 'silero')
        # No speech found: an empty transcript, not an error.
        self.assertEqual(payload['segments'], [])

    def test_pyav_19_decoder_error_uses_the_same_decoding_without_the_removed_argument(self):
        from backend import speech_audio

        def broken(path):
            raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")
        with patch.object(speech_audio, 'decode_with_pyav',
                          return_value=np.zeros(16000 * 5, dtype=np.float32)) as fallback:
            calls, payload = self.run_worker([], broken)
        fallback.assert_called_once()
        self.assertEqual(payload['audio_decoder'], 'pyav_without_metadata_errors')
        self.assertEqual([call[0] for call in calls], ['init', 'transcribe'])
        _, payload = self.run_worker([])
        self.assertEqual(payload['audio_decoder'], 'faster_whisper')

    def test_speech_after_skipped_stretch_keeps_original_times(self):
        word = SimpleNamespace(start=12.2, end=12.8, word=' 안녕', probability=.9)
        calls, payload = self.run_worker([SimpleNamespace(start=12.0, end=13.0, text=' 안녕', words=[word])])
        self.assertEqual(payload['segments'][0]['start'], 12.0)
        self.assertEqual(payload['segments'][0]['words'][0]['start'], 12.2)


if __name__ == '__main__':
    unittest.main()
