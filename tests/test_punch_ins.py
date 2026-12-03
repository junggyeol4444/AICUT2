"""Punch-ins between jump cuts at the rate the measured videos changed the framing."""
import unittest
from unittest.mock import patch

from backend import pause_tightening, reference_learning as rl
from backend.local_ai import apply_editing_style
from backend.pause_tightening import punch_in_episode


def episode(*cuts, **metadata):
    return {'timeline': [{'source_start_sec': start, 'source_end_sec': end, 'pacing_mode': 'KEEP'} for start, end in cuts],
            'metadata': dict(metadata)}


def zoomed(item):
    return [index for index, cut in enumerate(item['timeline']) if (cut.get('visual_effect') or {}).get('type') == 'zoom']


class PunchInTests(unittest.TestCase):
    # One talking scene cut at 4 pauses (5 pieces), a different scene, then another of 3 pieces: 60 s in all.
    CUTS = ((0.0, 10.0), (10.4, 20.0), (20.5, 30.0), (30.3, 36.0), (36.4, 40.0), (100.0, 110.0), (110.5, 115.0),
            (115.3, 120.0))

    def test_every_second_piece_of_a_scene_is_zoomed_evenly_up_to_the_learned_rate(self):
        item = episode(*self.CUTS)
        record = punch_in_episode(item, {'per_minute': 4.0, 'zoom': 1.25})
        # 4 changes a minute over 57.6 s: 4 changes. Candidates: pieces 1 and 3 of the first scene and piece 6 of the
        # second (each inside its scene: zoom in and out, 2 changes); two of them, taken evenly over the edit.
        self.assertEqual((record['goal_changes'], record['changes']), (4, 4))
        self.assertEqual(zoomed(item), [1, 6])
        self.assertEqual(item['timeline'][1]['visual_effect'], {'type': 'zoom', 'ratio': 1.25, 'reason': '학습한 확대 컷 템포'})
        self.assertEqual(record['zoomed'], [[10.4, 20.0], [110.5, 115.0]])
        self.assertNotIn('reason', record)

    def test_short_pieces_and_separate_scenes_are_left_wide(self):
        item = episode((0.0, 10.0), (10.4, 10.9), (11.2, 20.0), (40.0, 50.0))
        record = punch_in_episode(item, {'per_minute': 6.0, 'zoom': 1.3})
        # The 0.5 s piece is too short; the piece at 40 s starts another scene. Only piece 2 is left... it is
        # the third piece of its run, so nothing is zoomed.
        self.assertEqual((zoomed(item), record['changes']), ([], 0))
        self.assertIn('확대가 적습니다', record['reason'])

    def test_nothing_without_learned_values(self):
        for punch_ins in (None, {'per_minute': 0, 'zoom': 1.2}, {'per_minute': 3.0, 'zoom': 1.0}, {'per_minute': 3.0}):
            item = episode(*self.CUTS, punch_in_tempo={'stale': True})
            self.assertIsNone(punch_in_episode(item, punch_ins))
            self.assertEqual((zoomed(item), 'punch_in_tempo' in item['metadata']), ([], False))

    def test_visual_only_pieces_of_a_mixed_long_form_are_not_zoomed(self):
        item = episode((0.0, 10.0), (10.4, 20.0), (20.5, 30.0))
        item['metadata']['mixed_timeline'] = [{'kind': 'speech'}, {'kind': 'visual'}, {'kind': 'speech'}]
        punch_in_episode(item, {'per_minute': 6.0, 'zoom': 1.2})
        self.assertEqual(zoomed(item), [])


class LearnTests(unittest.TestCase):
    def style(self, **extra):
        cuts = {'cuts_per_minute': 10.0, 'shot_length_sec': {'median': 5.0, 'p10': 1.5},
                'per_minute': {'hard': 2.0, 'jump': 4.0, 'punch_in': 2.0, 'punch_out': 1.5}, 'punch_in_zoom': {'median': 1.62}}
        return {'name': 's', 'reference_learning': [{'parts': {'cuts': cuts}}], **extra}

    def test_learned_from_punch_ins_and_outs_unless_the_user_set_zoom(self):
        used = rl.apply(self.style())
        self.assertEqual(used['learned_from_videos']['punch_ins'], {'per_minute': 3.5, 'zoom': 1.5})
        self.assertTrue(any(line.startswith('확대 컷: 같은 장면이 점프 컷으로') for line in rl.describe(self.style())))
        self.assertNotIn('punch_ins', rl.apply(self.style(render_settings={'zoom_ratio': 1.1}))['learned_from_videos'])
        own = self.style(rules={rl.PUNCH_RULE: '확대는 하지 않는다.'})
        self.assertNotIn('punch_ins', rl.apply(own)['learned_from_videos'])

    def test_the_effect_planner_does_not_add_a_second_set_of_zooms(self):
        used = rl.apply(self.style())
        item = episode((0.0, 10.0), (10.4, 20.0), (20.5, 30.0))
        pause_tightening.apply([item], [], used, None)
        self.assertEqual(zoomed(item), [1])
        seen = {}

        def chat(model, instruction, payload, schema=None, **_):
            seen['schema'] = schema
            return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': []}
        rows = [{'start_sec': 1.0, 'end_sec': 2.0, 'text': '안녕하세요'}]
        with patch('backend.local_ai.chat', side_effect=chat):
            apply_editing_style('model', {'episodes': [item]}, rows, used, [], 30.0, 40.0)
        if seen:
            self.assertEqual(seen['schema']['properties']['zoom_cuts'].get('maxItems'), 0)
        self.assertEqual(zoomed(item), [1])
        self.assertEqual(item['timeline'][1]['visual_effect']['ratio'], 1.5)


if __name__ == '__main__':
    unittest.main()
