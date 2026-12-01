"""Thumbnail drafts rendered with real FFmpeg + libass and measured.

The test video is 2 s of flat black followed by 6 s of a detailed test
pattern. Drafts must come from the detailed part, use the requested layouts,
draw the user's text (white) with the highlighted word (yellow), and a
regenerate request must avoid the previous frame times.
"""
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np

from backend.thumbnail_design import (HEIGHT, WIDTH, ThumbnailDesignError, choose_frames, draft_preview,
                                      frame_score, make_drafts, thumbnail_ass, validate_design)

FONT = 'Noto Sans CJK KR'


def make_video(path):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=black:s=640x360:r=25:d=2',
                    '-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=25:d=6', '-filter_complex', '[0][1]concat=n=2:v=1[v]',
                    '-map', '[v]', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(path)],
                   check=True)


def rgb(path):
    data = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
                          capture_output=True, check=True).stdout
    return np.frombuffer(data, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3).astype(int)


class DesignRulesTests(unittest.TestCase):
    def test_validation(self):
        good = validate_design({'text': '역대급\n반전 엔딩', 'highlight': '반전'})
        self.assertEqual(good['lines'], ['역대급', '반전 엔딩'])
        self.assertEqual(good['layouts'], ['bottom_band', 'left_panel', 'top_title'])
        for bad in ({'text': ''}, {'text': 'a\nb\nc\nd'}, {'text': '가' * 25}, {'text': '하나', 'highlight': '둘'},
                    {'text': '하나', 'text_color': 'white'}, {'text': '하나', 'layouts': ['center']},
                    {'text': '하나', 'count': 7}, {'text': '하나', 'font_name': 'A,B'},
                    {'text': '하나', 'exclude_sec': [-1]}):
            with self.assertRaises(ThumbnailDesignError):
                validate_design(bad)

    def test_ass_escapes_override_braces_and_marks_highlight(self):
        ass = thumbnail_ass(validate_design({'text': '{진짜}\n반전', 'highlight': '반전'}), 'bottom_band')
        line = next(row for row in ass.splitlines() if row.startswith('Dialogue:'))
        self.assertIn('｛진짜｝', line)
        self.assertIn('{\\c&H00E4FF&}반전{\\c&HFFFFFF&}', line)
        self.assertIn('PlayResX: 1280', ass)

    def test_flat_frames_score_below_detailed_ones_and_choice_spreads(self):
        flat = bytes([20]) * (64 * 36)
        detailed = bytes((x * 37 + y * 91) % 256 for y in range(36) for x in range(64))
        self.assertLess(frame_score(flat), frame_score(detailed))
        scored = [(1.0, .9), (1.2, .85), (5.0, .5), (9.0, .4)]
        self.assertEqual(choose_frames(scored, 2, 10), [1.0, 5.0])
        self.assertEqual(choose_frames(scored, 2, 10, exclude=[1.0]), [5.0, 9.0])


@unittest.skipUnless(shutil.which('ffmpeg') and subprocess.run(['fc-list', FONT], capture_output=True, text=True).stdout,
                     'FFmpeg or the Korean test font is missing')
