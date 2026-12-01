"""Verify actual audio selection without downloading or loading an AI model."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import numpy as np
from backend.alignment_worker import extract_alignment_audio

FFMPEG = os.environ.get('AICUT_TEST_FFMPEG') or shutil.which('ffmpeg')


@unittest.skipUnless(FFMPEG, 'Set AICUT_TEST_FFMPEG for audio extraction checks')
class AlignmentAudioTrackTest(unittest.TestCase):
    def test_row_track_overrides_default_and_missing_track_uses_default(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'two-tracks.mkv'
            subprocess.run([FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                            'sine=frequency=440:duration=1', '-f', 'lavfi', '-i',
                            'sine=frequency=880:duration=1', '-map', '0:a', '-map', '1:a',
                            '-c:a', 'pcm_s16le', str(source)], check=True)
            request = {'source': str(source), 'ffmpeg': FFMPEG, 'track_index': 0}
            for row, default, expected in [({'track_index': 1}, 0, 880),
                                            ({'track_index': 0}, 1, 440), ({}, 1, 880)]:
                with self.subTest(row=row, default=default):
                    audio = extract_alignment_audio({**request, 'track_index': default}, row, .2, .8, 16000)
                    frequency = np.fft.rfftfreq(len(audio), 1/16000)[np.abs(np.fft.rfft(audio)).argmax()]
                    self.assertAlmostEqual(frequency, expected, delta=2)
