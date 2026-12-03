import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend import framing_worker
from backend.environment import framing_options, merge_run_options, shorts_options
from backend.framing import FramingError, apply_focus, framing_request, measure_frame_people, measure_framing


class WorkerLogicTest(unittest.TestCase):
    def test_main_person_is_the_largest_confident_box(self):
        frames = [[(0.9, 0.1, 0.1, 0.2, 0.3), (0.8, 0.5, 0.2, 0.9, 0.9)],
                  [(0.95, 0.52, 0.22, 0.88, 0.92)],
                  []]
        focus = framing_worker.choose_focus(frames)
        self.assertAlmostEqual(focus['x'], 0.7, places=2)
        self.assertLess(focus['y'], 0.55)
        self.assertEqual(focus['basis'], 'person_detection')
        self.assertIsNone(framing_worker.choose_focus([[], []]))

    def test_cuts_are_sampled_inside_and_without_people_have_no_focus(self):
        cuts = [{'index': 0, 'start_sec': 2.0, 'end_sec': 6.0}, {'index': 3, 'start_sec': 10.0, 'end_sec': 11.0}]
        seen = []

        def read(time):
            seen.append(time)
            return time

        result = framing_worker.measure(cuts, read, lambda frames: [[(0.9, .4, .2, .6, .8)] if frames[0] < 5 else []
                                                                     for _ in frames])
        self.assertEqual(seen[:3], [3.0, 4.0, 5.0])
        self.assertAlmostEqual(result[0]['focus']['x'], 0.5)
        self.assertIsNone(result[1]['focus'])
        self.assertEqual(result[1]['frames_with_person'], 0)

    def test_a_box_that_stays_in_place_is_a_steady_subject_from_a_lower_score(self):
        avatar = lambda score: (score, 0.70, 0.40, 0.95, 1.0)      # bottom-right overlay, slightly moving
        moved = lambda score: (score, 0.71, 0.41, 0.95, 0.99)
        rock = (0.72, 0.67, 0.0, 1.0, 1.0)                          # one-frame false person on the game
        cuts = [[[avatar(0.45)], [moved(0.38)], []],
                [[avatar(0.31), rock], [], []],
                [[], [], []],
                [[moved(0.52)], [avatar(0.29)], []],
                [[(0.9, 0.1, 0.2, 0.3, 0.9)], [], []]]               # a confident person elsewhere
        places = framing_worker.steady_places(cuts)
        self.assertEqual(len(places), 1)
        self.assertAlmostEqual(places[0][0], 0.52)
        # The steady subject is accepted from 0.3 and preferred over a bigger one-off box.
        chosen, steady = framing_worker.select_boxes(cuts[1], places, 0.7)
        self.assertTrue(steady)
        self.assertEqual(chosen, [[avatar(0.31)], [], []])
        # Below 0.3 it is not taken; a cut without it uses the normal score.
        self.assertEqual(framing_worker.select_boxes([[avatar(0.29)]], places, 0.7), ([[]], False))
        chosen, steady = framing_worker.select_boxes(cuts[4], places, 0.7)
        self.assertFalse(steady)
        self.assertEqual(chosen[0], [(0.9, 0.1, 0.2, 0.3, 0.9)])

    def test_steady_places_need_half_the_cuts_three_cuts_and_some_height(self):
        box = (0.5, 0.4, 0.4, 0.6, 0.9)
        self.assertEqual(framing_worker.steady_places([[[box]], [[box]]]), [])           # too few cuts
        self.assertEqual(len(framing_worker.steady_places([[[box]]] * 3 + [[[]]] * 3)), 1)  # half of six
        self.assertEqual(framing_worker.steady_places([[[box]]] * 3 + [[[]]] * 4), [])     # three of seven
        icon = (0.6, 0.02, 0.02, 0.08, 0.10)                                               # small HUD icon
        self.assertEqual(framing_worker.steady_places([[[icon]]] * 5), [])
        weak = (0.25, 0.4, 0.4, 0.6, 0.9)
        self.assertEqual(framing_worker.steady_places([[[weak]]] * 5), [])

    def test_measure_detects_every_cut_before_choosing(self):
        cuts = [{'index': index, 'start_sec': index * 10.0, 'end_sec': index * 10.0 + 4} for index in range(4)]
        overlay = (0.35, 0.7, 0.5, 0.95, 1.0)

        def detect(frames):
            # The overlay is weak but always there; cut 3 also has a one-off strong box.
            return [[overlay] + ([(0.75, 0.0, 0.0, 0.4, 1.0)] if frames[0] >= 30 else []) for _ in frames]
        rows, places = framing_worker.measure_detail(cuts, lambda time: time, detect, 0.7)
        self.assertEqual(len(places), 1)
        self.assertTrue(all(row['steady_subject'] for row in rows))
        self.assertTrue(all(row['focus']['x'] > 0.7 for row in rows))
        # Without enough cuts for a steady place, only confident boxes count.
        rows = framing_worker.measure(cuts[:2], lambda time: time, detect, 0.7)
        self.assertEqual([row['focus'] for row in rows], [None, None])
        self.assertEqual(framing_worker.DEFAULT_MIN_SCORE, 0.7)

    def test_a_cut_can_name_its_own_frame_times(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cuts.json'

            def load(cut):
                path.write_text(json.dumps({'cuts': [cut]}), encoding='utf-8')
                return framing_worker.load_cuts(path)
            self.assertEqual(load({'index': 0, 'start_sec': 1.5, 'end_sec': 2.5, 'times': [2]}),
                             [{'index': 0, 'start_sec': 1.5, 'end_sec': 2.5, 'times': [2.0]}])
            for times in ([], [3.0], [True], ['2'], [2.0] * 6, 2.0):
                with self.assertRaises(ValueError, msg=times):
                    load({'index': 0, 'start_sec': 1.5, 'end_sec': 2.5, 'times': times})
        seen = []
        rows = framing_worker.measure([{'index': 4, 'start_sec': 9.5, 'end_sec': 10.5, 'times': [10.0]}],
                                      lambda time: seen.append(time) or time,
                                      lambda frames: [[(0.9, .1, .2, .3, .8), (0.75, .6, .3, .7, .6),
                                                       (0.4, .8, .1, .9, .2)] for _ in frames])
        self.assertEqual(seen, [10.0])
        self.assertEqual(rows[0]['sampled_frames'], 1)
        self.assertAlmostEqual(rows[0]['focus']['x'], 0.2)
        # Named pictures list everyone confident, not only the main person; weak boxes are left out.
        self.assertEqual(rows[0]['people_per_frame'], [[
            {'score': 0.9, 'box': {'x': 0.1, 'y': 0.2, 'width': 0.2, 'height': 0.6}},
            {'score': 0.75, 'box': {'x': 0.6, 'y': 0.3, 'width': 0.1, 'height': 0.3}}]])
        # Sampled cuts do not carry the list.
        rows = framing_worker.measure([{'index': 0, 'start_sec': 1.0, 'end_sec': 2.0}], lambda time: time,
                                      lambda frames: [[] for _ in frames])
        self.assertNotIn('people_per_frame', rows[0])

    def test_named_pictures_keep_the_steady_subject_with_other_people(self):
        avatar = (0.4, 0.7, 0.5, 0.95, 1.0)
        guest = (0.85, 0.1, 0.2, 0.4, 0.9)
        cuts = [{'index': index, 'start_sec': index * 10.0, 'end_sec': index * 10.0 + 1,
                 'times': [index * 10.0 + 0.5]} for index in range(3)]
        rows, places = framing_worker.measure_detail(
            cuts, lambda time: time, lambda frames: [[avatar] + ([guest] if frames[0] > 20 else []) for _ in frames])
        self.assertEqual(len(places), 1)
        self.assertEqual([len(row['people_per_frame'][0]) for row in rows], [1, 1, 2])

    def test_model_is_never_downloaded_without_permission(self):
        with tempfile.TemporaryDirectory() as directory:
            name, options = framing_worker.model_source(directory, False)
            self.assertEqual(name, 'PekingU/rtdetr_r18vd_coco_o365')
            self.assertTrue(options['local_files_only'])
            with self.assertRaises(ValueError):
                framing_worker.model_source('models', True)


class RunnerTest(unittest.TestCase):
    timeline = [{'source_start_sec': 1.0, 'source_end_sec': 3.0, 'pacing_mode': 'KEEP'},
                {'source_start_sec': 4.0, 'source_end_sec': 5.0, 'pacing_mode': 'CUT'},
                {'source_start_sec': 6.0, 'source_end_sec': 8.0, 'pacing_mode': 'KEEP', 'visual_effect': 'zoom'}]

    def test_only_retained_cuts_are_measured_and_focus_is_attached(self):
        with tempfile.TemporaryDirectory() as directory:
            def runner(command, **_):
                request = json.loads(Path(command[command.index('--cuts') + 1]).read_text(encoding='utf-8'))
                self.assertEqual([item['index'] for item in request['cuts']], [0, 2])
                Path(command[command.index('--output') + 1]).write_text(json.dumps({'cuts': [
                    {'index': 0, 'focus': {'x': .3, 'y': .4, 'basis': 'person_detection'}},
                    {'index': 2, 'focus': None}]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            measured = measure_framing(['python', 'framing_worker.py'], '/video.mp4', self.timeline, directory, runner)
            self.assertEqual(measured['cuts_with_person'], 1)
            framed = apply_focus(self.timeline, measured)
            self.assertEqual(framed[0]['visual_effect'], {'type': 'none', 'focus': {'x': .3, 'y': .4,
                                                                                   'basis': 'person_detection'}})
            self.assertEqual(framed[2]['visual_effect'], 'zoom')
            # A string effect keeps its meaning when a focus is added.
            framed = apply_focus(self.timeline, {'focus': {'2': {'x': .6, 'y': .5}}})
            self.assertEqual(framed[2]['visual_effect'], {'type': 'zoom', 'focus': {'x': .6, 'y': .5}})

    def test_bad_worker_results_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            def wrong(command, **_):
                Path(command[command.index('--output') + 1]).write_text(json.dumps({'cuts': [
                    {'index': 0, 'focus': {'x': 1.5, 'y': .4}}, {'index': 2, 'focus': None}]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            with self.assertRaises(FramingError):
                measure_framing(['w'], '/v.mp4', self.timeline, directory, wrong)
            with self.assertRaises(FramingError):
                measure_framing(['w'], '/v.mp4', self.timeline, directory,
                                lambda *_a, **_k: SimpleNamespace(returncode=1, stderr='모델 없음'))
        self.assertEqual(framing_request(self.timeline)[1], {'index': 2, 'start_sec': 6.0, 'end_sec': 8.0})


class FramePeopleTest(unittest.TestCase):
    def test_frame_times_are_measured_one_picture_each_without_downloading(self):
        with tempfile.TemporaryDirectory() as directory:
            seen = {}

            def runner(command, **options):
                seen['command'], seen['options'] = command, options
                request = json.loads(Path(command[command.index('--cuts') + 1]).read_text(encoding='utf-8'))
                seen['cuts'] = request['cuts']
                Path(command[command.index('--output') + 1]).write_text(json.dumps({'model': 'detector', 'cuts': [
                    {'index': 0, 'focus': None, 'people_per_frame': [[]]},
                    {'index': 1, 'focus': {'x': .7, 'y': .4, 'basis': 'person_detection',
                                           'box': {'x': .6, 'y': .2, 'width': .2, 'height': .6}},
                     'people_per_frame': [[{'score': 0.9, 'box': {'x': .6, 'y': .2, 'width': .2, 'height': .6}},
                                           {'score': 0.8, 'box': {'x': .1, 'y': .3, 'width': .1, 'height': .3}}]]}]}),
                    encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            measured = measure_frame_people(['python', 'framing_worker.py', '--allow-download'], '/out.mp4',
                                            [0.2, 6.5, 6.5], directory, runner)
            self.assertNotIn('--allow-download', seen['command'])
            self.assertEqual(seen['options']['timeout'], 600)
            self.assertEqual(seen['cuts'], [{'index': 0, 'start_sec': 0.0, 'end_sec': 0.7, 'times': [0.2]},
                                            {'index': 1, 'start_sec': 6.0, 'end_sec': 7.0, 'times': [6.5]}])
            self.assertEqual(measured['people'][0.2], [])
            self.assertEqual(measured['people'][6.5], [
                {'score': 0.9, 'box': {'x': .6, 'y': .2, 'width': .2, 'height': .6}},
                {'score': 0.8, 'box': {'x': .1, 'y': .3, 'width': .1, 'height': .3}}])
            self.assertEqual(measured['model'], 'detector')

            def missing_list(command, **_):
                Path(command[command.index('--output') + 1]).write_text(json.dumps({'cuts': [
                    {'index': 0, 'focus': None}]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            with self.assertRaises(FramingError):
                measure_frame_people(['w'], '/out.mp4', [1.0], directory, missing_list)

            def outside(command, **_):
                Path(command[command.index('--output') + 1]).write_text(json.dumps({'cuts': [
                    {'index': 0, 'focus': None, 'people_per_frame': [[{'score': 0.9, 'box': {
                        'x': .9, 'y': .2, 'width': .3, 'height': .5}}]]}]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            with self.assertRaises(FramingError):
                measure_frame_people(['w'], '/out.mp4', [1.0], directory, outside)
            with self.assertRaises(FramingError):
                measure_frame_people(['w'], '/out.mp4', [], directory, runner)
            with self.assertRaises(FramingError):
                measure_frame_people(['w'], '/out.mp4', [1.0], directory,
                                     lambda *_a, **_k: SimpleNamespace(returncode=1, stderr='지정한 모델 폴더에 인물 위치 모델이 없습니다.'))


class OptionsTest(unittest.TestCase):
    def test_framing_and_shorts_options(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = {'model_download_directory': directory, 'python_executable': 'python', 'device': 'cpu',
                        'ffmpeg_directory': ''}
            self.assertEqual(framing_options(settings, {}), {})
            command = framing_options(settings, {'framing_detection': True, 'framing_min_score': 0.6})['framing_executable']
            self.assertTrue(command[3].replace('\\', '/').endswith('/backend/framing_worker.py'))
            self.assertEqual(command[command.index('--min-score') + 1], '0.6')
            self.assertNotIn('--allow-download', command)
            default = framing_options(settings, {'framing_detection': True})['framing_executable']
            self.assertEqual(default[default.index('--min-score') + 1], '0.7')
            with self.assertRaises(ValueError):
                framing_options(settings, {'framing_detection': True, 'framing_min_score': 1})
            with self.assertRaises(ValueError):
                framing_options({**settings, 'model_download_directory': ''}, {'framing_detection': True})
        self.assertEqual(shorts_options({'shorts_vertical_mode': 'blur_fill'}), {'shorts_vertical_mode': 'blur_fill'})
        with self.assertRaises(ValueError):
            shorts_options({'shorts_vertical_mode': 'split_facecam'})
        with self.assertRaises(ValueError):
            shorts_options({'shorts_vertical_mode': 'stretch'})
        region = {'x': 0, 'y': 0, 'width': .3, 'height': .3}
        self.assertEqual(shorts_options({'shorts_vertical_mode': 'split_facecam', 'shorts_facecam_region': region})
                         ['shorts_facecam_region'], region)

    def test_render_only_runs_keep_framing_and_shorts_choices(self):
        saved = {'framing_executable': ['py', 'C:/a/_MEI1/backend/framing_worker.py'], 'shorts_vertical_mode': 'blur_fill'}
        current = {'framing_executable': ['py', 'C:/a/_MEI2/backend/framing_worker.py']}
        merged = merge_run_options(saved, current, {}, render_only=True)
        self.assertEqual(merged['framing_executable'][1], 'C:/a/_MEI1/backend/framing_worker.py')
        self.assertEqual(merged['shorts_vertical_mode'], 'blur_fill')
        self.assertNotIn('framing_executable', merge_run_options(saved, {}, {'framing_detection': False}))


if __name__ == '__main__':
    unittest.main()
