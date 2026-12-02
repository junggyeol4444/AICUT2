import copy
import tempfile
import unittest
from pathlib import Path

from backend import pause_tightening, reference_learning
from backend.activity import audible_spans, busy_spans, sound_spans
from backend.subtitles import build_output_cues


def row(start, end, words):
    return {'start_sec': start, 'end_sec': end, 'text': ' '.join(w for w, _, _ in words),
            'words': [{'start': s, 'end': e, 'word': w} for w, s, e in words]}


ROWS = [row(10.0, 14.6, [('안녕', 10.0, 10.5), ('하세요', 10.5, 11.0), ('오늘은', 12.6, 13.1), ('게임', 13.2, 14.6)]),
        row(16.0, 18.0, [('시작', 16.0, 16.6), ('합니다', 16.6, 18.0)])]
PAUSES = {'median_sec': 0.2, 'p90_sec': 0.45}


class SettingsTest(unittest.TestCase):
    def test_target_and_limit_come_from_learned_pauses(self):
        self.assertEqual(pause_tightening.settings(PAUSES), (0.2, 0.45))
        self.assertEqual(pause_tightening.settings({'median_sec': 0.05}), (0.12, 0.4))
        self.assertEqual(pause_tightening.settings({'median_sec': 0.9, 'p90_sec': 2.0}), (0.6, 2.0))
        self.assertIsNone(pause_tightening.settings({'p90_sec': 0.4}))
        self.assertIsNone(pause_tightening.settings(None))


class SplitTest(unittest.TestCase):
    cut = {'source_start_sec': 10.0, 'source_end_sec': 18.0, 'pacing_mode': 'KEEP', 'scene_role': '인사'}

    def test_long_silent_pauses_are_cut_to_the_learned_length(self):
        pieces, removals, kept = pause_tightening.split_cut(self.cut, ROWS, 0.2, 0.45, [], [])
        # 11.0-12.6 (1.6 s) and 14.6-16.0 (1.4 s) are longer than 0.45 s; 0.1 s is left on each side.
        self.assertEqual(removals, [(11.1, 12.5), (14.7, 15.9)])
        self.assertEqual([(p['source_start_sec'], p['source_end_sec']) for p in pieces],
                         [(10.0, 11.1), (12.5, 14.7), (15.9, 18.0)])
        self.assertTrue(all(p['scene_role'] == '인사' and p['pacing_mode'] == 'KEEP' for p in pieces))
        self.assertEqual(kept, {'busy': 0, 'protected': 0, 'short_piece': 0})

    def test_pauses_with_measured_activity_or_too_short_pieces_are_kept(self):
        _, removals, kept = pause_tightening.split_cut(self.cut, ROWS, 0.2, 0.45, [11.8], [])
        self.assertEqual(removals, [(14.7, 15.9)])
        self.assertEqual(kept['busy'], 1)
        # A sound in the silence (a laugh, an effect) keeps it too.
        _, removals, kept = pause_tightening.split_cut(self.cut, ROWS, 0.2, 0.45, [], [], [(15.0, 15.25)])
        self.assertEqual((removals, kept['busy']), ([(11.1, 12.5)], 1))
        # Sound that runs on past a word's reported end, or starts before the next word's reported start,
        # is that speech: the pause is cut where it is heard (11.2-12.4), 0.1 s from each sound.
        _, removals, _ = pause_tightening.split_cut(self.cut, ROWS, 0.2, 0.45, [], [], [(10.75, 11.2), (12.4, 13.0)])
        self.assertEqual(removals, [(11.3, 12.3), (14.7, 15.9)])
        # Sound bridging the whole pause keeps it.
        _, removals, kept = pause_tightening.split_cut(self.cut, [ROWS[0]], 0.2, 0.45, [], [], [(10.5, 13.0)])
        self.assertEqual((removals, kept['busy']), ([], 1))
        # So does a sound too close to both words to tell whose it is (in a 0.55 s pause).
        close = [row(0.0, 2.5, [('하나', 0.0, 1.0), ('둘', 1.55, 2.5)])]
        cut = {'source_start_sec': 0.0, 'source_end_sec': 2.5, 'pacing_mode': 'KEEP'}
        _, removals, kept = pause_tightening.split_cut(cut, close, 0.12, 0.45, [], [], [(1.2, 1.3)])
        self.assertEqual((removals, kept['busy']), ([], 1))
        # A peak right at the next word is speech starting, not an event in the silence.
        _, removals, _ = pause_tightening.split_cut(self.cut, ROWS, 0.2, 0.45, [12.58], [])
        self.assertEqual(len(removals), 2)
        short = [row(0.0, 2.0, [('네', 0.0, 0.2), ('그래서', 1.5, 2.0)])]
        _, removals, kept = pause_tightening.split_cut(
            {'source_start_sec': 0.0, 'source_end_sec': 2.0, 'pacing_mode': 'KEEP'}, short, 0.2, 0.45, [], [])
        self.assertEqual((removals, kept['short_piece']), ([], 1))

    def test_rows_without_word_times_only_split_between_rows(self):
        rows = [{'start_sec': 10.0, 'end_sec': 14.6, 'text': 'a'}, {'start_sec': 16.0, 'end_sec': 18.0, 'text': 'b'}]
        _, removals, _ = pause_tightening.split_cut(self.cut, rows, 0.2, 0.45, [], [])
        self.assertEqual(removals, [(14.7, 15.9)])


