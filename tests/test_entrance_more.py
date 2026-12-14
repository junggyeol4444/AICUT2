"""Caption entrances measured more widely (C24): turns of a few degrees and past 60 degrees, a shake up and
down, and a caption that grows while it turns; drawn, measured and made again."""

import unittest

import numpy as np

from backend import reference_learning as rl
from backend import reference_style as rs
from backend.subtitles import AssStyle, SubtitleError, scale_subtitle_style, shake_offset, shake_pieces
from tests.test_caption_entrance import FPS, background, caption_art, compose, measure
from tests.test_entrance_motion import BASE, RenderedRoundTripTests, WIDTHS, _has_ass_filter, dialogue, turned_clip

BOX = (56, 74, 184, 106)


class DrawTests(unittest.TestCase):
    def test_growing_while_turning_needs_its_size_and_angle(self):
        plain = {key: value for key, value in BASE.items() if not key.startswith('position')}
        for broken in ({**BASE, 'animation': 'pop_rotate', 'animation_ms': 300, 'pop_scale_percent': 50},
                       {**BASE, 'animation': 'pop_rotate', 'animation_ms': 300, 'rotate_degrees': 20},
                       {**plain, 'animation': 'pop_rotate', 'animation_ms': 300, 'pop_scale_percent': 50, 'rotate_degrees': 20},
                       {**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_px': 10, 'shake_hz': 5, 'shake_axis': 'z'}):
            with self.assertRaises(SubtitleError, msg=broken):
                AssStyle.from_dict(broken)
        self.assertEqual(AssStyle.from_dict({**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_px': 10,
                                             'shake_hz': 5}).shake_axis, 'x')

    def test_growing_while_turning_is_drawn_and_carried_on(self):
        cue = [{'start_sec': 1.0, 'end_sec': 3.0, 'text': 'HELLO', 'layout_text': 'HELLO', 'cut_start_sec': 0.0}]
        style = {**BASE, 'animation': 'pop_rotate', 'animation_ms': 400, 'pop_scale_percent': 50, 'rotate_degrees': 20}
        line = dialogue(cue, style)[0]
        self.assertIn(r'{\pos(960,1000)}{\org(960,970)\fscx50\fscy50\frz20\t(0,400,\fscx100\fscy100\frz0)}HELLO', line)
        cues = [{'start_sec': 1.0, 'end_sec': 1.1, 'text': 'HELLO', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0},
                {'start_sec': 1.1, 'end_sec': 3.0, 'text': 'HELLO WORLD', 'layout_text': 'HELLO WORLD', 'cut_start_sec': 0.0}]
        lines = dialogue(cues, style)
        # A quarter of the way: three quarters of the turn left and a quarter of the growth done.
        self.assertIn(r'\fscx62.5\fscy62.5\frz15\t(0,300,\fscx100\fscy100\frz0)', lines[1])

    def test_a_shake_up_and_down_moves_the_height(self):
        style = AssStyle.from_dict({**BASE, 'animation': 'shake', 'animation_ms': 500, 'shake_px': 20, 'shake_hz': 5,
                                    'shake_axis': 'y'})
        pieces = shake_pieces(style, 0, 200)
        self.assertEqual(pieces[0][2], r'{\move(960,1020,960,984,0,100)}')
        self.assertEqual(pieces[-1], (50, 200, r'{\pos(960,1000)}'))
        self.assertEqual(shake_offset(style, 0), 20)
        cue = [{'start_sec': 1.0, 'end_sec': 3.0, 'text': 'HELLO', 'layout_text': 'HELLO', 'cut_start_sec': 0.0}]
        lines = dialogue(cue, {**BASE, 'animation': 'shake', 'animation_ms': 500, 'shake_px': 20, 'shake_hz': 5,
                               'shake_axis': 'y'})
        self.assertIn(r'{\move(960,1020,960,984,0,100)}HELLO', lines[0])

    def test_a_shake_keeps_its_size_against_its_own_side_of_the_frame(self):
        style = {**BASE, 'animation': 'shake', 'animation_ms': 300, 'shake_px': 20, 'shake_hz': 5,
                 'reference_width': 1920, 'reference_height': 1080}
        self.assertEqual(scale_subtitle_style({**style, 'shake_axis': 'y'}, 960, 1080)['shake_px'], 20)
        self.assertEqual(scale_subtitle_style(style, 960, 1080)['shake_px'], 10)


def bouncing_clip(offsets):
    art, mask = caption_art(widths=WIDTHS)
    frames, index = [], 0
    for _ in range(15):
        frames.append(background(index)); index += 1
    for offset in offsets:
        frames.append(compose(background(index), art, mask, shift=offset)); index += 1
    for _ in range(35):
        frames.append(compose(background(index), art, mask)); index += 1
    return frames


class MeasureTests(unittest.TestCase):
    def test_a_turn_of_a_few_degrees_is_found(self):
        # Smaller than the coarse steps of five degrees; the whole entrance is drawn by libass below.
        frames = turned_clip(4)
        edges = [rs.edge_map(frame) for frame in frames]
        settled = np.median(np.stack(edges[-8:]), axis=0)
        x0, y0, x1, y1 = BOX[0] - 4, BOX[1] - 4, BOX[2] + 4, BOX[3] + 4
        template = settled[y0:y1, x0:x1]
        centre = ((x0 + x1) / 2, (y0 + y1) / 2)
        art, mask = caption_art(widths=WIDTHS)
        for degrees in (3, -4):
            turned, turned_mask = rs.rotate_image(art, degrees), rs.rotate_image(mask.astype(np.float32), degrees) > 0.5
            frame = compose(background(20, 160), turned, turned_mask)
            row = rs.match_entrance(rs.edge_map(frame), template, centre, 64)
            self.assertAlmostEqual(row[5], degrees, delta=1, msg=row)
            self.assertEqual(row[1], 1.0)

    def test_a_shake_up_and_down_is_measured(self):
        shook = measure(bouncing_clip([10, -8, 7, -5, 4, -3, 2]), box=BOX)
        self.assertEqual(shook['kind'], 'shake_vertical', msg=shook)
        self.assertAlmostEqual(shook['shake_ratio'] * 32, 10, delta=1)
        self.assertGreater(shook['shake_hz'], 8)
        self.assertNotEqual(measure(bouncing_clip([12, 9, 6, 3]), box=BOX)['kind'], 'shake_vertical')

    def test_a_far_turn_matched_half_round_is_made_continuous(self):
        # Turned 120 degrees down to level, but the far frames matched best half a turn round.
        angles = [-60, -70, -80, 90, 80, 70, 60, 50, 40, 30, 20, 10]
        rows = [(0.05, 1.0, 0, 0.1, 0, 0)] * 6 + [(0.6, 1.0, 0, 0.9, 0, angle) for angle in angles]
        rows += [(0.95, 1.0, 0, 1.0, 0, 0)] * 20
        turned = rs.classify_entrance(rows, FPS, 32)
        self.assertEqual((turned['kind'], turned['start_degrees'], turned['frames']), ('rotate', 120, 12))

    def test_growing_while_turning_is_told_apart_from_a_pop_and_a_turn(self):
        rows = [(0.05, 1.0, 0, 0.1, 0, 0)] * 6
        rows += [(0.5, round(0.5 + 0.05 * step, 2), 0, 0.9, 0, 30 - 3 * step) for step in range(10)]
        rows += [(0.95, 1.0, 0, 1.0, 0, 0)] * 20
        both = rs.classify_entrance(rows, FPS, 32)
        self.assertEqual((both['kind'], both['start_degrees']), ('pop_rotate', 30))
        self.assertLess(both['start_scale'], 0.5)
        # Smaller but level is still a pop; level size but turned is still a turn.
        pop = [row[:5] + (0,) for row in rows]
        self.assertEqual(rs.classify_entrance(pop, FPS, 32)['kind'], 'pop')
        turn = [row[:1] + (1.0,) + row[2:] if 0.3 < row[0] < 0.9 else row for row in rows]
        self.assertEqual(rs.classify_entrance(turn, FPS, 32)['kind'], 'rotate')

    def test_an_unknown_way_says_how_far_it_turned(self):
        rows = [(0.05, 1.0, 0, 0.1, 0, 0)] * 6 + [(0.6, 1.0, 0, 0.5, 0, 70), (0.6, 1.0, 0, 0.5, 0, -40),
                                                 (0.6, 1.0, 0, 0.5, 0, 75)]
        rows += [(0.95, 1.0, 0, 1.0, 0, 0)] * 20
        other = rs.classify_entrance(rows, FPS, 32)
        self.assertEqual(other['kind'], 'other')
        self.assertGreaterEqual(other['largest_turn'], 45)


class ReuseTests(unittest.TestCase):
    def test_learned_new_ways_become_settings_the_renderer_takes(self):
        position = (960.0, 994)
        both = rl.entrance_style({'kind': 'pop_rotate', 'duration_sec': 0.4, 'start_scale': 0.5, 'start_degrees': -35.0},
                                 position)
        self.assertEqual((both['animation'], both['pop_scale_percent'], both['rotate_degrees'], both['animation_ms']),
                         ('pop_rotate', 50.0, -35.0, 400))
        bounce = rl.entrance_style({'kind': 'shake_vertical', 'duration_sec': 0.5, 'shake_frame_ratio': 0.01,
                                    'shake_hz': 6}, position)
        self.assertEqual((bounce['animation'], bounce['shake_axis'], bounce['shake_px'], bounce['shake_hz']),
                         ('shake', 'y', 10.8, 6.0))
        side = rl.entrance_style({'kind': 'shake', 'duration_sec': 0.5, 'shake_frame_ratio': 0.01, 'shake_hz': 6}, position)
        self.assertEqual((side['shake_axis'], side['shake_px']), ('x', 19.2))
        for style in (both, bounce, side):
            AssStyle.from_dict({**BASE, **style})
        self.assertEqual(rl.entrance_style({'kind': 'pop_rotate', 'duration_sec': 0.3, 'start_degrees': 20.0}, position), {})

    def test_described(self):
        def described(entrance):
            style = {'name': 's', 'category': 'c', 'reference_learning': [{'video': {'height': 1080}, 'parts': {'captions': {
                'speech_captions': {'band': 'bottom', 'bottom_margin': 0.08, 'glyph_height_ratio': 0.04,
                                    'characters': {'median': 12, 'p90': 18}, 'emphasis': {'share': 0},
                                    'look': {'kind': 'outline', 'fill_color': '#FFFFFF', 'outline_color': '#000000',
                                             'outline_px': 4},
                                    'entrance': {'share': 1.0, 'measured': 4, **entrance}}}}}]}
            return [line for line in rl.describe(style) if line.startswith('자막 등장')]
        self.assertEqual(described({'kind': 'shake_vertical', 'duration_sec': 0.5, 'shake_frame_ratio': 0.01,
                                    'shake_hz': 6.0}),
                         ['자막 등장: 위아래로 흔들리다 멈추며(흔들림) 0.5초, 폭 화면 높이의 1%, 초당 6번 (다음 편집의 자막에 씀).'])
        self.assertEqual(described({'kind': 'pop_rotate', 'duration_sec': 0.4, 'start_scale': 0.5, 'start_degrees': 20.0}),
                         ['자막 등장: 작고 기울어진 채 커지며 바로 서며(팝+회전) 0.4초, 시작 크기 50%, '
                          '시작 각도 20도 시계 반대 방향으로 기운 채 (다음 편집의 자막에 씀).'])


@unittest.skipUnless(_has_ass_filter(), 'FFmpeg with libass needed')
class RenderedNewWaysTests(RenderedRoundTripTests):
    """The new ways drawn by libass over a moving picture, measured, made again and measured once more."""

    def test_each_new_entrance_round_trips(self):
        base = {'font_name': 'DejaVu Sans', 'font_size': 120, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
                'margin_v': 120, 'outline': 9, 'position_x': 960, 'position_y': 900,
                'reference_width': 1920, 'reference_height': 1080}
        for drawn, kind in (({'animation': 'rotate', 'animation_ms': 300, 'rotate_degrees': 4}, 'rotate'),
                            ({'animation': 'shake', 'animation_ms': 500, 'shake_px': 30, 'shake_hz': 6, 'shake_axis': 'y'},
                             'shake_vertical'),
                            ({'animation': 'pop_rotate', 'animation_ms': 400, 'pop_scale_percent': 50,
                              'rotate_degrees': 20}, 'pop_rotate')):
            first = self.measured({**base, **drawn})
            self.assertEqual(first['kind'], kind, msg=(drawn, first))
            learned = rl.entrance_style(rs.entrance_summary([first]), (960, 900))
            self.assertEqual(learned['animation'], drawn['animation'])
            for key in ('rotate_degrees', 'shake_px', 'shake_hz'):
                if key in drawn:
                    self.assertAlmostEqual(learned[key], drawn[key], delta=abs(drawn[key]) * 0.15 + 1.5, msg=(key, learned))
            if kind == 'pop_rotate':
                self.assertAlmostEqual(learned['pop_scale_percent'], 50, delta=10)
            self.assertEqual(learned.get('shake_axis'), drawn.get('shake_axis'))
            again = self.measured({**base, **learned})
            self.assertEqual(again['kind'], first['kind'])

    def test_a_turn_past_upright_is_measured(self):
        # In the middle of the picture, where a caption turned upright stays on screen.
        self.BOX = [193, 184, 448, 215]
        base = {'font_name': 'DejaVu Sans', 'font_size': 40, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
                'margin_v': 40, 'outline': 3, 'position_x': 320, 'position_y': 220}
        for degrees in (120, -90):
            turned = self.measured({**base, 'animation': 'rotate', 'animation_ms': 400, 'rotate_degrees': degrees})
            self.assertEqual(turned['kind'], 'rotate', msg=(degrees, turned))
            self.assertAlmostEqual(turned['start_degrees'], degrees, delta=5)


del RenderedRoundTripTests

if __name__ == '__main__':
    unittest.main()
