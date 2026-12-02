"""Captions typed in letter by letter: measured in finished videos and reproduced in new edits."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend import reference_learning as rl
from backend import reference_style as rs
from backend.subtitles import AssStyle, SubtitleError, typed_text, write_ass_subtitles
from tests.test_caption_entrance import FPS, background, caption_art, clip, compose

LETTERS = (15, 15, 15, 15, 15, 15)


def typing_clip(frames_in=12):
    """15 frames before, the caption typed in over ``frames_in`` frames (one more letter every two frames
    for 12), then 35 settled frames."""
    art, mask = caption_art(widths=LETTERS)
    frames, index = [], 0
    for _ in range(15):
        frames.append(background(index))
        index += 1
    for step in range(frames_in):
        shown = int((step + 1) * len(LETTERS) / (frames_in + 1)) + 1          # 1 .. 6 letters
        right = 4 + sum(width + 4 for width in LETTERS[:shown])
        partial = mask.copy()
        partial[:, right:] = False
        frames.append(compose(background(index), art, partial))
        index += 1
    for _ in range(35):
        frames.append(compose(background(index), art, mask))
        index += 1
    return frames


def measure(frames, box=(60, 78, 180, 102)):
    """What the worker does with one caption region's frames, with the typing profile."""
    edges = [rs.edge_map(frame) for frame in frames]
    settled = np.median(np.stack(edges[-8:]), axis=0)
    pad = 4
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    template = settled[y0:y1, x0:x1]
    centre = ((x0 + x1) / 2, (y0 + y1) / 2)
    rows = [rs.match_entrance(edge, template, centre, 2 * (box[3] - box[1])) for edge in edges]
    reveals = [rs.reveal_profile(edge, template, centre) for edge in edges]
    return rs.classify_entrance(rows, FPS, box[3] - box[1], reveals)


class MeasureTests(unittest.TestCase):
    def test_typing_is_told_apart_and_its_speed_measured(self):
        typed = measure(typing_clip(12))
        self.assertEqual(typed['kind'], 'typing')
        # The whole caption takes about 13 frames (12 typed + the settled one) at 30 fps.
        self.assertAlmostEqual(typed['duration_sec'], 13 / FPS, delta=3 / FPS)
        self.assertAlmostEqual(typed['reveal_per_sec'], FPS / 13, delta=0.6)

    def test_other_entrances_are_not_taken_for_typing(self):
        for kind, frames_in in (('pop', 6), ('slide_up', 6), ('fade', 9), ('none', 6)):
            self.assertEqual(measure(clip(kind, frames_in))['kind'], kind, msg=kind)
        self.assertEqual(measure(clip('none', previous=True))['kind'], 'none')

    def test_a_run_cut_off_by_the_window_still_gives_the_speed(self):
        frames = typing_clip(12)
        typed = measure(frames[15 + 5:])        # the window starts after five typed frames
        self.assertEqual(typed['kind'], 'typing')
        self.assertAlmostEqual(typed['reveal_per_sec'], FPS / 13, delta=0.8)

    def test_summary_keeps_the_speed(self):
        summary = rs.entrance_summary([{'kind': 'typing', 'duration_sec': 0.4, 'reveal_per_sec': 2.5, 'chars_per_sec': 15},
                                       {'kind': 'typing', 'duration_sec': 0.6, 'reveal_per_sec': 1.7, 'chars_per_sec': 12}])
        self.assertEqual((summary['kind'], summary['chars_per_sec']), ('typing', 13.5))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg needed')
    def test_worker_turns_the_speed_into_letters_per_second(self):
        from backend import reference_style_worker as worker
        frames = typing_clip(12)
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / 'typing.mkv'
            raw = np.stack([np.clip(frame, 0, 255).astype(np.uint8) for frame in frames]).tobytes()
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '240x120', '-r', '30',
                            '-i', '-', '-c:v', 'ffv1', str(video)], input=raw, check=True)
            track = {'start_sec': 27 / FPS, 'end_sec': len(frames) / FPS, 'box': [60, 78, 180, 102], 'text': '안녕 하세요!'}
            worker.entrance_pass({'ffmpeg': 'ffmpeg', 'video': str(video), 'frame_rate': FPS}, [track], (240, 120))
        entrance = track['entrance']
        self.assertEqual(entrance['kind'], 'typing')
        # Six letters (spaces do not count) over about 13 frames.
        self.assertAlmostEqual(entrance['chars_per_sec'], 6 * FPS / 13, delta=4)


