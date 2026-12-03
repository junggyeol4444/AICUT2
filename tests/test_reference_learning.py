"""Using values measured in finished videos when a style edits (C3)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import reference_learning as rl
from backend.database import Database
from backend.editing_styles import remove_reference_video, save_style, selected_style
from backend.local_ai import apply_editing_style, editing_style_signature, style_cut_evidence
from backend.subtitles import AssStyle, write_ass_subtitles


def entry(job_id, *, cuts_per_minute=12.0, zoom=1.3, punch=1.0, glyph=0.04, fill='#FFFFFF', share=0.3, at_cut=0.5):
    return {'job_id': job_id, 'source': {'kind': 'youtube', 'value': 'https://www.youtube.com/watch?v=abcdefghijk'},
            'measured_at': '2026-12-02T00:00:00+00:00', 'video': {'width': 1920, 'height': 1080, 'read_height': 1080},
            'parts': {
                'cuts': {'cuts_per_minute': cuts_per_minute, 'shot_length_sec': {'median': 3.0, 'p10': 0.9},
                         'per_minute': {'hard': 8.0, 'jump': 3.0, 'punch_in': punch, 'dissolve': 0.5},
                         'punch_in_zoom': {'median': zoom}, 'gradual_sec': {'dissolve': 0.6}},
                'speech': {'pause_sec': {'median': 0.2}, 'long_pause_share': 0.05, 'cuts_inside_words_share': 0.1},
                'captions': {'speech_captions': {'band': 'bottom', 'bottom_margin': 0.08, 'top': 0.85,
                                                 'glyph_height_ratio': glyph, 'characters': {'median': 11, 'p90': 18},
                                                 'duration_sec': {'median': 2.2}, 'start_after_speech_sec': {'median': 0.1},
                                                 'look': {'kind': 'outline', 'fill_color': fill, 'outline_color': '#000000',
                                                          'outline_px': 4},
                                                 'emphasis': {'share': share, 'colors': {'#FFFF00': 5}, 'examples': ['대박']}},
                             'other_captions': {'per_minute': 1.0, 'band': 'top'}},
                'sound_effects': {'per_minute': 3.0, 'at_cut_share': at_cut, 'at_caption_share': 0.3,
                                  'kinds': {'휘익(바람 가르는 소리)': 4}}}}


class ProfileTests(unittest.TestCase):
    def test_medians_settings_and_rules(self):
        style = {'name': '○○님', 'category': '게임', 'rules': {},
                 'reference_learning': [entry('a', cuts_per_minute=10.0, zoom=1.2), entry('b', cuts_per_minute=14.0, zoom=1.4)]}
        profile = rl.learned_profile(style)
        self.assertEqual((profile['videos'], profile['cuts']['cuts_per_minute'], profile['cuts']['punch_in_zoom']), (2, 12.0, 1.3))
        subtitle = rl.subtitle_style_from(profile)
        self.assertEqual((subtitle['font_size'], subtitle['alignment'], subtitle['margin_v']), (70, 2, 86))
        self.assertEqual((subtitle['primary_color'], subtitle['outline_color'], subtitle['outline']), ('&H00FFFFFF', '&H00000000', 4.0))
        self.assertEqual(subtitle['max_phrase_characters'], 21)
        AssStyle.from_dict(subtitle)
        self.assertEqual(rl.render_defaults_from(profile), {
            'zoom_ratio': 1.3, 'cross_transition': {'type': 'cross_dissolve', 'duration_sec': 0.6},
            'subtitle_emphasis': {'color': '#FFFF00', 'scale_percent': 100.0}})
        rules = rl.rules_from(profile)
        self.assertIn('분당 컷 12회', rules['학습한 컷 템포'])
        self.assertIn('점프 컷을 분당 3회', rules['학습한 컷 템포'])
        self.assertIn('0.2초로 줄인다', rules['학습한 컷 템포'])
        self.assertIn('1.3배', rules['학습한 확대 컷'])
        self.assertIn('디졸브 분당 0.5회', rules['학습한 화면 전환'])
        self.assertIn('30% 정도에서 핵심 단어', rules['학습한 자막'])
        self.assertIn('컷이 바뀌는 순간 50%', rules['학습한 효과음'])

    def test_user_settings_win_and_plain_styles_are_untouched(self):
        plain = {'name': 'x', 'category': '게임', 'rules': {'컷': '빠르게'}}
        self.assertIs(rl.apply(plain), plain)
        own_subtitle = {'font_name': 'Nanum', 'font_size': 40, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
                        'margin_v': 30}
        style = {'name': 'x', 'category': '게임', 'rules': {'학습한 컷 템포': '내 규칙'}, 'subtitle_style': own_subtitle,
                 'render_settings': {'zoom_ratio': 1.1}, 'reference_learning': [entry('a')]}
        used = rl.apply(style)
        self.assertEqual(used['rules']['학습한 컷 템포'], '내 규칙')
        self.assertIn('학습한 자막', used['rules'])
        self.assertEqual(used['subtitle_style'], own_subtitle)
        self.assertEqual(used['render_settings']['zoom_ratio'], 1.1)
        self.assertEqual(used['render_settings']['cross_transition']['type'], 'cross_dissolve')
        self.assertEqual(used['learned_from_videos'], {'videos': 1, 'effects_at_cuts': True, 'effects_at_captions': 0.3})
        lines = rl.describe(style)
        self.assertTrue(any('직접 쓴 규칙이 우선' in line for line in lines))
        self.assertTrue(any('확대 배율 1.3배: 직접 정한 값이 있어 쓰지 않음' in line for line in lines))
        self.assertTrue(any('효과음 파일이 없어' in line for line in lines))
        # The other captions were measured without a look here, so none are made.
        self.assertTrue(any('화면 자막(리액션·설명 글자)' in line and '만들지 않습니다' in line for line in lines))
        self.assertEqual(rl.describe(plain), [])

    def test_box_and_plain_caption_looks(self):
        box = entry('a')
        box['parts']['captions']['speech_captions']['look'] = {'kind': 'box', 'fill_color': '#000000', 'box_color': '#FFFF00'}
        subtitle = rl.subtitle_style_from(rl.learned_profile({'reference_learning': [box]}))
        self.assertEqual((subtitle['box'], subtitle['outline_color'], subtitle['primary_color']), (True, '&H0000FFFF', '&H00000000'))
        with tempfile.TemporaryDirectory() as folder:
            path = write_ass_subtitles([{'start_sec': 0, 'end_sec': 1, 'text': '상자'}], subtitle, Path(folder) / 'a.ass', 1.0,
                                       1920, 1080)
            line = next(row for row in Path(path).read_text(encoding='utf-8-sig').splitlines() if row.startswith('Style:'))
            self.assertEqual(line.split(',')[13], '3')
        plain = entry('a')
        plain['parts']['captions']['speech_captions']['look'] = {'kind': 'plain', 'fill_color': '#FFFFFF'}
        subtitle = rl.subtitle_style_from(rl.learned_profile({'reference_learning': [plain]}))
        self.assertEqual((subtitle['outline'], subtitle.get('box', False)), (0, False))


class EditTests(unittest.TestCase):
    def test_selected_style_uses_learned_values_and_one_video_can_be_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / 'a.db')
            style = save_style(database, {'name': '○○님', 'category': '게임', 'rules': {},
                                          'reference_learning': [entry('a'), entry('b', glyph=0.05)]})
            project = database.create_project({'file_path': str(Path(folder) / 's.mp4')})['project_id']
            database.run_options(project, {'editing_style_id': style['style_id']})
            used = selected_style(database, project)
            self.assertEqual(used['subtitle_style']['font_size'], 78)
            self.assertIn('학습한 컷 템포', used['rules'])
            remove_reference_video(database, style['style_id'], 'b')
            self.assertEqual(selected_style(database, project)['subtitle_style']['font_size'], 70)
            with self.assertRaises(ValueError):
                remove_reference_video(database, style['style_id'], 'b')

    def test_signatures_of_other_styles_do_not_change(self):
        style = {'style_id': 's', 'name': 'x', 'category': '게임', 'rules': {}, 'render_settings': {}}
        self.assertEqual(editing_style_signature(style), editing_style_signature({**style, 'learned_from_videos': None}))
        self.assertNotEqual(editing_style_signature(style),
                            editing_style_signature({**style, 'learned_from_videos': {'videos': 1, 'effects_at_cuts': True}}))

    def test_cut_starts_become_sound_places_when_videos_put_effects_on_cuts(self):
        cuts = [{'source_start_sec': 0.0, 'source_end_sec': 4.0}, {'source_start_sec': 10.0, 'source_end_sec': 14.0}]
        rows = [{'start_sec': 11.0, 'end_sec': 12.0, 'text': '대박'}]
        evidence = style_cut_evidence(cuts, [4.0, 4.0], rows, {}, cut_starts=True)
        self.assertEqual([anchor['basis'] for anchor in evidence[1]['sound_anchors']], ['cut_start', 'spoken_dialogue'])
        self.assertEqual(evidence[0]['sound_anchors'], [])
        with tempfile.TemporaryDirectory() as folder:
            sound = Path(folder) / 'whoosh.wav'
            sound.write_bytes(b'')
            style = rl.apply({'name': 'x', 'category': '게임', 'rules': {}, 'reference_learning': [entry('a')],
                              'render_settings': {'sound_effects': [{'name': '휘익', 'description': '장면 전환', 'path': str(sound),
                                                                     'duration_sec': 0.5, 'gain_db': 0.0}]}})
            manifest = {'episodes': [{'metadata': {}, 'timeline': [dict(cut) for cut in cuts]}]}
            seen = {}

            def chat(model, instruction, payload, **_):
                seen.update(payload)
                return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                        'sound_effects': [{'asset_index': 0, 'cut_index': 1, 'anchor_index': 0, 'reason': '장면이 바뀜'}],
                        'subtitle_emphasis': [], 'cross_transitions': []}
            with patch('backend.local_ai.chat', side_effect=chat):
                apply_editing_style('model', manifest, rows, style, [], 30.0, 20.0)
        self.assertIn('학습한 효과음', seen['rules'])
        self.assertEqual(seen['cuts'][1]['sound_anchors'][0]['basis'], 'cut_start')
        cue = manifest['episodes'][0]['metadata']['style_edit_plan']['sound_effect_cues'][0]
        self.assertEqual((cue['start_sec'], cue['anchor_basis']), (4.0, 'cut_start'))


if __name__ == '__main__':
    unittest.main()
