"""The B7 measurement script reads person boxes at several thresholds (no model needed here)."""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


def load_script():
    spec = importlib.util.spec_from_file_location(
        'check_model_stages_media', Path(__file__).resolve().parents[1] / 'scripts' / 'check_model_stages_media.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PeopleSummaryTest(unittest.TestCase):
    def test_boxes_are_counted_per_threshold_and_kept_for_review(self):
        script = load_script()
        boxes = {2.5: [(0.6, .1, .1, .3, .6)], 7.5: [(0.8, .5, .2, .7, .9), (0.25, 0, 0, .1, .1)]}
        with patch.object(script.framing_worker, 'load_detector', return_value=(None, None, {1}, 'fake-detector')), \
                patch.object(script.framing_worker, 'read_frame', side_effect=lambda ffmpeg, source, time: time), \
                patch.object(script.framing_worker, 'detect_people',
                             side_effect=lambda frames, *args: [boxes.get(frames[0], [])]):
            result = script.people('video.mp4', 10.0, 5.0, 'models', False)
        self.assertEqual(result['sampled_frames'], 6)
        self.assertEqual((result['frames_with_person_at_0.3'], result['frames_with_person_at_0.5'],
                          result['frames_with_person_at_0.7']), (2, 2, 1))
        self.assertEqual(result['top_scores'], [0.8, 0.6, 0.25])
        self.assertEqual([item['time'] for item in result['frames']], [2.5, 7.5])
        self.assertEqual(result['frames'][1]['boxes'][0][0], 0.8)


if __name__ == '__main__':
    unittest.main()
