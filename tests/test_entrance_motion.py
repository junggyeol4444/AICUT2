"""Caption entrances the app could not draw before (2026-12-14): from above, turned, shaking.

Each one is drawn (backend/subtitles.py), measured in a finished video (backend/reference_style.py) and
reused for the next edit (backend/reference_learning.py)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend import reference_learning as rl
from backend import reference_style as rs
from backend.subtitles import AssStyle, SubtitleError, shake_offset, shake_pieces, write_ass_subtitles
from tests.test_caption_entrance import FPS, background, caption_art, compose, measure

BASE = {'font_name': 'DejaVu Sans', 'font_size': 60, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
        'margin_v': 80, 'position_x': 960, 'position_y': 1000}


def dialogue(cues, style, screen=None):
    with tempfile.TemporaryDirectory() as folder:
        path = write_ass_subtitles(cues, style, Path(folder) / 'a.ass', 5.0, 1920, 1080, screen_captions=screen)
        return [line for line in Path(path).read_text(encoding='utf-8-sig').splitlines() if line.startswith('Dialogue:')]


def ticks(stamp):
    hours, minutes, seconds = stamp.split(':')
    return round((int(hours) * 3600 + int(minutes) * 60 + float(seconds)) * 100)


class DrawTests(unittest.TestCase):
    def test_each_new_entrance_needs_what_it_moves_with(self):
        plain = {key: value for key, value in BASE.items() if not key.startswith('position')}
        for broken in ({**plain, 'animation': 'slide_down', 'animation_ms': 300, 'slide_px': 40},
                       {**BASE, 'animation': 'rotate', 'animation_ms': 300},
                       {**plain, 'animation': 'rotate', 'animation_ms': 300, 'rotate_degrees': 20},
                       {**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_px': 10},
                       {**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_hz': 5},
                       {**BASE, 'animation': 'rotate', 'animation_ms': 0, 'rotate_degrees': 20},
                       {**BASE, 'animation': 'rotate', 'animation_ms': 300, 'rotate_degrees': 400},
                       {**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_px': 10, 'shake_hz': 50},
                       {**BASE, 'animation': 'spin'}):
            with self.assertRaises(SubtitleError, msg=broken):
                AssStyle.from_dict(broken)
        style = AssStyle.from_dict({**BASE, 'animation': 'shake', 'animation_ms': 400, 'shake_px': 12, 'shake_hz': 5})
        self.assertEqual((style.shake_px, style.shake_hz), (12.0, 5.0))

    def test_from_above_and_turned(self):
        cue = [{'start_sec': 1.0, 'end_sec': 3.0, 'text': 'HELLO', 'layout_text': 'HELLO', 'cut_start_sec': 0.0}]
        down = dialogue(cue, {**BASE, 'animation': 'slide_down', 'animation_ms': 300, 'slide_px': 40})
        self.assertEqual(len(down), 1)
        self.assertIn(r'{\move(960,960,960,1000,0,300)}HELLO', down[0])
        turned = dialogue(cue, {**BASE, 'animation': 'rotate', 'animation_ms': 300, 'rotate_degrees': 25})
        # Turned about the middle of the letters: a bottom-aligned line's anchor is the bottom of its letters.
        self.assertIn(r'{\pos(960,1000)}{\org(960,970)\frz25\t(0,300,\frz0)}HELLO', turned[0])

    def test_a_growing_phrase_carries_on_the_turn(self):
        cues = [{'start_sec': 1.0, 'end_sec': 1.1, 'text': 'HELLO', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0},
                {'start_sec': 1.1, 'end_sec': 3.0, 'text': 'HELLO WORLD', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0}]
        lines = dialogue(cues, {**BASE, 'animation': 'rotate', 'animation_ms': 400, 'rotate_degrees': 20})
        self.assertIn(r'\frz20\t(0,400,\frz0)', lines[0])
        self.assertIn(r'\frz15\t(0,300,\frz0)', lines[1])         # a quarter of the turn already done

    def test_a_shake_is_a_run_of_straight_moves_then_holds(self):
        style = AssStyle.from_dict({**BASE, 'animation': 'shake', 'animation_ms': 500, 'shake_px': 20, 'shake_hz': 5})
        self.assertEqual(shake_offset(style, 0), 20)
        self.assertAlmostEqual(shake_offset(style, 100), -16)      # the first turning point, a fifth of the way
        self.assertEqual(shake_offset(style, 500), 0)
        pieces = shake_pieces(style, 0, 200)
        self.assertEqual([piece[0] for piece in pieces], [0, 10, 20, 30, 40, 50])
        self.assertEqual(pieces[-1], (50, 200, r'{\pos(960,1000)}'))
        self.assertEqual(pieces[0][2], r'{\move(980,1000,944,1000,0,100)}')
        for (_, last, _), (first, _, _) in zip(pieces, pieces[1:]):
            self.assertEqual(last, first)                          # no gap and no overlap between events
        # Picked up halfway through a swing, the move starts where the text is.
        later = shake_pieces(style, 150, 100)
        start, end = 960 + shake_offset(style, 150), 960 + shake_offset(style, 200)
        self.assertEqual(later[0], (0, 5, r'{\move(' + f'{start:.4g},1000,{end:.4g},1000,0,50' + ')}'))

    def test_shaking_speech_and_screen_captions_in_the_subtitle_file(self):
        style = {**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_px': 20, 'shake_hz': 5, 'fade_in_ms': 100}
        cues = [{'start_sec': 1.0, 'end_sec': 1.2, 'text': 'HELLO', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0},
                {'start_sec': 1.2, 'end_sec': 3.0, 'text': 'HELLO WORLD', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0}]
        screen = {'style': {**style, 'alignment': 8, 'position_y': 100}, 'cues': [{'start_sec': 2.0, 'end_sec': 3.0, 'text': 'WOW'}]}
        lines = dialogue(cues, style, screen)
        speech = [line for line in lines if ',Default,' in line]
        spans = [(ticks(line.split(',')[1]), ticks(line.split(',')[2])) for line in speech]
        self.assertEqual(spans[0][0], 100)
        self.assertEqual(spans[-1][1], 300)
        self.assertTrue(all(first[1] == second[0] for first, second in zip(spans, spans[1:])), spans)
        self.assertGreaterEqual(len(speech), 4)
        # The fade runs once over the whole phrase, through every piece.
        self.assertIn(r'\fade(255,', speech[0])
        self.assertTrue(speech[-1].endswith('HELLO WORLD') and r'{\pos(960,1000)}' in speech[-1], speech[-1])
        self.assertIn(r'{\move(980,1000,', speech[0])
        on_screen = [line for line in lines if ',Screen,' in line]
        self.assertGreaterEqual(len(on_screen), 3)
        self.assertTrue(on_screen[-1].endswith('WOW') and r'\pos(' in on_screen[-1])


# Letters of unequal width: evenly spaced equal letters look the same moved by one letter.
WIDTHS = (9, 21, 12, 7, 18, 25)
TALL = 160      # room for a turned caption above and below


def turned_clip(degrees, frames_in=8):
    art, mask = caption_art(widths=WIDTHS)
    frames, index = [], 0
    for _ in range(15):
        frames.append(background(index, TALL)); index += 1
    for step in range(frames_in):
        angle = degrees * (1 - step / frames_in)
        turned, turned_mask = rs.rotate_image(art, angle), rs.rotate_image(mask.astype(np.float32), angle) > 0.5
        frames.append(compose(background(index, TALL), turned, turned_mask)); index += 1
    for _ in range(35):
        frames.append(compose(background(index, TALL), art, mask)); index += 1
    return frames


def shaking_clip(offsets):
    art, mask = caption_art(widths=WIDTHS)
    frames, index = [], 0
    for _ in range(15):
        frames.append(background(index)); index += 1
    for offset in offsets:
        frames.append(compose(background(index), art, mask, centre=(120 + offset, 90))); index += 1
    for _ in range(35):
        frames.append(compose(background(index), art, mask)); index += 1
    return frames


class MeasureTests(unittest.TestCase):
    def test_rotate_image_turns_anticlockwise_on_screen(self):
        line = np.zeros((9, 41), np.float32)
        line[4, :] = 1
        turned = rs.rotate_image(line, 30)
        ys, xs = np.nonzero(turned > 0.5)
        slope = np.polyfit(xs, ys, 1)[0]
        self.assertAlmostEqual(slope, -np.tan(np.radians(30)), delta=0.05)   # the right end is higher

    def test_a_turn_back_to_level_is_measured(self):
        for degrees in (30, -20, 45):
            turned = measure(turned_clip(degrees), box=(56, 74, 184, 106))
            self.assertEqual(turned['kind'], 'rotate', msg=degrees)
            self.assertAlmostEqual(turned['start_degrees'], degrees, delta=3)
            self.assertAlmostEqual(turned['duration_sec'], 8 / FPS, delta=2 / FPS)

    def test_a_shake_is_measured(self):
        shook = measure(shaking_clip([12, -10, 8, -6, 4, -2]), box=(56, 74, 184, 106))
        self.assertEqual(shook['kind'], 'shake')
        self.assertAlmostEqual(shook['shake_ratio'] * 32, 12, delta=1)     # the measured box is 32 px high
        self.assertGreater(shook['shake_hz'], 8)

    def test_one_step_sideways_is_not_a_shake_and_old_ways_stay(self):
        self.assertNotEqual(measure(shaking_clip([6, 6, 6]), box=(56, 74, 184, 106))['kind'], 'shake')
        from tests.test_caption_entrance import clip
        for kind, frames_in in (('pop', 6), ('slide_up', 6), ('fade', 9), ('none', 6)):
            self.assertEqual(measure(clip(kind, frames_in))['kind'], kind, msg=kind)

    def test_summary_keeps_the_angle_and_the_shake(self):
        summary = rs.entrance_summary([{'kind': 'shake', 'duration_sec': 0.5, 'shake_ratio': 0.6, 'shake_hz': 6.0},
                                       {'kind': 'shake', 'duration_sec': 0.4, 'shake_ratio': 0.4, 'shake_hz': 4.0}])
        self.assertEqual((summary['shake_ratio'], summary['shake_hz']), (0.5, 5.0))
        turned = rs.entrance_summary([{'kind': 'rotate', 'duration_sec': 0.3, 'start_degrees': 20.0}])
        self.assertEqual(turned['start_degrees'], 20.0)


class ReuseTests(unittest.TestCase):
    def test_learned_entrances_become_settings_the_renderer_takes(self):
        position = (960.0, 994)
        down = rl.entrance_style({'kind': 'slide_down', 'duration_sec': 0.3, 'shift_frame_ratio': 0.05}, position)
        self.assertEqual((down['animation'], down['slide_px']), ('slide_down', 54.0))
        turned = rl.entrance_style({'kind': 'rotate', 'duration_sec': 0.3, 'start_degrees': -25.0}, position)
        self.assertEqual((turned['animation'], turned['rotate_degrees'], turned['animation_ms']), ('rotate', -25.0, 300))
        shook = rl.entrance_style({'kind': 'shake', 'duration_sec': 0.5, 'shake_frame_ratio': 0.01, 'shake_hz': 30}, position)
        self.assertEqual((shook['animation'], shook['shake_px'], shook['shake_hz']), ('shake', 19.2, 15.0))
        for style in (down, turned, shook):
            AssStyle.from_dict({**BASE, **style})
        # Without what it moves with, nothing is made.
        self.assertEqual(rl.entrance_style({'kind': 'rotate', 'duration_sec': 0.3}, position), {})
        self.assertEqual(rl.entrance_style({'kind': 'shake', 'duration_sec': 0.3, 'shake_hz': 5}, position), {})

    def test_described(self):
        style = {'name': 's', 'category': 'c', 'reference_learning': [{'video': {'height': 1080}, 'parts': {'captions': {
            'speech_captions': {'band': 'bottom', 'bottom_margin': 0.08, 'glyph_height_ratio': 0.04,
                                'characters': {'median': 12, 'p90': 18}, 'emphasis': {'share': 0},
                                'look': {'kind': 'outline', 'fill_color': '#FFFFFF', 'outline_color': '#000000', 'outline_px': 4},
                                'entrance': {'kind': 'shake', 'share': 1.0, 'measured': 4, 'duration_sec': 0.5,
                                             'shake_frame_ratio': 0.01, 'shake_hz': 6.0}}}}}]}
        lines = rl.describe(style)
        self.assertIn('자막 등장: 좌우로 흔들리다 멈추며(흔들림) 0.5초, 폭 화면 너비의 1%, 초당 6번 (다음 편집의 자막에 씀).', lines)
        self.assertEqual(rl.apply(style)['subtitle_style']['animation'], 'shake')


def _has_ass_filter():
    if not shutil.which('ffmpeg'):
        return False
    filters = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True).stdout
    return any(line.split()[1:2] == ['ass'] for line in filters.splitlines() if len(line.split()) > 1)


@unittest.skipUnless(_has_ass_filter(), 'FFmpeg with libass needed')
class RenderedRoundTripTests(unittest.TestCase):
    """Drawn by libass over a moving picture, measured as a reference video is, made again from what was
    learned and measured once more."""
    WIDTH, HEIGHT = 640, 360
    BOX = [193, 264, 448, 295]

    def measured(self, style):
        from backend import reference_style_worker as worker
        cues = [{'start_sec': 1.0, 'end_sec': 3.5, 'text': 'HELLO WORLD', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0}]
        random = np.random.RandomState(3)
        small = random.randint(30, 220, (self.HEIGHT // 8 + 2, self.WIDTH // 8 + 8)).astype(np.float32)
        picture = rs.resize(small, self.HEIGHT + 16, self.WIDTH + 64)
        raw = np.stack([np.clip(picture[8:8 + self.HEIGHT, index % 64:index % 64 + self.WIDTH], 0, 255).astype(np.uint8)
                        for index in range(120)]).tobytes()
        with tempfile.TemporaryDirectory() as folder:
            ass = write_ass_subtitles(cues, style, Path(folder) / 'a.ass', 4.0, self.WIDTH, self.HEIGHT)
            video = Path(folder) / 'out.mkv'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', f'{self.WIDTH}x{self.HEIGHT}',
                            '-r', '30', '-i', '-', '-vf', f'format=yuv420p,ass={Path(ass).name}', '-c:v', 'libx264',
                            '-crf', '20', str(video)], input=raw, check=True, cwd=folder)
            track = {'start_sec': 1.0, 'end_sec': 3.5, 'box': list(self.BOX), 'text': 'HELLO WORLD'}
            worker.entrance_pass({'ffmpeg': 'ffmpeg', 'video': str(video), 'frame_rate': 30.0}, [track],
                                 (self.WIDTH, self.HEIGHT))
        return track.get('entrance')

    def test_each_new_entrance_round_trips(self):
        base = {'font_name': 'DejaVu Sans', 'font_size': 120, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
                'margin_v': 120, 'outline': 9, 'position_x': 960, 'position_y': 900,
                'reference_width': 1920, 'reference_height': 1080}
        for drawn in ({'animation': 'slide_down', 'animation_ms': 300, 'slide_px': 120},
                      {'animation': 'rotate', 'animation_ms': 300, 'rotate_degrees': -25},
                      {'animation': 'shake', 'animation_ms': 500, 'shake_px': 60, 'shake_hz': 6}):
            first = self.measured({**base, **drawn})
            self.assertEqual(first['kind'], drawn['animation'], msg=(drawn, first))
            learned = rl.entrance_style(rs.entrance_summary([first]), (960, 900))
            self.assertEqual(learned['animation'], drawn['animation'])
            for key in ('slide_px', 'rotate_degrees', 'shake_px', 'shake_hz'):
                if key in drawn:
                    self.assertAlmostEqual(learned[key], drawn[key], delta=abs(drawn[key]) * 0.15 + 1, msg=(key, learned))
            self.assertAlmostEqual(learned['animation_ms'], drawn['animation_ms'], delta=70)
            again = self.measured({**base, **learned})
            self.assertEqual(again['kind'], first['kind'])


if __name__ == '__main__':
    unittest.main()
