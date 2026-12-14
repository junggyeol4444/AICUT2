"""How captions come on screen in a finished video (pop / slide / fade / none), and reusing it."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend import reference_learning as rl
from backend import reference_style as rs
from backend.subtitles import AssStyle

FPS = 30.0


def background(index, height=120, width=240):
    """A textured picture that drifts sideways every frame."""
    random = np.random.RandomState(3)
    small = random.randint(30, 220, (height // 8 + 2, width // 8 + 4)).astype(np.float32)
    picture = rs.resize(small, height + 16, width + 32)
    shift = index % 32
    return picture[8:8 + height, shift:shift + width]


def caption_art(height=24, width=120, widths=(15, 15, 15, 15, 15, 15)):
    """White 'letters' with black outlines on a transparent layer: (image, mask). Other widths are other text."""
    image = np.zeros((height, width), np.float32)
    mask = np.zeros((height, width), bool)
    left = 4
    for letter in widths:
        mask[3:height - 3, left:left + letter] = True
        image[3:height - 3, left:left + letter] = 0                   # outline
        image[6:height - 6, left + 3:left + letter - 3] = 255         # fill
        image[10:height - 10, left + letter // 2 - 1:left + letter // 2 + 2] = 0   # a stroke gap
        left += letter + 4
    return image, mask


def compose(frame, art, mask, *, scale=1.0, shift=0, alpha=1.0, centre=(120, 90)):
    frame = frame.copy()
    height, width = art.shape
    new_height, new_width = max(2, int(round(height * scale))), max(2, int(round(width * scale)))
    rows = (np.arange(new_height) * height / new_height).astype(int)
    columns = (np.arange(new_width) * width / new_width).astype(int)
    small, small_mask = art[rows][:, columns], mask[rows][:, columns]
    top, left = int(round(centre[1] + shift - new_height / 2)), int(round(centre[0] - new_width / 2))
    region = frame[top:top + new_height, left:left + new_width]
    region[small_mask] = region[small_mask] * (1 - alpha) + small[small_mask] * alpha
    return frame


def clip(kind, frames_in=6, *, previous=False):
    """15 frames before, the entrance, then 35 settled frames. With ``previous``, another caption is held
    in the same place before (back-to-back captions)."""
    art, mask = caption_art()
    other, other_mask = caption_art(widths=(9, 21, 12, 7, 18, 25))   # different text, same style and place
    frames, index = [], 0
    for _ in range(15):
        frame = background(index)
        frames.append(compose(frame, other, other_mask) if previous else frame)
        index += 1
    for step in range(frames_in if kind != 'none' else 0):
        progress = step / frames_in
        options = {'pop': {'scale': 0.5 + 0.5 * progress}, 'slide_up': {'shift': round(16 * (1 - progress))},
                   'fade': {'alpha': 0.08 + 0.92 * progress}}[kind]
        frames.append(compose(background(index), art, mask, **options))
        index += 1
    for _ in range(35):           # long enough (over 1 s) for the worker to measure it
        frames.append(compose(background(index), art, mask))
        index += 1
    return frames


def measure(frames, box=(60, 78, 180, 102)):
    """What the worker does with the frames of one caption region (pure part)."""
    edges = [rs.edge_map(frame) for frame in frames]
    settled = np.median(np.stack(edges[-8:]), axis=0)
    pad = 4
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    template = settled[y0:y1, x0:x1]
    rows = [rs.match_entrance(edge, template, ((x0 + x1) / 2, (y0 + y1) / 2), 2 * (box[3] - box[1])) for edge in edges]
    return rs.classify_entrance(rows, FPS, box[3] - box[1])


class EntranceTests(unittest.TestCase):
    def test_each_way_of_coming_in_is_told_apart(self):
        pop = measure(clip('pop'))
        self.assertEqual(pop['kind'], 'pop')
        self.assertAlmostEqual(pop['duration_sec'], 6 / FPS, delta=1.5 / FPS)
        self.assertLess(pop['start_scale'], 0.7)
        slide = measure(clip('slide_up'))
        self.assertEqual(slide['kind'], 'slide_up')
        self.assertAlmostEqual(slide['duration_sec'], 6 / FPS, delta=1.5 / FPS)
        self.assertAlmostEqual(slide['shift_ratio'] * 24, 16, delta=3)
        fade = measure(clip('fade', 9))
        self.assertEqual(fade['kind'], 'fade')
        self.assertAlmostEqual(fade['duration_sec'], 9 / FPS, delta=2.5 / FPS)
        self.assertEqual(measure(clip('none'))['kind'], 'none')

    def test_a_held_previous_caption_is_not_an_entrance(self):
        self.assertEqual(measure(clip('none', previous=True))['kind'], 'none')
        self.assertEqual(measure(clip('pop', previous=True))['kind'], 'pop')

    def test_already_on_screen_or_never_settled_gives_nothing(self):
        frames = clip('none')[15:]
        self.assertIsNone(measure(frames))
        self.assertIsNone(rs.classify_entrance([], FPS, 24))
        self.assertIsNone(rs.classify_entrance([(0.2, 1.0, 0, 0.3)] * 10, FPS, 24))

    def test_summary_takes_the_most_common_way(self):
        summary = rs.entrance_summary([{'kind': 'pop', 'duration_sec': 0.2, 'start_scale': 0.5},
                                       {'kind': 'pop', 'duration_sec': 0.3, 'start_scale': 0.6},
                                       {'kind': 'none', 'duration_sec': 0.0}, None])
        self.assertEqual((summary['kind'], summary['share'], summary['measured']), ('pop', 0.667, 3))
        self.assertEqual(summary['kinds'], {'pop': 2, 'none': 1})
        self.assertAlmostEqual(summary['duration_sec'], 0.25)
        self.assertIsNone(rs.entrance_summary([None]))


class WorkerTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg needed')
    def test_worker_reads_the_region_at_the_file_rate(self):
        from backend import reference_style_worker as worker
        frames = clip('pop')
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / 'pop.mkv'
            raw = np.stack([np.clip(frame, 0, 255).astype(np.uint8) for frame in frames]).tobytes()
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', '240x120', '-r', '30',
                            '-i', '-', '-c:v', 'ffv1', str(video)], input=raw, check=True)
            track = {'start_sec': 15 / FPS, 'end_sec': len(frames) / FPS, 'box': [60, 78, 180, 102]}
            worker.entrance_pass({'ffmpeg': 'ffmpeg', 'video': str(video), 'frame_rate': FPS}, [track], (240, 120))
        self.assertEqual(track['entrance']['kind'], 'pop')
        self.assertAlmostEqual(track['entrance']['duration_sec'], 6 / FPS, delta=1.5 / FPS)


class ReuseTests(unittest.TestCase):
    def style(self, entrance, own=None):
        style = {'name': 's', 'category': 'c', 'reference_learning': [{'video': {'height': 1080}, 'parts': {'captions': {
            'speech_captions': {'band': 'bottom', 'bottom_margin': 0.08, 'glyph_height_ratio': 0.04,
                                'characters': {'median': 12, 'p90': 18}, 'emphasis': {'share': 0},
                                'look': {'kind': 'outline', 'fill_color': '#FFFFFF', 'outline_color': '#000000', 'outline_px': 4},
                                'entrance': entrance}}}}]}
        if own:
            style['subtitle_style'] = own
        return style

    def test_learned_entrance_becomes_the_subtitle_animation(self):
        pop = rl.apply(self.style({'kind': 'pop', 'share': 0.9, 'measured': 10, 'duration_sec': 0.2, 'start_scale': 0.52}))
        self.assertEqual({key: pop['subtitle_style'][key] for key in ('animation', 'animation_ms', 'pop_scale_percent')},
                         {'animation': 'pop', 'animation_ms': 200, 'pop_scale_percent': 52.0})
        slide = rl.apply(self.style({'kind': 'slide_up', 'share': 1.0, 'measured': 8, 'duration_sec': 0.3,
                                     'shift_frame_ratio': 0.04}))['subtitle_style']
        self.assertEqual((slide['animation'], slide['animation_ms'], slide['slide_px']), ('slide_up', 300, 43.2))
        # Bottom-centre anchor of a bottom caption 8% above the edge.
        self.assertEqual((slide['position_x'], slide['position_y']), (960.0, 1080 - 86))
        fade = rl.apply(self.style({'kind': 'fade', 'share': 1.0, 'measured': 8, 'duration_sec': 0.4}))['subtitle_style']
        self.assertEqual(fade['fade_in_ms'], 400)
        for style in (pop['subtitle_style'], slide, fade):
            AssStyle.from_dict(style)
        for kind in ('none', 'other'):
            applied = rl.apply(self.style({'kind': kind, 'share': 1.0, 'measured': 5, 'duration_sec': 0.2}))['subtitle_style']
            self.assertNotIn('animation', applied)
            self.assertNotIn('fade_in_ms', applied)

    def test_entrance_is_described_and_the_users_subtitle_settings_win(self):
        lines = rl.describe(self.style({'kind': 'pop', 'share': 0.9, 'measured': 10, 'duration_sec': 0.2, 'start_scale': 0.52}))
        self.assertIn('자막 등장: 작게 시작해 커지며(팝) 0.2초, 시작 크기 52% (다음 편집의 자막에 씀).', lines)
        own = {'font_name': 'A', 'font_size': 50, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000', 'margin_v': 40}
        styled = self.style({'kind': 'pop', 'share': 0.9, 'measured': 10, 'duration_sec': 0.2, 'start_scale': 0.52}, own)
        self.assertEqual(rl.apply(styled)['subtitle_style'], own)
        self.assertTrue(any('직접 정한 자막 설정이 있어 쓰지 않음' in line and '자막 등장' in line for line in rl.describe(styled)))
        lines = rl.describe(self.style({'kind': 'other', 'share': 1.0, 'measured': 5, 'duration_sec': 0.2}))
        self.assertTrue(any('만들 수 없어' in line for line in lines))
        # A turn whose angle was not measured cannot be made either.
        lines = rl.describe(self.style({'kind': 'rotate', 'share': 1.0, 'measured': 5, 'duration_sec': 0.2}))
        self.assertTrue(any('만들 수 없어' in line for line in lines))

    def test_videos_without_a_clear_way_give_no_entrance(self):
        self.assertIsNone(rl.learned_entrance([{'kind': 'pop', 'share': 0.4, 'measured': 5}, None]))
        learned = rl.learned_entrance([{'kind': 'fade', 'share': 0.8, 'measured': 5, 'duration_sec': 0.3},
                                       {'kind': 'fade', 'share': 0.6, 'measured': 3, 'duration_sec': 0.5},
                                       {'kind': 'pop', 'share': 1.0, 'measured': 4, 'duration_sec': 0.2}])
        self.assertEqual((learned['kind'], learned['videos'], learned['measured'], learned['duration_sec']), ('fade', 2, 8, 0.4))


if __name__ == '__main__':
    unittest.main()
