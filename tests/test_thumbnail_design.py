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

from types import SimpleNamespace
from unittest.mock import patch

from backend.framing import FramingError
from backend.thumbnail_design import (HEIGHT, WIDTH, ThumbnailDesignError, choose_frames, choose_layout, covers,
                                      draft_preview, frame_score, make_drafts, moving_point, person_points,
                                      thumbnail_ass, validate_design)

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


class SubjectAvoidingLayoutTests(unittest.TestCase):
    def test_panels_and_the_points_they_cover(self):
        design = validate_design({'text': '역대급\n반전 엔딩'})
        self.assertTrue(covers(design, 'left_panel', {'x': 0.2, 'y': 0.5}))
        self.assertFalse(covers(design, 'right_panel', {'x': 0.2, 'y': 0.5}))
        self.assertTrue(covers(design, 'bottom_band', {'x': 0.5, 'y': 0.9}))
        self.assertFalse(covers(design, 'top_title', {'x': 0.5, 'y': 0.9}))
        self.assertTrue(covers(design, 'top_title', {'x': 0.5, 'y': 0.1}))

    def test_portrait_points_outside_the_landscape_crop_are_ignored(self):
        from backend import motion_focus
        with patch.object(motion_focus, 'read_gray_frames', return_value=[b'']), \
                patch.object(motion_focus, 'movement', return_value=([], 0)), \
                patch.object(motion_focus, 'choose_motion_focus',
                             return_value=({'x': 0.5, 'y': 0.1, 'basis': 'motion_activity'}, 3.0)):
            # A 1080x1920 frame keeps only its middle 16:9 band; y=0.1 lies above it.
            self.assertIsNone(moving_point('ffmpeg', 'v.mp4', 5, 10, (1080, 1920)))
            self.assertEqual(moving_point('ffmpeg', 'v.mp4', 5, 10, (1920, 1080)), {'x': 0.5, 'y': 0.1})


def person(x, y, width, height, score=0.9):
    return {'score': score, 'box': {'x': x, 'y': y, 'width': width, 'height': height}}


class PersonAvoidingLayoutTests(unittest.TestCase):
    design = validate_design({'text': '역대급\n반전 엔딩'})

    def test_people_come_before_the_moving_picture(self):
        left = person_points([person(0.1, 0.2, 0.3, 0.7)])
        right_motion = {'x': 0.8, 'y': 0.5}
        # Text on the left would cover the person: mirrored, even though the motion is on the right.
        self.assertEqual(choose_layout(self.design, 'left_panel', left, right_motion),
                         ('right_panel', 'left_panel', 'person'))
        # Text on the right covers only the motion; mirroring would cover the person, so it stays.
        self.assertEqual(choose_layout(self.design, 'right_panel', left, right_motion), ('right_panel', None, None))
        # Without people the moving picture decides, as before.
        self.assertEqual(choose_layout(self.design, 'right_panel', [], right_motion),
                         ('left_panel', 'right_panel', 'motion'))
        self.assertEqual(choose_layout(self.design, 'bottom_band', [], None), ('bottom_band', None, None))

    def test_with_people_on_both_sides_the_smaller_one_is_covered(self):
        couple = person_points([person(0.65, 0.4, 0.2, 0.5), person(0.05, 0.15, 0.45, 0.8)])
        self.assertEqual([item['area'] for item in couple], [0.36, 0.1])
        self.assertEqual(choose_layout(self.design, 'left_panel', couple, None), ('right_panel', 'left_panel', 'person'))
        self.assertEqual(choose_layout(self.design, 'right_panel', couple, None), ('right_panel', None, None))
        # When both bands cover the same people, the moving picture decides.
        tall = validate_design({'text': '가\n나\n다'})
        middle = person_points([person(0.4, 0.3, 0.2, 0.6)])
        self.assertTrue(covers(tall, 'top_title', middle[0]) and covers(tall, 'bottom_band', middle[0]))
        self.assertEqual(choose_layout(tall, 'top_title', middle, {'x': 0.5, 'y': 0.1}),
                         ('bottom_band', 'top_title', 'motion'))

    def test_person_points_are_the_top_of_each_box_inside_the_crop(self):
        point = person_points([person(0.1, 0.3, 0.3, 0.6)], (1920, 1080))[0]
        self.assertEqual(point, {'x': 0.25, 'y': 0.4, 'box': {'x': 0.1, 'y': 0.3, 'width': 0.3, 'height': 0.6},
                                 'area': 0.18})
        # A portrait frame keeps only its middle band (y 0.342-0.658 of the picture); a person near the top
        # (head point y 0.05 + 0.2/6 ≈ 0.083) lies outside it.
        self.assertEqual(person_points([person(0.1, 0.05, 0.3, 0.2)], (1080, 1920)), [])
        point = person_points([person(0.3, 0.3, 0.4, 0.6)], (1080, 1920))[0]
        self.assertAlmostEqual(point['x'], 0.5)
        self.assertAlmostEqual(point['y'], (0.4 * 1920 * (1280 / 1080) - (1920 * (1280 / 1080) - 720) / 2) / 720, 3)
        # The box is clipped to the thumbnail.
        self.assertEqual(point['box']['y'], 0.0)
        self.assertEqual(point['box']['height'], 1.0)
        self.assertEqual(person_points(None), [])