class RealFlowFixTests(unittest.TestCase):
    """What a measured hand-edited reference showed (2026-12-02): short typed reactions, a few corner captions
    next to many speech captions, texture read as letters, words speech recognition missed."""

    def test_a_two_letter_reaction_typed_in(self):
        art, mask = caption_art(widths=(40, 40))
        frames, index = [], 0
        for _ in range(15):
            frames.append(background(index)); index += 1
        half = mask.copy()
        half[:, 4 + 44:] = False
        for _ in range(3):                    # the first letter alone for three frames
            frames.append(compose(background(index), art, half)); index += 1
        for _ in range(35):
            frames.append(compose(background(index), art, mask)); index += 1
        typed = measure(frames, box=(60, 78, 148, 102))
        self.assertEqual(typed['kind'], 'typing')
        # A whole caption that comes in at once is still no effect.
        self.assertEqual(measure(clip('none'))['kind'], 'none')

    def test_entrances_are_measured_in_every_region(self):
        from backend.reference_style_worker import _entrance_choice
        bottom = [{'start_sec': float(i), 'end_sec': i + 1.5, 'box': [400, 600, 880, 660]} for i in range(100)]
        corner = [{'start_sec': i * 20 + 0.5, 'end_sec': i * 20 + 2.0, 'box': [1100, 40, 1240, 100]} for i in range(6)]
        chosen = _entrance_choice(bottom + corner, 1280, 720, limit=24)
        self.assertEqual(len(chosen), 24)
        self.assertEqual(sum(1 for track in chosen if track['box'][1] < 200), 6)     # every corner caption
        self.assertEqual(chosen, sorted(chosen, key=lambda track: track['start_sec']))

    def test_reads_never_seen_with_confidence_are_left_out(self):
        from backend.reference_style_worker import confident_tracks
        kept, dropped = confident_tracks([{'text': '2K', 'score': 0.56}, {'text': '헉!', 'score': 0.99},
                                          {'text': '굿', 'score': 0.54}, {'text': '대박', 'score': 0.7}])
        self.assertEqual(([track['text'] for track in kept], dropped), (['헉!', '대박'], 2))

    def test_a_gap_with_speech_in_it_is_not_a_pause(self):
        step = 0.01
        level = np.full(2000, -60.0)
        for start, end in ((0.0, 1.0), (1.4, 2.4), (2.6, 9.0), (12.0, 13.0)):
            level[int(start / step):int(end / step)] = -20.0        # speech; 2.6-9.0 s is speech nobody transcribed
        words = [{'start_sec': 0.0, 'end_sec': 1.0, 'word': '하나'}, {'start_sec': 1.4, 'end_sec': 2.4, 'word': '둘'},
                 {'start_sec': 9.5, 'end_sec': 10.0, 'word': '셋'}, {'start_sec': 12.0, 'end_sec': 13.0, 'word': '넷'}]
        level[int(9.5 / step):int(10.0 / step)] = -20.0
        summary = rs.speech_summary([{'start_sec': 0.0, 'end_sec': 13.0, 'text': '하나 둘 셋 넷', 'words': words}], [],
                                    level, step)
        # 1.0-1.4 and 10.0-12.0 are quiet: pauses. 2.4-9.5 holds speech: a missed word, not a 7 s pause.
        self.assertEqual((summary['unheard_gaps'], summary['pause_sec']['median']), (1, 1.2))
        self.assertNotIn('unheard_gaps', rs.speech_summary([{'start_sec': 0.0, 'end_sec': 13.0, 'text': 'x', 'words': words}], []))