class EpisodeTest(unittest.TestCase):
    def episode(self):
        return {'timeline': [{'source_start_sec': 10.0, 'source_end_sec': 18.0, 'pacing_mode': 'KEEP', 'scene_role': 'a'},
                             {'source_start_sec': 30.0, 'source_end_sec': 35.0, 'pacing_mode': 'KEEP', 'scene_role': 'b'}],
                'metadata': {}}

    def test_without_activity_measurement_nothing_is_cut(self):
        # Not measured, or measured before the fine sound edges were kept (activity-v2).
        for spans in (None, {'bursts': [], 'audible': []}):
            episode = self.episode()
            record = pause_tightening.tighten_episode(episode, ROWS, PAUSES, spans)
            self.assertFalse(record['applied'])
            self.assertIn('재지 않아', record['reason'])
            self.assertEqual(len(episode['timeline']), 2)

    def test_episode_record_and_cuts(self):
        episode = self.episode()
        record = pause_tightening.tighten_episode(episode, ROWS, PAUSES, {'bursts': [[20.0, 21.0, 20.5]], 'audible': [], 'sound': []})
        self.assertTrue(record['applied'])
        self.assertEqual(record['removed'], [[11.1, 12.5], [14.7, 15.9]])
        self.assertEqual(record['removed_sec'], 2.6)
        self.assertEqual(len(episode['timeline']), 4)
        self.assertEqual(episode['metadata']['pause_tightening'], record)
        # Applying again finds nothing more to shorten.
        again = pause_tightening.tighten_episode(episode, ROWS, PAUSES, {'bursts': [], 'audible': [], 'sound': []})
        self.assertEqual((again['removed'], len(episode['timeline'])), ([], 4))
        # No learned pauses: no record.
        pause_tightening.apply([episode], ROWS, {'rules': {}}, {'bursts': [], 'audible': [], 'sound': []})
        self.assertNotIn('pause_tightening', episode['metadata'])

    def test_mixed_long_form_keeps_its_records_in_step(self):
        episode = self.episode()
        episode['timeline'].insert(1, {'source_start_sec': 20.0, 'source_end_sec': 24.0, 'pacing_mode': 'KEEP',
                                       'scene_role': 'visual'})
        episode['metadata'] = {
            'mixed_timeline': [{'kind': 'speech', 'source_start_sec': 10.0, 'source_end_sec': 18.0},
                               {'kind': 'visual', 'source_start_sec': 20.0, 'source_end_sec': 24.0},
                               {'kind': 'speech', 'source_start_sec': 30.0, 'source_end_sec': 35.0}],
            # Reviewed visual support inside the second pause: that pause must stay.
            'mixed_visual_support': [{'existing_cut_index': 0, 'start_sec': 14.8, 'end_sec': 15.5,
                                      'source_cut_start_sec': 10.0, 'source_cut_end_sec': 18.0}]}
        record = pause_tightening.tighten_episode(episode, ROWS, PAUSES, {'bursts': [], 'audible': [], 'sound': []})
        self.assertEqual(record['removed'], [[11.1, 12.5]])
        self.assertEqual(record['kept_long_pauses']['protected'], 1)
        timeline, metadata = episode['timeline'], episode['metadata']
        self.assertEqual([(c['source_start_sec'], c['source_end_sec']) for c in timeline],
                         [(10.0, 11.1), (12.5, 18.0), (20.0, 24.0), (30.0, 35.0)])
        self.assertEqual([(s['kind'], s['source_start_sec'], s['source_end_sec']) for s in metadata['mixed_timeline']],
                         [('speech', 10.0, 11.1), ('speech', 12.5, 18.0), ('visual', 20.0, 24.0), ('speech', 30.0, 35.0)])
        support = metadata['mixed_visual_support'][0]
        self.assertEqual((support['existing_cut_index'], support['source_cut_start_sec'], support['source_cut_end_sec']),
                         (1, 12.5, 18.0))
        from backend.episode_edit_worker import validate_mixed_support
        metadata['mixed_visual_support_review'] = {'decision': 'APPROVE'}
        validate_mixed_support(metadata, timeline)

    def test_subtitles_follow_the_split_cuts(self):
        episode = self.episode()
        pause_tightening.tighten_episode(episode, ROWS, PAUSES, {'bursts': [], 'audible': [], 'sound': []})
        cuts = [{**cut, 'sequence_order': index} for index, cut in enumerate(episode['timeline'])]
        transcript = [{'start_sec': r['start_sec'], 'end_sec': r['end_sec'], 'text': r['text'],
                       'words': [{'start_sec': w['start'], 'end_sec': w['end'], 'word': w['word']} for w in r['words']]}
                      for r in ROWS]
        cues, duration = build_output_cues(cuts, transcript)
        self.assertAlmostEqual(duration, 8.0 - 2.6 + 5.0, places=6)
        # '오늘은' starts 0.1 s into the second piece (output 1.1 + 0.1 = 1.2 s).
        first = next(cue for cue in cues if cue['text'].startswith('오늘은'))
        self.assertAlmostEqual(first['start_sec'], 1.2, places=6)
        self.assertFalse(any(cue['text'].startswith('안녕') and cue['end_sec'] > 1.1 + 1e-9 for cue in cues))


