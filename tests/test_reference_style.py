"""Measuring cuts, captions and sound effects of one finished video (C2)."""
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np

from backend import reference_style as rs
from backend.database import Database
from backend.editing_styles import list_styles, save_style


def scene(seed, height=90, width=160):
    """A textured gray picture with large shapes, so shifted or enlarged copies stay recognizable."""
    random = np.random.RandomState(seed)
    small = random.randint(0, 256, (height // 10 + 1, width // 10 + 1)).astype(np.float32)
    picture = rs.resize(small, height, width)          # smooth shapes, like a real picture
    picture += random.randint(-3, 4, (height, width))
    return np.clip(picture, 0, 255).astype(np.uint8)


def enlarge(frame, scale, center=(0.5, 0.5)):
    height, width = frame.shape
    crop_height, crop_width = int(round(height / scale)), int(round(width / scale))
    top = int(round(center[1] * height - crop_height / 2))
    left = int(round(center[0] * width - crop_width / 2))
    return np.clip(rs.resize(frame[top:top + crop_height, left:left + crop_width], height, width), 0, 255).astype(np.uint8)


def moving(frame, step):
    """The same picture with a subject drifting one pixel per frame and a little sensor noise."""
    picture = frame.astype(np.int16)
    subject = scene(9)[20:70, 30:80].astype(np.int16)
    left = 20 + step
    picture[20:70, left:left + 50] = subject
    noise = np.random.RandomState(step).randint(-1, 2, picture.shape)
    return np.clip(picture + noise, 0, 255).astype(np.uint8)


class CutTests(unittest.TestCase):
    def run_frames(self, frames, fps=30):
        detector = rs.CutDetector(fps)
        for frame in frames:
            detector.push(frame)
        return detector.finish()

    def test_hard_jump_and_zoom_cuts(self):
        first, second = scene(1), scene(2)
        frames = [moving(first, i) for i in range(45)] + [moving(second, i) for i in range(45)]
        frames += [moving(second, 55 + i) for i in range(30)]                           # the subject jumps ahead: jump cut
        base = moving(second, 85)
        frames += [enlarge(base, 1.3, (0.55, 0.5)) for _ in range(45)]                   # enlarged: punch-in
        frames += [base for _ in range(45)]                                              # back: punch-out
        result = self.run_frames(frames)
        cuts = [(round(cut['time_sec'], 2), cut['kind']) for cut in result['cuts']]
        self.assertEqual([kind for _, kind in cuts], ['hard', 'jump', 'punch_in', 'punch_out'])
        self.assertEqual([time for time, _ in cuts], [1.5, 3.0, 4.0, 5.5])
        self.assertAlmostEqual(result['cuts'][2]['zoom'], 1.3)
        summary = rs.shot_summary(result['cuts'], result['gradual'], 7.0)
        self.assertEqual(summary['shots'], 5)
        self.assertEqual(summary['kinds'], {'hard': 1, 'jump': 1, 'punch_in': 1, 'punch_out': 1})

    def test_repeated_frames_flash_fade_and_dissolve(self):
        first, second = scene(3), scene(4)
        # 12 fps footage in a 30 fps file (each picture repeated 2-3 times): its picture changes are motion, not cuts.
        pictures = [moving(first, step) for step in range(80)]
        repeated = [pictures[i * 12 // 30] for i in range(90)]
        self.assertEqual(self.run_frames(repeated)['cuts'], [])
        flash = [first] * 30 + [np.full_like(first, 255)] * 2 + [first] * 30
        result = self.run_frames(flash)
        self.assertEqual(result['cuts'], [])
        self.assertEqual([item['kind'] for item in result['flashes']], ['flash'])
        fade = [first] * 30 + [(first * (1 - k / 10)).astype(np.uint8) for k in range(1, 11)] + [np.zeros_like(first)] * 3
        fade += [(second * (k / 10)).astype(np.uint8) for k in range(1, 11)] + [second] * 30
        result = self.run_frames(fade)
        self.assertEqual([item['kind'] for item in result['gradual']], ['fade_black'])
        self.assertEqual(result['cuts'], [])
        blend = [first] * 30 + [(first * (1 - k / 20) + second * (k / 20)).astype(np.uint8) for k in range(1, 20)] + [second] * 30
        result = self.run_frames(blend)
        self.assertEqual([item['kind'] for item in result['gradual']], ['dissolve'])
        self.assertTrue(0.9 <= result['gradual'][0]['time_sec'] <= 1.8)


def small_subject(background, left, top, step):
    """A still picture with a small textured subject (an avatar in a corner) and a little sensor noise."""
    picture = background.astype(np.int16)
    subject = scene(11)[10:34, 10:28].astype(np.int16) // 2 + 128      # 24x18, unlike the background
    picture[top:top + 24, left:left + 18] = subject
    noise = np.random.RandomState(step).randint(-1, 2, picture.shape)
    return np.clip(picture + noise, 0, 255).astype(np.uint8)


class StillCameraJumpTests(unittest.TestCase):
    """Jump cuts where only a small part of a still picture changes (C17)."""

    def run_frames(self, frames, fps=30, regions=None):
        detector = rs.CutDetector(fps, regions=regions)
        for frame in frames:
            detector.push(frame)
        return detector.finish()

    def test_a_small_subject_that_jumps_on_a_still_picture(self):
        back = scene(5)
        # The subject drifts a pixel every six frames, then the cut moves it on by twelve pixels.
        frames = [small_subject(back, 100 + i // 6, 50, i) for i in range(60)]
        frames += [small_subject(back, 122 + i // 6, 50, 60 + i) for i in range(60)]
        whole = np.abs(frames[60].astype(int) - frames[59].astype(int)).mean()
        self.assertLess(whole, rs.MIN_CUT_DIFFERENCE)               # the whole-frame test cannot see it
        result = self.run_frames(frames)
        self.assertEqual([(cut['time_sec'], cut['kind'], cut['basis']) for cut in result['cuts']],
                         [(2.0, 'jump', 'local_change')])
        # The same footage at 12 fps in a 30 fps file (pictures repeated): still one cut.
        pictures = [small_subject(back, 100 + i // 3, 50, i) for i in range(24)]
        pictures += [small_subject(back, 122 + i // 3, 50, 24 + i) for i in range(24)]
        repeated = [pictures[i * 12 // 30] for i in range(120)]
        self.assertEqual([cut['basis'] for cut in self.run_frames(repeated)['cuts']], ['local_change'])

    def test_continuous_motion_camera_moves_captions_and_pop_ups_are_not_cuts(self):
        back = scene(6)
        # A subject crossing the picture quickly: every frame changes about as much.
        crossing = [small_subject(back, 4 + 3 * i, 40, i) for i in range(45)]
        self.assertEqual(self.run_frames(crossing)['cuts'], [])
        # A camera that moves (the whole picture pans): the cell test is off, the subject jump is not taken.
        wide = scene(7, 90, 320)
        panning = [small_subject(wide[:, i:i + 160].copy(), 112 + (i >= 60) * 22, 50, i) for i in range(120)]
        self.assertFalse(any(cut.get('basis') == 'local_change' for cut in self.run_frames(panning)['cuts']))
        # A caption (thin bright strokes) that appears in one frame inside a caption area.
        captioned = [small_subject(back, 100 + i // 6, 20, i) for i in range(90)]
        for frame in captioned[45:]:
            frame[76:84, 40:120:4] = 250
            frame[76:78, 40:120] = 250
        self.assertEqual(self.run_frames(captioned, regions=[(0.24, 0.8, 0.76, 0.97)])['cuts'], [])
        self.assertEqual([cut['basis'] for cut in self.run_frames(captioned)['cuts']], ['local_change'])
        # A pop-up that shows for two frames and goes away again.
        popped = [small_subject(back, 100 + i // 6, 50, i) for i in range(90)]
        for frame in popped[45:47]:
            frame[10:30, 20:50] = 255
        self.assertEqual(self.run_frames(popped)['cuts'], [])


def breathing_subject(background, level, step):
    """A still picture with a small subject whose brightness drifts slowly (a person who hardly moves)."""
    picture = background.astype(np.float32)
    subject = scene(11)[10:30, 10:40].astype(np.float32) // 2 + 100 + level     # inside one grid cell
    picture[46:66, 84:114] = subject
    noise = np.random.RandomState(step).randint(-1, 2, picture.shape)
    return np.clip(np.round(picture) + noise, 0, 255).astype(np.uint8)


def voiced_sound(seconds, seed=0, rate=rs.SOUND_RATE):
    """Speech-like sound: syllables of a voice with a gliding pitch and changing vowel colour, short gaps."""
    random = np.random.RandomState(seed)
    samples = np.zeros(int(seconds * rate))
    position = 0
    while position < len(samples):
        length = int(random.uniform(0.15, 0.3) * rate)
        pitch = random.uniform(100, 180) * np.linspace(1, random.uniform(0.85, 1.15), length)
        phase = 2 * np.pi * np.cumsum(pitch) / rate
        formants = (random.uniform(300, 900), random.uniform(1000, 2200))
        voice = sum(np.sin(h * phase) / (1 + ((pitch * h - formants[0]) / 100) ** 2)
                    + 0.5 * np.sin(h * phase) / (1 + ((pitch * h - formants[1]) / 150) ** 2) for h in range(1, 30))
        voice *= np.minimum(1, np.minimum(np.arange(length), length - np.arange(length)) / (0.02 * rate))
        end = min(len(samples), position + length)
        samples[position:end] += 0.2 * voice[:end - position] / (np.abs(voice).max() + 1e-9)
        position = end + int(random.uniform(0.0, 0.04) * rate)
    samples += random.randn(len(samples)) * 10 ** (-60 / 20)
    return samples.astype(np.float32)


class SoundSplicedJumpTests(unittest.TestCase):
    """Jump cuts that barely change the picture, confirmed by a splice in the sound (C18)."""

    fps = 30

    def footage(self, cuts, removed=24, seconds=8, delay_sec=0.0, seed=0):
        """Picture and sound with ``removed`` frames cut out after each frame in ``cuts`` (both cut together)."""
        back = scene(5)
        total = seconds * self.fps + removed * len(cuts)
        kept = [index for index in range(total)
                if not any(cut + offset <= index < cut + offset + removed
                           for offset, cut in ((position * removed, cut) for position, cut in enumerate(cuts)))]
        frames = [breathing_subject(back, 0.2 * index, position) for position, index in enumerate(kept)]
        source = voiced_sound(total / self.fps + 1, seed)
        edge = lambda index: int(round(index * rs.SOUND_RATE / self.fps))
        sound = np.concatenate([source[edge(index):edge(index + 1)] for index in kept])
        if delay_sec:
            sound = np.concatenate([np.zeros(int(delay_sec * rs.SOUND_RATE), np.float32), sound])
        return frames, sound

    def measure(self, frames, sound, keyframes=()):
        detector = rs.CutDetector(self.fps)
        for frame in frames:
            detector.push(frame)
        result = detector.finish()
        jumps, note = rs.sound_spliced_jumps(result['weak_changes'], sound, rs.SOUND_RATE, self.fps,
                                             keyframes=keyframes)
        return result, jumps, note

    def test_small_picture_change_with_a_sound_splice_is_a_jump_cut(self):
        frames, sound = self.footage([90])
        result, jumps, _ = self.measure(frames, sound)
        self.assertEqual(result['cuts'], [])                          # too small for the picture tests alone
        self.assertEqual([(jump['time_sec'], jump['kind'], jump['basis']) for jump in jumps], [(3.0, 'jump', 'sound_splice')])
        # The same picture with sound that runs on unbroken: not a cut.
        _, unbroken = self.footage([], seconds=9)
        self.assertEqual(self.measure(frames, unbroken[:len(sound)])[1], [])
        # Silence around the boundary cannot show a splice.
        quiet = sound * 0.001
        self.assertEqual(self.measure(frames, quiet)[1], [])
        # An encoder keyframe on that frame needs a clearly larger picture change.
        weak = [(90, 3.0, [10])]
        self.assertEqual(len(rs.sound_spliced_jumps(weak, sound, rs.SOUND_RATE, self.fps)[0]), 1)
        self.assertEqual(rs.sound_spliced_jumps(weak, sound, rs.SOUND_RATE, self.fps, keyframes=[90])[0], [])
        stronger = [(90, 5.0, [10])]
        self.assertEqual(len(rs.sound_spliced_jumps(stronger, sound, rs.SOUND_RATE, self.fps, keyframes=[90])[0]), 1)
        # Next to a cut already found, or at an added sound effect, it is not counted again.
        self.assertEqual(rs.sound_spliced_jumps(weak, sound, rs.SOUND_RATE, self.fps, taken_sec=[3.1])[0], [])
        self.assertEqual(rs.sound_spliced_jumps(weak, sound, rs.SOUND_RATE, self.fps, effects_sec=[3.05])[0], [])

    def crossfaded(self, cut, removed, fade_sec, seed, seconds=8):
        """Sound with ``removed`` frames cut out after frame ``cut`` and the two sides joined by a
        constant-power crossfade of ``fade_sec`` centred on the frame boundary."""
        total = seconds * self.fps + removed
        source = voiced_sound(total / self.fps + 1, seed)
        edge = lambda index: int(round(index * rs.SOUND_RATE / self.fps))
        start, stop, half = edge(cut), edge(cut + removed), int(fade_sec * rs.SOUND_RATE / 2)
        ramp = np.sin(np.linspace(0, np.pi / 2, 2 * half)).astype(np.float32)
        before = source[:start + half].copy()
        before[-2 * half:] *= ramp[::-1]
        after = source[stop - half:edge(total)].copy()
        after[:2 * half] *= ramp
        return np.concatenate([before[:-2 * half], before[-2 * half:] + after[:2 * half], after[2 * half:]])

    def test_a_crossfaded_sound_join_is_found(self):
        frames, _ = self.footage([90])
        sound = self.crossfaded(90, 24, 0.04, seed=1)
        _, jumps, _ = self.measure(frames, sound)
        self.assertEqual([jump['time_sec'] for jump in jumps], [3.0])
        self.assertGreaterEqual(jumps[0]['sound_crossfade'], rs.SPLICE_FADE_RATIO)
        # The instant-splice tests alone miss this join.
        with patch.object(rs, 'SPLICE_FADE_RATIO', float('inf')):
            self.assertEqual(self.measure(frames, sound)[1], [])
        # The same voice running on unbroken at that moment is not a cut.
        unbroken = voiced_sound(len(sound) / rs.SOUND_RATE + 1, 1)[:len(sound)]
        self.assertEqual(self.measure(frames, unbroken)[1], [])

    def test_the_sound_delay_is_found_from_all_changes(self):
        frames, sound = self.footage([60, 120, 180, 240, 300], seconds=12, delay_sec=0.02)
        _, jumps, note = self.measure(frames, sound)
        self.assertAlmostEqual(note['sound_delay_sec'], 0.02, delta=0.006)
        self.assertEqual([jump['time_sec'] for jump in jumps], [2.0, 4.0, 6.0, 8.0, 10.0])
        # Without enough changes the delay is not estimated, and a delayed splice is missed rather than guessed.
        self.assertEqual(rs.sound_delay(sound, rs.SOUND_RATE, [2.0])[0], 0.0)


class RepeatedFramesAndChanceTests(unittest.TestCase):
    """C26: low frame-rate footage in a faster file, and sound that meets picture changes by chance."""

    fps = 30
    measure = SoundSplicedJumpTests.measure

    def test_low_frame_rate_footage_in_a_faster_file_is_not_a_run_of_jump_cuts(self):
        back = scene(5)
        # 10 fps pictures, each shown for three frames of a 30 fps file; the sound runs on unbroken.
        pictures = [breathing_subject(back, 0.6 * index, index) for index in range(120)]
        frames = [pictures[index // 3] for index in range(360)]
        sound = voiced_sound(13, 3)[:12 * rs.SOUND_RATE]
        result, jumps, _ = self.measure(frames, sound)
        self.assertEqual(result['weak_changes'], [])
        self.assertEqual(jumps, [])
        # The old comparison with the frames right next to a change took every picture change.
        with patch.object(rs, 'WEAK_REPEAT_SHARE', 0.0):
            self.assertGreater(len(self.measure(frames, sound)[0]['weak_changes']), 100)
        # A jump cut in such footage (12 pictures cut out, picture and sound together) is still found.
        kept = list(range(60)) + list(range(72, 132))
        source = voiced_sound(14, 4)
        edge = lambda picture: int(round(picture * 3 * rs.SOUND_RATE / self.fps))
        pictures = [breathing_subject(back, 0.6 * index, index) for index in range(132)]
        frames = [pictures[kept[index // 3]] for index in range(360)]
        cut_sound = np.concatenate([source[edge(picture):edge(picture + 1)] for picture in kept])
        _, jumps, _ = self.measure(frames, cut_sound)
        self.assertEqual([jump['time_sec'] for jump in jumps], [6.0])

    def test_changes_that_meet_the_sound_no_more_than_by_chance_are_not_cuts(self):
        sound = voiced_sound(30, 5)
        # Forty weak picture changes spread over unbroken speech: some meet a sound change by chance.
        weak = [(frame, 3.0, [10]) for frame in range(45, 870, 20)]
        with patch.object(rs, 'SPLICE_CHANCE_SPREAD', -100.0):
            chance_passes = rs.sound_spliced_jumps(weak, sound, rs.SOUND_RATE, self.fps)[0]
        self.assertGreater(len(chance_passes), 0)
        jumps, note = rs.sound_spliced_jumps(weak, sound, rs.SOUND_RATE, self.fps)
        self.assertEqual(jumps, [])
        self.assertEqual(note['skipped'], 'not_above_chance')
        self.assertGreaterEqual(note['chance_check']['boundaries'], 40)     # away from the 41 changes
        self.assertFalse(note['chance_check']['delay_lined_up'])
        share, tested = rs.chance_pass_rate(sound, rs.SOUND_RATE, self.fps, [])
        self.assertTrue(0 < share < 1 and tested > 100)


class SoundSplicedWorkerTests(unittest.TestCase):
    @unittest.skipUnless(__import__('shutil').which('ffmpeg'), 'FFmpeg needed')
    def test_worker_adds_sound_spliced_jump_cuts_from_a_real_file(self):
        from backend import reference_style_worker as worker
        frames, sound = SoundSplicedJumpTests().footage([60, 120, 180, 240, 300], seconds=12)
        with tempfile.TemporaryDirectory() as folder:
            wav, video = Path(folder) / 'sound.wav', Path(folder) / 'video.mp4'
            import wave
            with wave.open(str(wav), 'wb') as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(rs.SOUND_RATE)
                handle.writeframes((np.clip(sound, -1, 1) * 32767).astype('<i2').tobytes())
            encode = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '160x90',
                                       '-r', '30', '-i', '-', '-i', str(wav), '-c:v', 'libx264', '-crf', '18',
                                       '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k', '-shortest', str(video)],
                                      stdin=subprocess.PIPE)
            encode.communicate(b''.join(frame.tobytes() for frame in frames))
            self.assertEqual(encode.returncode, 0)
            keys = worker.keyframes('ffmpeg', video, 30.0)
            self.assertEqual(keys[0], 0)
            with patch.object(worker, 'progress', lambda message: None):
                result = worker.analyze({'ffmpeg': 'ffmpeg', 'video': str(video), 'width': 160, 'height': 90,
                                         'frame_rate': 30.0, 'duration_sec': len(frames) / 30, 'has_audio': True,
                                         'ocr': {'enabled': False}, 'sound': {'enabled': False}})
        spliced = [event['time_sec'] for event in result['cuts']['events'] if event.get('basis') == 'sound_splice']
        self.assertGreaterEqual(len(spliced), 4)                       # AAC smears the splice a little
        self.assertTrue(all(any(abs(time - cut) <= 0.04 for cut in (2, 4, 6, 8, 10)) for time in spliced))
        self.assertEqual(result['sound_splices']['found'], len(spliced))
        self.assertEqual(result['cuts']['kinds'].get('jump'), len(spliced))


class ReadingTests(unittest.TestCase):
    def test_boxes_decoding_lines_and_blocks(self):
        mask = np.zeros((20, 40), bool)
        mask[2:6, 2:10] = True
        mask[6:8, 10:12] = True      # touches diagonally: one component
        mask[12:16, 20:30] = True
        self.assertEqual(sorted(rs.components(mask)), [(2, 2, 12, 8), (20, 12, 30, 16)])
        probability = np.zeros((32, 64), np.float32)
        probability[10:16, 8:40] = 0.9
        box = rs.text_boxes(probability, 2.0, 2.0)[0]
        self.assertLess(box[0], 16)
        self.assertGreater(box[2], 80)
        characters = ['blank', '가', '나', ' ']
        steps = np.zeros((8, 4), np.float32)
        for step, index in enumerate([1, 1, 0, 1, 0, 2, 2, 0]):
            steps[step, index] = 0.9
        decoded = rs.ctc_decode(steps, characters, left=100, width=80, input_width=320)
        self.assertEqual(decoded['text'], '가가나')
        self.assertLess(decoded['chars'][0]['x'], decoded['chars'][2]['x'])
        pieces = [{'box': [100, 900, 300, 960], 'text': '이건', 'score': .9, 'chars': []},
                  {'box': [320, 902, 420, 958], 'text': '진짜', 'score': .95, 'chars': []},
                  {'box': [100, 965, 400, 1020], 'text': '둘째 줄', 'score': .9, 'chars': []},
                  {'box': [800, 50, 900, 90], 'text': '로고', 'score': .9, 'chars': []}]
        blocks = rs.text_blocks(rs.text_lines(pieces))
        self.assertEqual(sorted(block['text'] for block in blocks), ['로고', '이건 진짜\n둘째 줄'])

    def test_caption_tracking_and_timing(self):
        tracker = rs.CaptionTracker(0.5)
        caption = {'box': [100, 900, 500, 960], 'text': '안녕하세요', 'score': .9, 'lines': []}
        other = {'box': [100, 900, 500, 960], 'text': '다음 자막', 'score': .9, 'lines': []}
        for time_sec, blocks in ((0.0, []), (0.5, [caption]), (1.0, [caption]), (1.5, []), (2.0, [caption]),
                                 (2.5, [other]), (3.0, [other]), (3.5, [])):
            tracker.add(time_sec, blocks)
        tracks = tracker.finish()
        self.assertEqual([(track['text'], track['start_sec'], track['end_sec']) for track in tracks],
                         [('안녕하세요', 0.25, 2.25), ('다음 자막', 2.25, 3.25)])
        # Change in the caption's region: the previous caption leaving at 0.30 s and this one appearing at 0.40 s.
        values = np.zeros(120)
        values[9], values[12] = 8.0, 9.0
        track = {'first_sec': 0.5, 'last_sec': 1.0, 'start_sec': 0.25, 'end_sec': 1.25}
        values[36] = 7.0
        rs.refine_caption_times([track], [values], 30, 0.5)
        self.assertEqual((track['start_sec'], track['end_sec']), (0.4, 1.2))


def draw_caption(background, letters, *, fill, border, outline=3, box=False, emphasis=None):
    """Bars standing in for letters: a fill with an outline (or a box behind), some in another color."""
    image = background.copy()
    if box:
        image[20:60, 10:290] = border
    chars = []
    for index in range(letters):
        x0 = 20 + index * 26
        color = emphasis[1] if emphasis and index in emphasis[0] else fill
        if not box:
            image[25 - outline:55 + outline, x0 - outline:x0 + 6 + outline] = border
            image[25 - outline:31 + outline, x0 - outline:x0 + 20 + outline] = border
        image[25:55, x0:x0 + 6] = color
        image[25:31, x0:x0 + 20] = color
        chars.append({'char': '가', 'x': x0 + 10})
    return image, [{'box': [12, 18, 20 + letters * 26, 62], 'chars': chars}]


class LookTests(unittest.TestCase):
    def setUp(self):
        random = np.random.RandomState(5)
        self.background = np.clip(np.kron(random.randint(40, 200, (8, 30, 3)), np.ones((10, 10, 1))), 0, 255).astype(np.uint8)

    def test_outline_box_plain_and_emphasis(self):
        image, lines = draw_caption(self.background, 10, fill=(255, 255, 255), border=(0, 0, 0), outline=3,
                                    emphasis=({3, 4}, (255, 255, 0)))
        look = rs.caption_look(image, lines, 1080)
        self.assertEqual((look['kind'], look['fill_color'], look['outline_color']), ('outline', '#FFFFFF', '#000000'))
        self.assertIn(look['outline_px'], (2, 3, 4))
        self.assertEqual(look['glyph_height_px'], 30)
        self.assertEqual([word['color'] for word in look['emphasis']], ['#FFFF00'])
        self.assertEqual(len(look['emphasis'][0]['text']), 2)
        image, lines = draw_caption(self.background, 10, fill=(0, 0, 0), border=(255, 255, 255), box=True)
        look = rs.caption_look(image, lines, 1080)
        self.assertEqual((look['kind'], look['fill_color'], look['box_color']), ('box', '#000000', '#FFFFFF'))
        plain = self.background.copy()
        plain[:, :] = (120, 120, 120)
        image, lines = draw_caption(plain, 10, fill=(255, 255, 255), border=(120, 120, 120), outline=0)
        self.assertEqual(rs.caption_look(image, lines, 1080)['kind'], 'plain')


class SoundTests(unittest.TestCase):
    def test_effects_stand_above_the_surrounding_loudness(self):
        random = np.random.RandomState(7)
        samples = (random.randn(rs.SOUND_RATE * 12) * 0.02).astype(np.float32)
        # Speech-like bursts at the bed's own loudness and two clearly louder effects.
        for start in np.arange(0.3, 11.5, 0.45):
            index = int(start * rs.SOUND_RATE)
            samples[index:index + 2400] += (random.randn(2400) * 0.05).astype(np.float32)
        for start in (3.0, 8.0):
            index = int(start * rs.SOUND_RATE)
            tone = np.sin(2 * np.pi * 1500 * np.arange(4800) / rs.SOUND_RATE) * np.exp(-np.arange(4800) / 1500)
            samples[index:index + 4800] += (0.6 * tone).astype(np.float32)
        flux, level = rs.onset_strength(samples)
        candidates = rs.effect_candidates(rs.find_onsets(flux, level))
        self.assertEqual(len(candidates), 2)
        for candidate, expected in zip(candidates, (3.0, 8.0)):
            self.assertLessEqual(abs(candidate['time_sec'] - expected), 0.1)
        effects = rs.sound_effects(candidates, [[{'key': 'ding', 'score': 5}], None], [], [3.05], [8.1])
        self.assertEqual([(e['kind'], e['at_cut'], e['at_caption']) for e in effects],
                         [('ding', True, False), ('unknown', False, True)])
        summary = rs.effect_summary(effects, 60)
        self.assertEqual((summary['count'], summary['at_cut_share'], summary['kinds']['띠링(종·알림)']), (2, 0.5, 1))


class SummaryTests(unittest.TestCase):
    def test_captions_speech_and_pauses(self):
        transcript = [{'start_sec': 0.0, 'end_sec': 3.0, 'text': '안녕하세요 반갑습니다', 'words': [
            {'start_sec': 0.5, 'end_sec': 1.2, 'text': '안녕하세요'}, {'start_sec': 1.4, 'end_sec': 2.0, 'text': '반갑습니다'}]}]
        look = {'kind': 'outline', 'fill_color': '#FEFEFE', 'outline_color': '#010101', 'outline_px': 3,
                'glyph_height_ratio': 0.04, 'emphasis': [{'text': '반갑', 'color': '#FFFF02'}]}
        tracks = [{'start_sec': 0.6, 'end_sec': 2.2, 'text': '안녕하세요 반갑습니다', 'box': [400, 960, 1500, 1020], 'look': look},
                  {'start_sec': 5.0, 'end_sec': 6.0, 'text': '헉!', 'box': [900, 60, 1000, 120], 'look': None},
                  {'start_sec': 0.0, 'end_sec': 60.0, 'text': '채널 로고', 'box': [1700, 10, 1900, 50], 'look': None}]
        summary = rs.caption_summary(tracks, 60, 1920, 1080, transcript)
        said = summary['speech_captions']
        self.assertEqual((said['count'], said['band'], said['look']['fill_color'], said['emphasis']['colors']),
                         (1, 'bottom', '#FFFFFF', {'#FFFF00': 1}))
        self.assertEqual(said['start_after_speech_sec']['median'], 0.1)
        self.assertEqual(summary['other_captions']['band'], 'top')
        self.assertEqual(summary['fixed_text'][0]['text'], '채널 로고')
        speech = rs.speech_summary(transcript, [1.3, 1.0])
        self.assertEqual((speech['pause_sec']['median'], speech['cuts_inside_words_share']), (0.2, 0.5))


WORKER = '''import json, sys
from pathlib import Path
args = sys.argv
request = json.loads(Path(args[args.index('--request') + 1]).read_text(encoding='utf-8'))
Path(args[args.index('--progress') + 1]).write_text('자막 읽는 중 50%', encoding='utf-8')
result = {'version': 1, 'video': {'duration_sec': request['duration_sec'], 'width': request['width'], 'height': request['height']},
          'cuts': {'shots': 3, 'cuts_per_minute': 12.0, 'shot_length_sec': {'median': 4.0}, 'kinds': {'hard': 2},
                   'per_minute': {'hard': 12.0}, 'punch_in_zoom': None, 'events': [], 'gradual': [], 'flashes': []},
          'captions': {'speech_captions': None, 'other_captions': {'count': 1}, 'fixed_text': [], 'events': [],
                       'transcript_available': False},
          'speech': None, 'sound_effects': {'count': 0, 'events': [], 'sudden_sounds': 2},
          'limitations': ['측정 한계'], 'timings': {'total_sec': 1.0},
          'seen': {'ocr': request['ocr'], 'sound': request['sound'], 'has_audio': request['has_audio']}}
Path(args[args.index('--output') + 1]).write_text(json.dumps(result), encoding='utf-8')
'''


class JobTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        self.video = root / 'finished.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=gray:s=320x180:r=10:d=1',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest', '-c:v', 'libx264',
                        '-c:a', 'aac', str(self.video)], check=True)
        (root / 'worker.py').write_text(WORKER, encoding='utf-8')
        (root / 'models').mkdir()
        (root / 'settings.json').write_text(json.dumps({'python_executable': sys.executable,
                                                        'model_download_directory': str(root / 'models')}), encoding='utf-8')

    def tearDown(self):
        self.folder.cleanup()

    def wait(self, manager, job_id):
        for _ in range(200):
            job = next(job for job in manager.list() if job['job_id'] == job_id)
            if job['status'] not in ('QUEUED', 'RUNNING'):
                return job
            time.sleep(0.05)
        self.fail('job did not finish')

    def test_measure_review_and_save_into_styles(self):
        from backend.environment import SettingsStore
        from backend import reference_style_jobs as jobs
        root = Path(self.folder.name)
        database = Database(root / 'a.db')
        manager = jobs.ReferenceStyleManager(database, SettingsStore(root / 'settings.json'))
        try:
            with self.assertRaises(ValueError):
                manager.start('https://www.youtube.com/playlist?list=x')
            with self.assertRaises(ValueError):
                manager.start(str(self.video), {'caption_sample_fps': 9})
            with patch.object(jobs, 'WORKER', root / 'worker.py'):
                job_id = manager.start(str(self.video), {'allow_text_model_download': True, 'use_sound_model': False})['job_id']
                job = self.wait(manager, job_id)
            self.assertEqual(job['status'], 'REVIEW_PENDING', job['error'])
            result = job['result']
            self.assertEqual(result['source'], {'kind': 'local', 'value': 'finished.mp4'})
            self.assertEqual((result['seen']['ocr']['allow_download'], result['seen']['sound']['enabled'],
                              result['seen']['has_audio']), (True, False, True))
            self.assertEqual(result['video']['width'], 320)
            with self.assertRaises(ValueError):
                manager.approve(job_id, {'name': '○○님'}, ['cuts'])
            style = manager.approve(job_id, {'name': '○○님', 'category': '마크 상황극'}, ['cuts', 'captions'])
            entry = style['reference_learning'][0]
            self.assertEqual(sorted(entry['parts']), ['captions', 'cuts'])
            self.assertNotIn('events', entry['parts']['cuts'])
            self.assertEqual(entry['parts']['cuts']['cuts_per_minute'], 12.0)
            self.assertIn('마크 상황극', [item['name'] for item in database.content_categories()])
            with self.assertRaises(ValueError):
                manager.approve(job_id, {'style_id': style['style_id']}, ['cuts'])
            with patch.object(jobs, 'WORKER', root / 'worker.py'):
                second = manager.start(str(self.video))['job_id']
                self.wait(manager, second)
            again = manager.approve(second, {'style_id': style['style_id']}, ['sound_effects'])
            self.assertEqual(len(again['reference_learning']), 2)
            self.assertEqual(len(list_styles(database)), 1)
            self.assertEqual(manager.remove(job_id), {'deleted': True, 'job_id': job_id})
            self.assertFalse(any(path.name == 'downloads' for path in root.rglob('downloads')))
        finally:
            manager.shutdown()

    def test_api_routes(self):
        from backend.server import create_runtime, create_server
        root = Path(self.folder.name)
        runtime = create_runtime({'AICUT_DB': str(root / 'b.db'), 'AICUT_API_KEY': 'k',
                                  'AICUT_SETTINGS_FILE': str(root / 'settings.json')})
        server = create_server('127.0.0.1', 0, runtime)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        def call(path, body=None):
            request = Request(f'http://127.0.0.1:{server.server_port}/api{path}', method='GET' if body is None else 'POST',
                              data=json.dumps(body).encode() if body is not None else None,
                              headers={'Content-Type': 'application/json', 'Authorization': 'Bearer k'})
            try:
                with urlopen(request) as response:
                    return json.load(response)
            except HTTPError as error:
                return {'status': error.code, **json.load(error)}
        try:
            self.assertEqual(call('/learning/reference-video'), [])
            self.assertEqual(call('/learning/reference-video', {'video': 'ftp://x'})['status'], 400)
            from backend import reference_style_jobs as jobs
            with patch.object(jobs, 'WORKER', root / 'worker.py'):
                job_id = call('/learning/reference-video', {'video': str(self.video), 'options': {}})['job_id']
                self.wait(runtime.reference_style, job_id)
            style = call(f'/learning/reference-video/{job_id}/approve',
                         {'target': {'name': '△△님', 'category': '게임'}, 'parts': ['cuts']})
            self.assertEqual(style['category'], '게임')
            self.assertEqual(call('/learning/reference-video')[0]['status'], 'APPROVED')
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