class LearnTests(unittest.TestCase):
    def style(self, entrance):
        return {'name': 's', 'category': 'c', 'reference_learning': [{'video': {'height': 1080}, 'parts': {'captions': {
            'speech_captions': {'band': 'bottom', 'bottom_margin': 0.08, 'glyph_height_ratio': 0.04,
                                'characters': {'median': 12, 'p90': 18}, 'emphasis': {'share': 0},
                                'look': {'kind': 'outline', 'fill_color': '#FFFFFF', 'outline_color': '#000000', 'outline_px': 4},
                                'entrance': entrance}}}}]}

    def test_learned_typing_becomes_the_subtitle_animation(self):
        style = self.style({'kind': 'typing', 'share': 0.8, 'measured': 10, 'duration_sec': 0.5, 'chars_per_sec': 14.2})
        subtitle = rl.apply(style)['subtitle_style']
        self.assertEqual((subtitle['animation'], subtitle['typing_cps']), ('typing', 14.2))
        self.assertEqual(AssStyle.from_dict(subtitle).typing_cps, 14.2)
        self.assertIn('자막 등장: 한 글자씩 나타나며(타자) 초당 14.2자 (다음 편집의 자막에 씀).', rl.describe(style))
        # Without a measured speed nothing is made.
        unknown = self.style({'kind': 'typing', 'share': 0.8, 'measured': 10, 'duration_sec': 0.5})
        self.assertNotIn('animation', rl.apply(unknown)['subtitle_style'])
        self.assertTrue(any('만들 수 없어' in line for line in rl.describe(unknown)))
        # Very fast or slow typing is kept within 3-40 letters a second.
        fast = rl.apply(self.style({'kind': 'typing', 'share': 1.0, 'measured': 3, 'chars_per_sec': 90}))['subtitle_style']
        self.assertEqual(fast['typing_cps'], 40.0)

    def test_style_checks(self):
        base = {'font_name': 'A', 'font_size': 50, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000', 'margin_v': 40}
        with self.assertRaises(SubtitleError):
            AssStyle.from_dict({**base, 'animation': 'typing'})
        with self.assertRaises(SubtitleError):
            AssStyle.from_dict({**base, 'animation': 'typing', 'typing_cps': 99})
        self.assertEqual(AssStyle.from_dict({**base, 'animation': 'typing', 'typing_cps': 12}).animation_ms, 0)


class RenderTests(unittest.TestCase):
    def test_letters_appear_one_by_one(self):
        self.assertEqual(typed_text('가 나!', 0, 10, 2000),
                         r'{\alpha&HFF&\t(0,1,\alpha&H00&)}가 {\alpha&HFF&\t(100,101,\alpha&H00&)}나'
                         r'{\alpha&HFF&\t(200,201,\alpha&H00&)}!')
        # Letters shown before stay; override blocks, line breaks and a hidden rest are left alone.
        self.assertEqual(typed_text(r'가{\c&H00FFFF&}나\N다{\alpha&HFF&}라마', 1, 10, 2000),
                         r'가{\c&H00FFFF&}{\alpha&HFF&\t(0,1,\alpha&H00&)}나\N{\alpha&HFF&\t(100,101,\alpha&H00&)}다'
                         r'{\alpha&HFF&}라마')
        # Too slow for the time on screen: everything is shown by 70% of it.
        self.assertIn(r'\t(280,281,', typed_text('가나다', 0, 2, 600))
        self.assertEqual(typed_text('가', 1, 10, 1000), '가')

    def test_typed_speech_and_screen_captions_in_the_subtitle_file(self):
        style = {'font_name': 'Malgun Gothic', 'font_size': 60, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
                 'margin_v': 80, 'animation': 'typing', 'typing_cps': 10}
        # One growing phrase: '안녕' then '안녕 하세요'.
        cues = [{'start_sec': 0.0, 'end_sec': 1.0, 'text': '안녕', 'layout_text': '안녕 하세요', 'cut_start_sec': 0.0},
                {'start_sec': 1.0, 'end_sec': 2.0, 'text': '안녕 하세요', 'layout_text': '안녕 하세요', 'cut_start_sec': 0.0}]
        screen = {'style': {**style, 'alignment': 9, 'margin_v': 40}, 'cues': [{'start_sec': 0.5, 'end_sec': 1.5, 'text': '헉!'}]}
        with tempfile.TemporaryDirectory() as folder:
            path = write_ass_subtitles(cues, style, Path(folder) / 'a.ass', 3.0, 1920, 1080, screen_captions=screen)
            lines = [line for line in Path(path).read_text(encoding='utf-8-sig').splitlines() if line.startswith('Dialogue:')]
        speech = [line for line in lines if ',Default,' in line]
        self.assertIn(r'{\alpha&HFF&\t(0,1,\alpha&H00&)}안{\alpha&HFF&\t(100,101,\alpha&H00&)}녕', speech[0])
        self.assertIn(r'{\alpha&HFF&}', speech[0])                      # the rest of the phrase stays hidden
        # The second event shows '안녕' at once and types only '하세요'.
        self.assertTrue(speech[1].endswith(r',안녕 {\alpha&HFF&\t(0,1,\alpha&H00&)}하{\alpha&HFF&\t(100,101,\alpha&H00&)}세'
                                           r'{\alpha&HFF&\t(200,201,\alpha&H00&)}요'), speech[1])
        on_screen = [line for line in lines if ',Screen,' in line]
        self.assertTrue(on_screen[0].endswith(r'{\alpha&HFF&\t(0,1,\alpha&H00&)}헉{\alpha&HFF&\t(100,101,\alpha&H00&)}!'),
                        on_screen[0])


if __name__ == '__main__':
    unittest.main()