class LearnedPausesTest(unittest.TestCase):
    def style(self, rules=None):
        return {'name': 's', 'category': '게임', 'rules': rules or {},
                'reference_learning': [{'parts': {'speech': {'pause_sec': {'median': 0.21, 'p90': 0.42},
                                                             'long_pause_share': 0.04}}}]}

    def test_learned_pauses_travel_with_the_style_unless_the_user_wrote_the_tempo_rule(self):
        applied = reference_learning.apply(self.style())
        self.assertEqual(applied['learned_from_videos']['pauses'], {'median_sec': 0.21, 'p90_sec': 0.42})
        self.assertTrue(any('실제로 줄입니다' in line for line in reference_learning.describe(self.style())))
        own = self.style({'학습한 컷 템포': '말 사이 공백은 그대로 둔다.'})
        self.assertNotIn('pauses', reference_learning.apply(own)['learned_from_videos'])
        self.assertTrue(any('줄이지 않습니다' in line for line in reference_learning.describe(own)))


class BusySpansTest(unittest.TestCase):
    def test_every_burst_is_kept_with_its_peak(self):
        picture = [(index / 4, 30.0 if index in (40, 400) else 1.0) for index in range(1, 600)]
        spans = busy_spans(picture, [])
        self.assertEqual([span[2] for span in spans], [10.0, 100.0])
        self.assertTrue(all(span[0] < span[2] <= span[1] for span in spans))

    def test_audible_means_clearly_above_the_quiet_level_around(self):
        # Room tone at -60 dB, speech at -20 dB from 5 s to 8 s, one effect at 20 s, then a steady -35 dB bed
        # from 40 s to 100 s. The bed counts as audible only while silence is still in the 15 s look-back.
        sound = [(index / 4 + 0.125, -20.0 if 5 <= index / 4 < 8 else -25.0 if index == 80 else -60.0)
                 for index in range(0, 160)]
        sound += [(40 + index / 4 + 0.125, -35.0) for index in range(0, 240)]
        self.assertEqual(audible_spans(sound), [[5.0, 8.0], [20.0, 20.25], [40.0, 52.0]])

    def test_sound_edges_are_kept_every_fifty_milliseconds_at_six_db(self):
        # Room tone at -60 dB; a soft start at -52 dB (8 dB over: sound) from 5.0 s, speech at -25 dB from 5.2 s
        # to 6.0 s, a -57 dB rustle (3 dB over: not sound) at 7.0 s.
        def level(time):
            return -25.0 if 5.2 <= time < 6.0 else -52.0 if 5.0 <= time < 5.2 else -57.0 if 7.0 <= time < 7.1 else -60.0
        fine = [(round(index * 0.05 + 0.025, 3), level(index * 0.05)) for index in range(0, 300)]
        self.assertEqual(sound_spans(fine), [[5.0, 6.0]])