@unittest.skipUnless(shutil.which('ffmpeg') and subprocess.run(['fc-list', FONT], capture_output=True, text=True).stdout,
                     'FFmpeg or the Korean test font is missing')
class RealPersonAvoidingTests(unittest.TestCase):
    def video(self, root):
        # A plain picture with a moving object in the lower left.
        video = root / 'object.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x305070:s=640x360:r=25:d=8',
                        '-f', 'lavfi', '-i', 'testsrc2=s=120x90:r=25:d=8', '-filter_complex',
                        "[0][1]overlay=x='30+mod(t*40,120)':y=250", '-c:v', 'libx264', '-preset', 'ultrafast',
                        '-pix_fmt', 'yuv420p', str(video)], check=True)
        return video

    def test_text_moves_off_a_found_person_before_the_moving_picture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            asked = []

            def find_people(times):
                asked.append(list(times))
                # A person standing on the right half of every chosen frame.
                return {'model': 'detector', 'people': {time: [person(0.6, 0.1, 0.3, 0.85)] for time in times}}
            result = make_drafts(self.video(root), 8.0, {'text': '역대급\n반전', 'font_name': FONT, 'count': 2,
                                                          'layouts': ['right_panel', 'left_panel']},
                                 root / 'drafts', ffmpeg='ffmpeg', size=(640, 360), find_people=find_people)
            drafts = result['drafts']
            self.assertEqual(len(asked), 1)
            self.assertEqual(len(asked[0]), len(set(asked[0])))
            # Right panel → left (the person is on the right), although the motion is on the left.
            self.assertEqual([d['layout'] for d in drafts], ['left_panel', 'left_panel'])
            self.assertEqual(drafts[0]['layout_adjusted_from'], 'right_panel')
            self.assertEqual(drafts[0]['layout_adjusted_basis'], 'person')
            self.assertNotIn('layout_adjusted_from', drafts[1])
            self.assertTrue(all(d['people'][0]['x'] > 0.5 and d['moving_point']['x'] < 0.5 for d in drafts))
            self.assertEqual([d['people_covered'] for d in drafts], [0, 0])
            self.assertEqual(result['person_check']['used'], True)
            self.assertEqual(result['person_check']['frames_with_person'], result['person_check']['frames'])
            white = rgb(drafts[0]['path']).min(axis=2) > 235
            self.assertGreater(white[:, :WIDTH // 2].sum(), 2000)
            self.assertLess(white[:, WIDTH // 2:].sum(), 200)

    def test_a_failed_person_check_leaves_the_motion_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)

            def broken(times):
                raise FramingError('지정한 모델 폴더에 인물 위치 모델이 없습니다.')
            result = make_drafts(self.video(root), 8.0, {'text': '역대급', 'font_name': FONT, 'count': 1,
                                                          'layouts': ['left_panel']},
                                 root / 'drafts', ffmpeg='ffmpeg', size=(640, 360), find_people=broken)
            self.assertFalse(result['person_check']['used'])
            self.assertIn('모델이 없습니다', result['person_check']['reason'])
            self.assertEqual(result['drafts'][0]['layout'], 'right_panel')
            self.assertEqual(result['drafts'][0]['layout_adjusted_basis'], 'motion')
            off = make_drafts(self.video(root), 8.0, {'text': '역대급', 'font_name': FONT, 'count': 1,
                                                       'layouts': ['top_title']},
                              root / 'drafts2', ffmpeg='ffmpeg', size=(640, 360))
            self.assertEqual(off['person_check'], {'used': False, 'reason': '프로젝트에서 인물 위치 찾기를 켜지 않아 사람 위치는 보지 않았습니다.'})


@unittest.skipUnless(shutil.which('ffmpeg') and subprocess.run(['fc-list', FONT], capture_output=True, text=True).stdout,
                     'FFmpeg or the Korean test font is missing')
class RealSubjectAvoidingTests(unittest.TestCase):
    def test_text_moves_away_from_a_moving_object_in_the_lower_left(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root / 'object.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x305070:s=640x360:r=25:d=8',
                            '-f', 'lavfi', '-i', 'testsrc2=s=120x90:r=25:d=8', '-filter_complex',
                            "[0][1]overlay=x='30+mod(t*40,120)':y=250", '-c:v', 'libx264', '-preset', 'ultrafast',
                            '-pix_fmt', 'yuv420p', str(video)], check=True)
            result = make_drafts(video, 8.0, {'text': '역대급\n반전', 'font_name': FONT, 'count': 2,
                                              'layouts': ['bottom_band', 'left_panel']},
                                 root / 'drafts', ffmpeg='ffmpeg', size=(640, 360))
            drafts = result['drafts']
            self.assertEqual([d['layout'] for d in drafts], ['top_title', 'right_panel'])
            self.assertEqual([d.get('layout_adjusted_from') for d in drafts], ['bottom_band', 'left_panel'])
            self.assertTrue(all(d['moving_point']['x'] < 0.5 and d['moving_point']['y'] > 0.6 for d in drafts), drafts)
            pixels = rgb(drafts[1]['path'])
            white = pixels.min(axis=2) > 235
            # The text of the mirrored panel is on the right half.
            self.assertGreater(white[:, WIDTH // 2:].sum(), 2000)
            self.assertLess(white[:, :WIDTH // 2].sum(), 200)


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
                # With a saved video, the project's person detector is handed to the drafts only when it is on.
                video = root / 'out.mp4'
                video.write_bytes(b'video')
                database.complete_episode_render(episode_id, str(video), {}, style_plan_applied=False)
                from backend import framing, media, thumbnail_design
                given = []

                def drafts_stub(video_path, duration, payload, folder, *, size=None, find_people=None):
                    given.append(find_people)
                    return {'drafts': [], 'person_check': {'used': False, 'reason': 'x'}}
                measured = []
                with patch.object(thumbnail_design, 'make_drafts', drafts_stub), \
                        patch.object(media, 'probe_media',
                                     return_value=SimpleNamespace(duration_sec=8.0, width=1920, height=1080)), \
                        patch.object(framing, 'measure_frame_people',
                                     side_effect=lambda command, path, times, folder: measured.append(
                                         (command, path, times)) or {'people': {}}):
                    post(f'/episodes/{episode_id}/thumbnail-drafts', {'text': '문구'})
                    self.assertIsNone(given[-1])
                    database.run_options(project, {'framing_detection': True,
                                                   'framing_executable': ['python', 'framing_worker.py']})
                    post(f'/episodes/{episode_id}/thumbnail-drafts', {'text': '문구'})
                    given[-1]([1.5])
                    self.assertEqual(measured, [(['python', 'framing_worker.py'], str(video), [1.5])])
                    database.run_options(project, {'framing_detection': False})
                    post(f'/episodes/{episode_id}/thumbnail-drafts', {'text': '문구'})
                    self.assertIsNone(given[-1])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
