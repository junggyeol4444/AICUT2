"""End-to-end: a slowed cut planned by the style planner, rendered by real FFmpeg.

The source has short 1 kHz beeps at known source times. After planning a
0.5x slow-motion cut, a BGM range and a sound effect on a dialogue anchor,
the rendered MP4 is measured: picture length in frames, where each beep, the
sound effect and the music actually are, and the burned subtitle event times.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.local_ai import apply_editing_style
from backend.media import probe_sound_effect
from backend.render import RenderPlan, render
from backend.subtitles import build_output_cues, write_ass_subtitles

RATE = 48000


def tone(frequency, seconds, path, *, start=0.0, total=None, volume=.5):
    total = total or seconds
    samples = np.zeros(int(total * RATE), dtype=np.float32)
    t = np.arange(int(seconds * RATE)) / RATE
    begin = int(start * RATE)
    samples[begin:begin + len(t)] = volume * np.sin(2 * np.pi * frequency * t)
    raw = path.with_suffix('.f32')
    raw.write_bytes(samples.astype('<f4').tobytes())
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'f32le', '-ar', str(RATE), '-ac', '1', '-i', str(raw),
                    str(path)], check=True)
    raw.unlink()


def band_energy(samples, frequency, window=.02):
    """Energy at one frequency per window, via a matched sinusoid (Goertzel-like)."""
    size = int(window * RATE)
    t = np.arange(size) / RATE
    probe = np.exp(-2j * np.pi * frequency * t)
    count = len(samples) // size
    frames = samples[:count * size].reshape(count, size)
    return np.abs(frames @ probe) / size


def active_spans(energy, window=.02, threshold_ratio=.25):
    """Contiguous windows above a quarter of that band's own peak (relative, per band)."""
    active = energy > energy.max() * threshold_ratio
    spans, start = [], None
    for index, on in enumerate(active):
        if on and start is None:
            start = index
        if not on and start is not None:
            spans.append((start * window, index * window))
            start = None
    if start is not None:
        spans.append((start * window, len(active) * window))
    return spans


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
class SpeedRenderSyncTest(unittest.TestCase):
    def test_slowed_cut_keeps_picture_dialogue_music_and_effects_in_sync(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            beeps, source = root / 'beeps.wav', root / 'source.mp4'
            # 1 kHz beeps of 0.1 s at source 1.0 s and 4.0 s.
            samples = np.zeros(6 * RATE, dtype=np.float32)
            for at in (1.0, 4.0):
                t = np.arange(int(.1 * RATE)) / RATE
                samples[int(at * RATE):int(at * RATE) + len(t)] = .5 * np.sin(2 * np.pi * 1000 * t)
            raw = root / 'beeps.f32'
            raw.write_bytes(samples.astype('<f4').tobytes())
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'f32le', '-ar', str(RATE), '-ac', '1', '-i', str(raw),
                            str(beeps)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=s=320x180:r=30:d=6', '-i', str(beeps),
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', '-b:a', '192k', str(source)],
                           check=True)
            music, click = root / 'music.wav', root / 'click.wav'
            tone(300, 20, music, volume=.3)
            tone(2500, .15, click, volume=.5)
            transcript = [{'start_sec': 1.0, 'end_sec': 1.5, 'text': '와'}, {'start_sec': 4.0, 'end_sec': 4.5, 'text': '오'}]
            cuts = [{'cut_id': 'a', 'sequence_order': 1, 'source_start_sec': 0, 'source_end_sec': 2, 'pacing_mode': 'KEEP'},
                    {'cut_id': 'b', 'sequence_order': 2, 'source_start_sec': 3, 'source_end_sec': 5, 'pacing_mode': 'KEEP'}]
            episode = {'timeline': cuts, 'metadata': {}}
            settings = {'playback_rate': .5, 'bgm_path': str(music), 'bgm_gain_db': 0, 'bgm_fade_in_sec': 0,
                        'bgm_fade_out_sec': 0,
                        'sound_effects': [{'name': '클릭', 'description': '반응', 'path': str(click), 'gain_db': 0,
                                           **probe_sound_effect(str(click))}]}
            decision = {'music_ranges': [{'first_cut': 1, 'last_cut': 1, 'reason': '두 번째 장면'}],
                        'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                        'slow_motion_cuts': [{'cut_index': 0, 'replay': False, 'reason': '반응 강조'}],
                        'sound_effects': [{'asset_index': 0, 'cut_index': 0, 'anchor_index': 0, 'reason': '와'}]}
            with patch('backend.local_ai.chat', return_value=decision):
                apply_editing_style('model', {'episodes': [episode]}, transcript,
                                    {'render_settings': settings}, frame_rate=30)
            plan = episode['metadata']['style_edit_plan']
            self.assertEqual(plan['sound_effect_cues'][0]['start_sec'], 2.0)
            cues, total = build_output_cues(cuts, transcript, frame_rate=30)
            self.assertEqual(total, 6)
            subtitle = write_ass_subtitles(cues, {'font_name': 'DejaVu Sans', 'font_size': 24,
                'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000', 'margin_v': 10}, root / 'sub.ass', total)
            events = [line for line in Path(subtitle).read_text(encoding='utf-8-sig').splitlines()
                      if line.startswith('Dialogue:')]
            self.assertTrue(events[0].startswith('Dialogue: 0,0:00:02.00,0:00:03.00'))
            self.assertTrue(events[-1].startswith('Dialogue: 0,0:00:05.00,0:00:05.50'))
            output = root / 'out.mp4'
            render(RenderPlan(str(source), str(output), tuple(cuts), width=320, height=180, frame_rate=30,
                              subtitle_path=subtitle, music_cues=tuple(
                                  {**cue, 'clock_basis': 'retained_source_cuts'}
                                  for cue in plan['music_cues'] + plan['sound_effect_cues'])))
            probe = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
                'stream=codec_type,nb_read_frames:format=duration', '-of', 'json', str(output)],
                capture_output=True, check=True).stdout)
            video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
            self.assertEqual(int(video['nb_read_frames']), 180)
            pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:a:0', '-ac', '1', '-ar', str(RATE),
                                  '-f', 'f32le', 'pipe:1'], capture_output=True, check=True).stdout
            audio = np.frombuffer(pcm, dtype='<f4')
            self.assertAlmostEqual(len(audio) / RATE, 6.0, delta=.05)
            beep = active_spans(band_energy(audio, 1000))
            # Slowed 0.5x: the 0.1 s beep at source 1.0 s plays at output 2.0 s for 0.2 s.
            self.assertEqual(len(beep), 2, beep)
            # Time-stretching spreads an onset earlier at 0.5x (measured on a
            # burst: atempo about 38 ms, rubberband crisp about 13 ms); the end stays on time.
            self.assertAlmostEqual(beep[0][0], 2.0, delta=.05)
            self.assertAlmostEqual(beep[0][1], 2.2, delta=.03)
            self.assertAlmostEqual(beep[1][0], 5.0, delta=.04)
            self.assertAlmostEqual(beep[1][1] - beep[1][0], .1, delta=.06)
            effect = active_spans(band_energy(audio, 2500))
            self.assertEqual(len(effect), 1, effect)
            self.assertAlmostEqual(effect[0][0], 2.0, delta=.04)
            bgm = active_spans(band_energy(audio, 300))
            self.assertEqual(len(bgm), 1, bgm)
            self.assertAlmostEqual(bgm[0][0], 4.0, delta=.05)
            self.assertAlmostEqual(bgm[0][1], 6.0, delta=.05)


if __name__ == '__main__':
    unittest.main()