class DatabaseTest(unittest.TestCase):
    def test_spans_are_stored_with_the_measurement(self):
        from backend.database import Database
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / 'aicut.db')
            database.initialize()
            project_id = database.create_project({'file_path': str(Path(directory) / 'source.mp4')})['project_id']
            database.set_media_info(project_id, {'duration_sec': 60, 'audio_tracks': 1, 'frame_rate': 30})
            self.assertIsNone(database.activity_spans(project_id))
            self.assertNotIn('activity_spans', database.analysis_input(project_id))
            database.save_activity(project_id, {'version': 'activity-v3', 'leads': [],
                                                'summary': {'busy_spans': [[1.0, 2.0, 1.5]], 'audible_spans': [[3.0, 4.0]],
                                                            'sound_spans': [[3.0, 4.1]]}})
            spans = {'bursts': [[1.0, 2.0, 1.5]], 'audible': [[3.0, 4.0]], 'sound': [[3.0, 4.1]]}
            self.assertEqual(database.activity_spans(project_id), spans)
            self.assertEqual(database.analysis_input(project_id)['activity_spans'], spans)
            # Measured with nothing found: empty lists still mean 'measured'.
            database.save_activity(project_id, {'version': 'activity-v3', 'leads': [],
                                                'summary': {'busy_spans': [], 'audible_spans': [], 'sound_spans': []}})
            self.assertEqual(database.analysis_input(project_id)['activity_spans'],
                             {'bursts': [], 'audible': [], 'sound': []})
            # Measured before the fine sound edges were kept: not usable for cutting pauses.
            database.save_activity(project_id, {'version': 'activity-v2', 'leads': [],
                                                'summary': {'busy_spans': [], 'audible_spans': []}})
            self.assertIsNone(database.activity_spans(project_id))
            database.save_activity(project_id, {'version': 'activity-v2', 'leads': [], 'summary': {}})
            self.assertIsNone(database.activity_spans(project_id))


if __name__ == '__main__':
    unittest.main()
