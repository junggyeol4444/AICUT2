import random
import unittest
from backend.motion_analysis import propose_repairs


class MotionAnalysisTest(unittest.TestCase):
    def test_no_interpolation_for_static_or_uniform_motion(self):
        for changes in ([0]*180, [8]*180, [0.01]*180):
            self.assertEqual(propose_repairs(changes)['spans'], [])
        rng = random.Random(31)
        changes = [__import__('math').exp(rng.gauss(2, .05)) for _ in range(600)]
        self.assertEqual(propose_repairs(changes)['spans'], [])

    def test_only_interior_held_frames_are_proposed(self):
        changes = [8, .1, .1, 9, 8, .12, 8, 9]*20
        spans = propose_repairs(changes)['spans']
        self.assertIn([1, 4], spans)
        self.assertIn([5, 7], spans)
        for left, right in spans:
            self.assertTrue(all(changes[i] < 1 for i in range(left, right-1)))
            self.assertGreater(changes[left-1], 1)
            self.assertGreater(changes[right-1], 1)

    def test_long_pause_and_hard_scene_change_are_preserved(self):
        changes = [8, .1, .1, 9, 8, .12, 8, 9]*20
        pause = len(changes)
        changes += [.1]*60 + [8, 8, .1, 200] + [8]*10
        spans = propose_repairs(changes)['spans']
        self.assertTrue(spans)
        self.assertFalse(any(left >= pause for left, right in spans))

    def test_open_ended_holds_are_preserved(self):
        changes = [.1]*3 + [8, .1, 9]*20 + [.1]*3
        spans = propose_repairs(changes)['spans']
        self.assertTrue(all(left > 0 and right < len(changes) for left, right in spans))

    def test_invalid_measurement_fails(self):
        for bad in (-1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                propose_repairs([1, bad, 2])

    def test_switching_off_clears_saved_repair_for_render_only(self):
        from backend.environment import merge_run_options
        saved = {'motion_repair': {'model_path': 'previous'}}
        result = merge_run_options(saved, {}, {}, render_only=True)
        self.assertNotIn('motion_repair', result)
        current = {'motion_repair': {'model_path': 'selected'}}
        result = merge_run_options(saved, current, {}, render_only=True)
        self.assertEqual(result['motion_repair']['model_path'], 'selected')
