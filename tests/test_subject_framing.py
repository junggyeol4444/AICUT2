import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend import framing_worker
from backend.environment import framing_options, merge_run_options, shorts_options
from backend.framing import FramingError, apply_focus, framing_request, measure_framing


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
