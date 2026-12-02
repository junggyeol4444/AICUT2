"""Cut tempo learned from finished videos, applied as jump cuts between transcript rows."""
import copy
import unittest

from backend import pause_tightening, reference_learning
from backend.pause_tightening import tempo_episode


def rows_every_three_seconds(count=10):
    # Row i is spoken 3i .. 3i+2.3 s: 0.7 s of silence between rows.
    return [{'start_sec': 3.0 * i, 'end_sec': 3.0 * i + 2.3, 'text': f'문장 {i}'} for i in range(count)]


PAUSES = {'median_sec': 0.3, 'p90_sec': 1.0}     # target 0.3 s (0.15 s each side), limit 1.0 s
TEMPO = {'content_cuts_per_minute': 6.0, 'short_shot_sec': 1.0}
QUIET = {'bursts': [], 'audible': [], 'sound': []}


def episode(*cuts, **metadata):
    return {'timeline': [{'source_start_sec': start, 'source_end_sec': end, 'pacing_mode': 'KEEP'}
                         for start, end in cuts], 'metadata': dict(metadata)}


def spans(item):
    return [(cut['source_start_sec'], cut['source_end_sec']) for cut in item['timeline']]


class TempoTest(unittest.TestCase):
    def test_long_shots_get_jump_cuts_between_rows_until_the_learned_rate(self):
        item = episode((0.0, 30.0))
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES, TEMPO, QUIET)
        # 30 s at 6 cuts a minute is 3 cuts. The longest shot is split nearest its middle each time:
        # 0-30 at 14.45-14.85, then 14.85-30 at 23.45-23.85, then 0-14.45 at 8.45-8.85.
        self.assertEqual(record['added'], [[8.45, 8.85], [14.45, 14.85], [23.45, 23.85]])
        self.assertEqual(spans(item), [(0.0, 8.45), (8.85, 14.45), (14.85, 23.45), (23.85, 30.0)])
        self.assertEqual((record['before_cuts'], record['goal_cuts'], record['after_cuts']), (0, 3, 3))
        self.assertEqual((record['removed_sec'], record['after_cuts_per_minute']), (1.2, 6.25))
        self.assertNotIn('reason', record)
        self.assertEqual(item['metadata']['cut_tempo'], record)

    def test_pauses_inside_a_row_or_with_activity_are_not_cut(self):
        words = [{'start': 3.0 * i, 'end': 3.0 * i + 2.3} for i in range(10)]
        one_row = [{'start_sec': 0.0, 'end_sec': 29.3, 'text': '긴 문장', 'words': words}]
        item = episode((0.0, 30.0))
        record = tempo_episode(item, one_row, PAUSES, TEMPO, QUIET)
        self.assertEqual((record['added'], spans(item)), ([], [(0.0, 30.0)]))
        self.assertIn('학습한 영상보다 컷이 적습니다', record['reason'])
        # A loudness burst in the middle pause moves the cut to the next nearest pause between rows.
        item = episode((0.0, 30.0))
        busy = {'bursts': [[14.4, 14.9, 14.65]], 'audible': [], 'sound': []}
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES, {**TEMPO, 'content_cuts_per_minute': 2.5}, busy)
        self.assertEqual(record['added'], [[17.45, 17.85]])

    def test_cuts_follow_the_measured_sound_not_the_word_times(self):
        # The speech is heard 0.1 s past each row's reported end: the pause is 3i+2.4 .. 3i+3.0.
        heard = {'bursts': [], 'audible': [], 'sound': [[3.0 * i, 3.0 * i + 2.4] for i in range(10)]}
        item = episode((0.0, 30.0))
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES, {'content_cuts_per_minute': 2.5}, heard)
        self.assertEqual(record['added'], [[14.55, 14.85]])   # 0.15 s (half the learned pause) from each sound

    def test_edits_that_already_cut_often_enough_or_have_only_short_shots_stay(self):
        item = episode((0.0, 7.0), (8.0, 15.0), (16.0, 23.0), (24.0, 30.0))
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES, TEMPO, QUIET)
        self.assertEqual((record['before_cuts'], record['goal_cuts'], record['added']), (3, 3, []))
        self.assertEqual(len(item['timeline']), 4)
        # At 2 cuts a minute the average shot is 30 s: a 30 s shot is not longer, so nothing is added.
        item = episode((0.0, 30.0))
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES, {'content_cuts_per_minute': 2.0}, QUIET)
        self.assertEqual((record['goal_cuts'], record['added']), (1, []))
        self.assertIn('reason', record)

    def test_pieces_stay_as_long_as_the_measured_short_shots(self):
        item = episode((0.0, 30.0))
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES,
                               {'content_cuts_per_minute': 60.0, 'short_shot_sec': 5.0}, QUIET)
        lengths = [end - start for start, end in spans(item)]
        self.assertTrue(record['added'])
        self.assertGreaterEqual(min(lengths), 5.0)

    def test_nothing_is_added_without_measurement_or_learned_values(self):
        item = episode((0.0, 30.0))
        record = tempo_episode(item, rows_every_three_seconds(), PAUSES, TEMPO, None)
        self.assertFalse(record['applied'])
        self.assertEqual(spans(item), [(0.0, 30.0)])
        for pauses, tempo in ((None, TEMPO), (PAUSES, None), (PAUSES, {'content_cuts_per_minute': 0})):
            item = episode((0.0, 30.0), cut_tempo={'stale': True})
            self.assertIsNone(tempo_episode(item, rows_every_three_seconds(), pauses, tempo, QUIET))
            self.assertNotIn('cut_tempo', item['metadata'])

    def test_mixed_long_form_records_follow_the_new_pieces(self):
        rows = rows_every_three_seconds()
        item = episode((0.0, 30.0), (40.0, 44.0))
        item['metadata']['mixed_timeline'] = [{'kind': 'speech', 'source_start_sec': 0.0, 'source_end_sec': 30.0},
                                              {'kind': 'visual', 'source_start_sec': 40.0, 'source_end_sec': 44.0}]
        item['metadata']['mixed_visual_support'] = [{'existing_cut_index': 1, 'start_sec': 40.5, 'end_sec': 43.0}]
        tempo_episode(item, rows, PAUSES, {'content_cuts_per_minute': 6.0}, QUIET)
        sequence = item['metadata']['mixed_timeline']
        self.assertEqual(len(sequence), len(item['timeline']))
        self.assertEqual([(entry['source_start_sec'], entry['source_end_sec']) for entry in sequence], spans(item))
        self.assertEqual(sequence[-1]['kind'], 'visual')
        self.assertEqual(item['metadata']['mixed_visual_support'][0]['existing_cut_index'], len(item['timeline']) - 1)
        # The visual-only cut is never split.
        self.assertEqual(spans(item)[-1], (40.0, 44.0))

    def test_apply_shortens_long_pauses_first_then_adds_cuts(self):
        rows = rows_every_three_seconds()
        rows[5] = {**rows[5], 'start_sec': 16.5}     # 2.2 s of silence before row 5: longer than the 1.0 s limit
        item = episode((0.0, 30.0))
        style = {'learned_from_videos': {'pauses': PAUSES, 'tempo': TEMPO}}
        pause_tightening.apply([item], rows, style, QUIET)
        self.assertEqual(item['metadata']['pause_tightening']['removed'], [[14.45, 16.35]])
        tempo = item['metadata']['cut_tempo']
        self.assertEqual((tempo['before_cuts'], tempo['after_cuts']), (1, tempo['goal_cuts']))
        self.assertEqual(len(item['timeline']), tempo['after_cuts'] + 1)


