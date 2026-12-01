"""Slowed cuts: where a sound starts after the audio is time-stretched.

A 0.3 s 1 kHz burst sits at source 1.0 s. The cut 0-2 s is played at 0.5x,
so the burst should start at output 2.0 s and end at 2.6 s. Real FFmpeg
renders it twice: with rubberband (chosen automatically when the build has
it) and with the atempo fallback. The half-level onset of each is measured.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.render import RenderPlan, has_filter, render
from backend.visual_effects import stretch_filter

RATE = 48000


def burst_source(root):
    samples = np.zeros(4 * RATE, dtype=np.float32)
    t = np.arange(int(.3 * RATE)) / RATE
    samples[RATE:RATE + len(t)] = .5 * np.sin(2 * np.pi * 1000 * t)
    raw = root / 'burst.f32'
    raw.write_bytes(samples.astype('<f4').tobytes())
    source = root / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=gray:s=160x90:r=30:d=4',
                    '-f', 'f32le', '-ar', str(RATE), '-ac', '1', '-i', str(raw), '-shortest',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'pcm_s16le', str(source.with_suffix('.mov'))],
                   check=True)
    return source.with_suffix('.mov')


def envelope(audio, frequency=1000, window=.005):
    t = np.arange(len(audio)) / RATE
    i = audio * np.cos(2 * np.pi * frequency * t)
    q = audio * np.sin(2 * np.pi * frequency * t)
    size = int(window * RATE)
    kernel = np.ones(size) / size
    return 2 * np.hypot(np.convolve(i, kernel, 'same'), np.convolve(q, kernel, 'same'))


def half_level_span(env):
    plateau = np.median(env[env > .5 * env.max()])
    above = np.flatnonzero(env >= .5 * plateau)
    return above[0] / RATE, above[-1] / RATE


def rendered_audio(root, name):
    output = root / name
    render(RenderPlan(str(burst_source(root)), str(output),
                      ({'cut_id': 'a', 'source_start_sec': 0, 'source_end_sec': 2,
                        'visual_effect': {'playback_rate': .5}},),
                      width=160, height=90, frame_rate=30))
    pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:a:0', '-ac', '1', '-ar', str(RATE),
                          '-f', 'f32le', 'pipe:1'], capture_output=True, check=True).stdout
    return np.frombuffer(pcm, dtype='<f4')


class StretchFilterTests(unittest.TestCase):
    def test_filter_text(self):
        self.assertEqual(stretch_filter(.5, 'rubberband'), 'rubberband=tempo=0.5:transients=crisp:window=short')
        self.assertEqual(stretch_filter(.25, 'rubberband'), 'rubberband=tempo=0.25:transients=crisp:window=short')
        self.assertEqual(stretch_filter(.25), 'atempo=0.5,atempo=0.5')

    def test_probe_reads_filter_listing(self):
        class Listing:
            returncode = 0
            stdout = ' T.. atempo            A->A       Adjust audio tempo.\n ... rubberband        A->A       Apply time-stretching.\n'
        self.assertTrue(has_filter('ffmpeg-x', 'rubberband', lambda *a, **k: Listing()))
        self.assertFalse(has_filter('ffmpeg-x', 'rubber', lambda *a, **k: Listing()))


@unittest.skipUnless(shutil.which('ffmpeg') and has_filter(shutil.which('ffmpeg'), 'rubberband'),
                     'FFmpeg without librubberband')
class RubberbandOnsetTests(unittest.TestCase):
    def test_slowed_burst_starts_closer_to_its_place_than_atempo(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            stretched = rendered_audio(root, 'rubberband.mp4')
            with patch('backend.render.has_filter', return_value=False):
                fallback = rendered_audio(root, 'atempo.mp4')
        self.assertAlmostEqual(len(stretched) / RATE, 4.0, delta=.05)
        start, end = half_level_span(envelope(stretched))
        old_start, old_end = half_level_span(envelope(fallback))
        self.assertAlmostEqual(start, 2.0, delta=.025)
        self.assertAlmostEqual(end, 2.6, delta=.03)
        self.assertLess(abs(start - 2.0), abs(old_start - 2.0))


if __name__ == '__main__':
    unittest.main()