class RealDraftTests(unittest.TestCase):
    def test_drafts_use_detailed_frames_layouts_and_text(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / 'out.mp4'
            make_video(video)
            request = {'text': '역대급\n반전 엔딩', 'highlight': '반전', 'font_name': FONT, 'count': 3}
            first = make_drafts(video, 8.0, request, root / 'drafts', ffmpeg='ffmpeg')
            drafts = first['drafts']
            self.assertEqual([d['layout'] for d in drafts], ['bottom_band', 'left_panel', 'top_title'])
            self.assertEqual(len({d['time_sec'] for d in drafts}), 3)
            self.assertTrue(all(d['time_sec'] > 2.0 for d in drafts), drafts)
            for draft in drafts:
                pixels = rgb(draft['path'])
                white = (pixels.min(axis=2) > 235)
                yellow = (pixels[..., 0] > 220) & (pixels[..., 1] > 200) & (pixels[..., 2] < 60)
                band = {'bottom_band': (slice(HEIGHT // 2, HEIGHT), slice(0, WIDTH)),
                        'left_panel': (slice(0, HEIGHT), slice(0, WIDTH // 2)),
                        'top_title': (slice(0, HEIGHT // 2), slice(0, WIDTH))}[draft['layout']]
                # All text sits inside the layout's half of the picture; the yellow word is drawn.
                self.assertGreater(white[band].sum(), 2000, draft['layout'])
                self.assertGreater(yellow[band].sum(), 800, draft['layout'])
                # Away from the panel the picture is the plain frame (same scale, crop and colour lift).
                plain = root / 'plain.jpg'
                subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', f"{draft['time_sec']:.3f}", '-i', str(video),
                                '-frames:v', '1', '-vf', f'scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,'
                                f'crop={WIDTH}:{HEIGHT},setsar=1,eq=contrast=1.06:saturation=1.12', '-q:v', '2',
                                str(plain)], check=True)
                away = {'bottom_band': (slice(0, int(HEIGHT * .35)), slice(0, WIDTH)),
                        'left_panel': (slice(0, HEIGHT), slice(int(WIDTH * .55), WIDTH)),
                        'top_title': (slice(int(HEIGHT * .65), HEIGHT), slice(0, WIDTH))}[draft['layout']]
                self.assertLess(np.abs(pixels[away] - rgb(plain)[away]).mean(), 4, draft['layout'])
            again = make_drafts(video, 8.0, {**request, 'exclude_sec': [d['time_sec'] for d in drafts]},
                                root / 'drafts', ffmpeg='ffmpeg')
            self.assertTrue(set(d['time_sec'] for d in again['drafts']).isdisjoint(d['time_sec'] for d in drafts))
            self.assertEqual(Path(again['drafts'][0]['path']).name, 'draft-004.jpg')
            self.assertTrue(draft_preview(again['drafts'][0]['path'], root / 'drafts').startswith('data:image/jpeg;base64,'))
            with self.assertRaises(ThumbnailDesignError):
                draft_preview(str(video), root / 'drafts')


class ThumbnailApiTests(unittest.TestCase):
    def test_choose_only_this_episodes_draft(self):
        from backend.server import create_runtime, create_server
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = create_runtime({'AICUT_DB': str(root / 'test.db'), 'AICUT_API_KEY': 'k',
                                      'AICUT_OUTPUT_DIR': str(root / 'outputs')})
            database = runtime.database
            project = database.create_project({'file_path': str(root / 'source.mkv')})['project_id']
            database.set_media_info(project, {'duration_sec': 20, 'audio_tracks': 0, 'frame_rate': 30})
            episode_id = 'ep1'
            database.import_analysis(project, {'episodes': [{'episode_id': episode_id, 'target_type': 'LONG',
                'timeline': [{'source_start_sec': 1, 'source_end_sec': 3, 'pacing_mode': 'KEEP', 'scene_role': '장면'}],
                'metadata': {'title': '주제'}}]})
            server = create_server('127.0.0.1', 0, runtime)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                drafts = root / 'outputs' / episode_id / 'thumbnail-drafts'
                drafts.mkdir(parents=True)
                (drafts / 'draft-001.jpg').write_bytes(b'\xff\xd8\xff\xd9')

                def post(route, payload):
                    request = Request(f'http://127.0.0.1:{server.server_port}/api{route}',
                                      data=json.dumps(payload).encode(),
                                      headers={'Content-Type': 'application/json', 'Authorization': 'Bearer k'})
                    with urlopen(request) as response:
                        return json.load(response)
                chosen = post(f'/episodes/{episode_id}/thumbnail', {'path': str(drafts / 'draft-001.jpg')})
                self.assertEqual(database.get_episode(episode_id)['thumbnail_path'], chosen['thumbnail_path'])
                with self.assertRaises(HTTPError) as error:
                    post(f'/episodes/{episode_id}/thumbnail', {'path': str(root / 'test.db')})
                self.assertEqual(error.exception.code, 400)
                with self.assertRaises(HTTPError) as error:
                    post(f'/episodes/{episode_id}/thumbnail-drafts', {'text': '문구'})
                self.assertEqual(error.exception.code, 400)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
