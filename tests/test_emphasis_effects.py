"""A sound effect on the line the subtitle emphasis is on plays as the emphasized phrase shows."""
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.local_ai import apply_editing_style
from backend.subtitles import build_output_cues, default_subtitle_style, phrase_onset_sec, write_ass_subtitles

SOUND = {'name': '띠링', 'description': '핵심 말이 나올 때', 'path': '/sounds/ding.wav', 'gain_db': -6.0,
         'duration_sec': 0.4}
WORDS = [{'word': '레벨', 'start_sec': 11.0, 'end_sec': 11.3}, {'word': '3', 'start_sec': 11.3, 'end_sec': 11.5},
         {'word': '클리어했어요', 'start_sec': 11.6, 'end_sec': 12.0}]


def style():
    return {'name': '강조 효과음', 'render_settings': {
        'subtitle_emphasis': {'color': '#FFD400', 'scale_percent': 100.0}, 'sound_effects': [SOUND]}}


class PhraseOnsetTests(unittest.TestCase):
    row = {'start_sec': 11.0, 'end_sec': 12.0, 'text': '레벨 3 클리어했어요', 'words': WORDS}

    def test_the_phrase_shows_when_its_first_word_is_spoken(self):
        self.assertEqual(phrase_onset_sec(self.row, '클리어했어요', 10.0, 14.0), 11.6)
        self.assertEqual(phrase_onset_sec(self.row, '3 클리어', 10.0, 14.0), 11.3)
        self.assertEqual(phrase_onset_sec(self.row, '레벨', 11.2, 14.0), 11.2)  # word already under way at the cut

    def test_a_line_without_word_times_shows_whole(self):
        row = {k: v for k, v in self.row.items() if k != 'words'}
        self.assertEqual(phrase_onset_sec(row, '클리어했어요', 10.0, 14.0), 11.0)

    def test_a_phrase_no_displayed_line_holds_has_no_moment(self):
        # Four characters a line: '레벨 3' and '클리어했어요' never share one line.
        self.assertIsNone(phrase_onset_sec(self.row, '3 클리어', 10.0, 14.0, max_phrase_characters=4))
        self.assertIsNone(phrase_onset_sec(self.row, '없는 말', 10.0, 14.0))


class PlanTests(unittest.TestCase):
    cuts = [{'source_start_sec': 0.0, 'source_end_sec': 4.0}, {'source_start_sec': 10.0, 'source_end_sec': 14.0}]
    rows = [{'start_sec': 1.0, 'end_sec': 2.5, 'text': '다람쥐가 갑자기 나타났어요',
             'words': [{'word': '다람쥐가', 'start_sec': 1.0, 'end_sec': 1.5},
                       {'word': '갑자기', 'start_sec': 1.6, 'end_sec': 2.0},
                       {'word': '나타났어요', 'start_sec': 2.0, 'end_sec': 2.5}]},
            {'start_sec': 11.0, 'end_sec': 12.0, 'text': '레벨 3 클리어했어요', 'words': WORDS}]

    def plan(self, emphasis, sounds):
        manifest = {'episodes': [{'metadata': {}, 'timeline': [dict(cut) for cut in self.cuts]}]}
        seen = {}

        def chat(model, instruction, payload, schema=None, **_):
            seen.update(instruction=instruction)
            return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                    'subtitle_emphasis': emphasis, 'sound_effects': sounds}
        with patch('backend.local_ai.chat', side_effect=chat):
            apply_editing_style('model', manifest, self.rows, style(), [], 30.0, 20.0)
        return manifest['episodes'][0], seen['instruction']

    def test_an_effect_on_the_emphasized_line_moves_to_the_phrase(self):
        episode, instruction = self.plan(
            [{'cut_index': 1, 'anchor_index': 0, 'phrase': '클리어했어요', 'reason': '목표 달성'}],
            [{'asset_index': 0, 'cut_index': 0, 'anchor_index': 0, 'reason': '다람쥐 등장'},
             {'asset_index': 0, 'cut_index': 1, 'anchor_index': 0, 'reason': '클리어 순간'}])
        self.assertIn('plays as\nthe emphasized phrase shows on screen', instruction)
        cues = episode['metadata']['style_edit_plan']['sound_effect_cues']
        self.assertEqual([round(cue['start_sec'], 6) for cue in cues], [1.0, 5.6])  # cut 2 starts at 4.0 s
        self.assertEqual([cue.get('with_subtitle_emphasis') for cue in cues], [None, '클리어했어요'])

    def test_the_effect_and_the_emphasis_colour_start_on_the_same_output_moment(self):
        episode, _ = self.plan(
            [{'cut_index': 1, 'anchor_index': 0, 'phrase': '클리어했어요', 'reason': '목표 달성'}],
            [{'asset_index': 0, 'cut_index': 1, 'anchor_index': 0, 'reason': '클리어 순간'}])
        cue = episode['metadata']['style_edit_plan']['sound_effect_cues'][0]
        timeline = [{**cut, 'sequence_order': i, 'cut_id': f'c{i}'} for i, cut in enumerate(self.cuts)]
        lines, duration = build_output_cues(timeline, self.rows, frame_rate=30.0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'subtitles.ass'
            write_ass_subtitles(lines, default_subtitle_style(1080), path, duration,
                                emphasis={'color': '#FFD400', 'scale_percent': 100.0,
                                          'items': episode['metadata']['style_edit_plan']['subtitle_emphasis']})
            shown = [line for line in path.read_text(encoding='utf-8').splitlines()
                     if line.startswith('Dialogue:') and re.search(r'\\1c&H00D4FF&\}클', line.split('{\\alpha&HFF&}')[0])]
        self.assertTrue(shown)
        start = shown[0].split(',')[1]
        self.assertEqual(start, '0:00:05.60')
        self.assertAlmostEqual(cue['start_sec'], 5.6, places=6)

    def test_an_effect_on_another_line_or_a_cut_start_stays_where_it_was(self):
        episode, _ = self.plan(
            [{'cut_index': 0, 'anchor_index': 0, 'phrase': '나타났어요', 'reason': '놀람'}],
            [{'asset_index': 0, 'cut_index': 1, 'anchor_index': 0, 'reason': '클리어'}])
        cue = episode['metadata']['style_edit_plan']['sound_effect_cues'][0]
        self.assertAlmostEqual(cue['start_sec'], 5.0, places=6)
        self.assertNotIn('with_subtitle_emphasis', cue)


if __name__ == '__main__':
    unittest.main()