class LearnTest(unittest.TestCase):
    def style(self, rules=None, speech=True):
        parts = {'cuts': {'cuts_per_minute': 12.0, 'shot_length_sec': {'median': 4.0, 'p10': 1.2},
                          'per_minute': {'hard': 2.0, 'jump': 3.0, 'punch_in': 5.0, 'flash': 1.0, 'dissolve': 0.5}}}
        if speech:
            parts['speech'] = {'pause_sec': {'median': 0.3, 'p90': 0.9}, 'long_pause_share': 0.1}
        return {'name': '빠른 편집', 'rules': rules or {}, 'reference_learning': [{'parts': parts}]}

    def test_content_cuts_are_learned_without_punch_ins_and_flashes(self):
        used = reference_learning.apply(self.style())
        self.assertEqual(used['learned_from_videos']['tempo'], {'content_cuts_per_minute': 5.5, 'short_shot_sec': 1.2})
        line = next(line for line in reference_learning.describe(self.style()) if line.startswith('컷 템포'))
        self.assertIn('분당 5.5회', line)
        self.assertIn('평균 장면 길이 10.9초', line)
        self.assertIn('1.2초 이상', line)

    def test_the_users_own_tempo_rule_wins_and_tempo_needs_measured_pauses(self):
        own = self.style(rules={reference_learning.TEMPO_RULE: '천천히 자른다.'})
        self.assertNotIn('tempo', reference_learning.apply(own)['learned_from_videos'])
        no_speech = self.style(speech=False)
        self.assertIn('tempo', reference_learning.apply(no_speech)['learned_from_videos'])
        self.assertTrue(any('규칙 문장으로만 전합니다' in line for line in reference_learning.describe(no_speech)))
        item = episode((0.0, 30.0))
        pause_tightening.apply([item], rows_every_three_seconds(), reference_learning.apply(no_speech), QUIET)
        self.assertNotIn('cut_tempo', item['metadata'])


if __name__ == '__main__':
    unittest.main()
