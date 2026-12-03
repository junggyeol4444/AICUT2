"""Speech audio for faster-whisper when PyAV 19 rejects faster-whisper's own decoder.

The unit tests use stand-ins. The real-decoding test runs where PyAV is installed (the user's local
AI Python); the app's own test Python has no PyAV, so it is skipped there.
"""
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend import speech_audio

PYAV_ERROR = TypeError("open() got an unexpected keyword argument 'metadata_errors'")


class DecoderChoiceTest(unittest.TestCase):
    def test_faster_whispers_own_decoder_is_used_when_it_works(self):
        samples = np.ones(10, dtype=np.float32)
        self.assertEqual(speech_audio.decode_speech_audio('a.wav', lambda path: samples), (samples, 'faster_whisper'))

    def test_the_pyav_19_error_falls_back_to_the_same_decoding_without_the_argument(self):
        def broken(path):
            raise PYAV_ERROR
        with patch.object(speech_audio, 'decode_with_pyav', return_value='decoded') as fallback:
            self.assertEqual(speech_audio.decode_speech_audio(Path('a.wav'), broken),
                             ('decoded', 'pyav_without_metadata_errors'))
        fallback.assert_called_once_with(Path('a.wav'))

    def test_other_errors_are_not_hidden(self):
        for error in (TypeError('something else'), ValueError('bad file'), OSError('missing')):
            def broken(path, error=error):
                raise error
            with patch.object(speech_audio, 'decode_with_pyav') as fallback, self.assertRaises(type(error)):
                speech_audio.decode_speech_audio('a.wav', broken)
            fallback.assert_not_called()


def tone(folder):
    # The chunk format the app gives the speech worker: 16-bit PCM WAV at the source rate and channels.
    path = Path(folder) / 'tone.wav'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                    '-ac', '2', '-ar', '44100', '-acodec', 'pcm_s16le', str(path)], check=True)
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 's16le', '-'], capture_output=True,
                         check=True).stdout
    left = np.frombuffer(raw, dtype='<i2')[0::2].astype(np.float64) / 32768
    return path, float(np.sqrt(np.mean(left ** 2)))


@unittest.skipUnless(importlib.util.find_spec('av') and shutil.which('ffmpeg'), 'PyAV or FFmpeg is missing')
class RealDecodingTest(unittest.TestCase):
    def test_stereo_44k_tone_becomes_16k_mono_float(self):
        with tempfile.TemporaryDirectory() as folder:
            path, level = tone(folder)
            samples = speech_audio.decode_with_pyav(path)
        self.assertEqual(samples.dtype, np.float32)
        self.assertLess(abs(len(samples) - 32000), 160)
        # Both channels hold the same tone, so the mono mix keeps one channel's level.
        self.assertAlmostEqual(float(np.sqrt(np.mean(samples[1600:-1600] ** 2))), level, places=3)

    @unittest.skipUnless(importlib.util.find_spec('faster_whisper'), 'faster-whisper is missing')
    def test_same_samples_as_faster_whispers_own_decoder_where_it_still_works(self):
        from faster_whisper.audio import decode_audio
        with tempfile.TemporaryDirectory() as folder:
            path, _ = tone(folder)
            try:
                expected = decode_audio(str(path))
            except TypeError as error:
                self.skipTest(f'faster-whisper cannot decode with this PyAV: {error}')
            np.testing.assert_array_equal(speech_audio.decode_with_pyav(path), expected)


if __name__ == '__main__':
    unittest.main()
