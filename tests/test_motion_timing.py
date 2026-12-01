import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import numpy as np
from PIL import Image
from backend.motion_timing import choose_samples
from backend.motion_worker import restore_batch


class MotionTimingTest(unittest.TestCase):
    def setUp(self):
        self.image = np.random.default_rng(8).integers(0, 255, (144, 256, 3), dtype=np.uint8)

    def test_early_arrival_is_replaced_by_temporally_spaced_candidates(self):
        frame = lambda x: np.roll(self.image, x, axis=1)
        selected, report = choose_samples(frame(0), frame(12), [frame(x) for x in (2,5,8,12,12)], 3)
        self.assertEqual(selected, [1, 2])
        self.assertLess(report['selected_error'], report['original_error'])
        self.assertEqual(len(selected), 2)
        self.assertLess(selected[0], selected[1])

    def test_uniform_motion_and_static_images_keep_nominal_samples(self):
        frame = lambda x: np.roll(self.image, x, axis=1)
        selected, _ = choose_samples(frame(0), frame(12), [frame(x) for x in (2,4,6,8,10)], 3)
        self.assertEqual(selected, [1, 3])
        selected, report = choose_samples(self.image, self.image, [self.image]*5, 3)
        self.assertEqual(selected, [1, 3])
        self.assertFalse(report['changed'])

    def test_invalid_candidate_count_is_not_silently_retimed(self):
        with self.assertRaises(ValueError):
            choose_samples(self.image, self.image, [self.image]*4, 3)

    def test_batch_keeps_pair_boundaries_and_source_anchors(self):
        frames = [np.full((12, 12, 3), index, np.uint8) for index in range(9)]
        before = [frame.copy() for frame in frames]
        request = {'rife_executable': 'fixture', 'model_path': 'fixture'}
        def stream(command, shape, expected, selected):
            self.assertEqual(expected, 24)
            self.assertEqual(set(selected), {1,2,3,4,5,13,14,15,16,17})
            return {target: np.full(shape, source, np.uint8) for source,target in selected.items()}
        with tempfile.TemporaryDirectory() as directory, \
                patch('backend.motion_worker.supports_raw_output', return_value=True), \
                patch('backend.motion_worker.stream_frames', side_effect=stream), \
                patch('backend.motion_worker.choose_samples', return_value=([1,3], {'changed': False})):
            reports = []
            fixed = restore_batch(frames, 100, [(101,104),(105,108)], request, Path(directory), reports)
        self.assertEqual(set(fixed), {2,3,6,7})
        self.assertEqual([int(fixed[i][0,0,0]) for i in (2,3,6,7)], [2,4,14,16])
        self.assertEqual([r['span'] for r in reports], [[101,104],[105,108]])
        for original, current in zip(before, frames):
            np.testing.assert_array_equal(original, current)

    def test_png_runner_uses_same_interior_positions(self):
        frames = [np.full((12,12,3), index, np.uint8) for index in range(4)]
        request = {'rife_executable': 'fixture', 'model_path': 'fixture'}
        def run(command):
            target = Path(command[command.index('-o')+1])
            for index in range(12):
                Image.fromarray(np.full((12,12,3), index, np.uint8)).save(target/f'{index+1:08d}.png')
        with tempfile.TemporaryDirectory() as directory, \
                patch('backend.motion_worker.supports_raw_output', return_value=False), \
                patch('backend.motion_worker.run', side_effect=run), \
                patch('backend.motion_worker.choose_samples', return_value=([1,3], {})):
            fixed = restore_batch(frames, 0, [(0,3)], request, Path(directory))
        self.assertEqual([int(fixed[i][0,0,0]) for i in (1,2)], [2,4])
