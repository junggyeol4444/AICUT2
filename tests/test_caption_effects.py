"""Sound effects that come with screen captions, when the measured videos put their effects on captions."""
import unittest
from unittest.mock import patch

from backend import reference_learning as rl
from backend.local_ai import apply_editing_style
from tests.test_screen_captions import style_with_screen

SOUND = {'name': '뿅', 'description': '리액션 자막이 튀어나올 때', 'path': '/sounds/pop.wav', 'gain_db': -6.0,
         'duration_sec': 0.4}


def style_with_effects(at_caption_share=0.75, sounds=True):
    style = style_with_screen(per_minute=6.0)
    style['reference_learning'][0]['parts']['sound_effects'] = {
        'per_minute': 1.4, 'at_cut_share': 0.0, 'at_caption_share': at_caption_share, 'during_speech_share': 1.0,
        'kinds': {}}
    if sounds:
        style['render_settings'] = {'sound_effects': [SOUND]}
    return style


class LearnTests(unittest.TestCase):
    def test_the_share_of_effects_on_captions_is_carried_over(self):
        used = rl.apply(style_with_effects())
        self.assertEqual(used['learned_from_videos']['effects_at_captions'], 0.75)
        self.assertNotIn('effects_at_captions', rl.apply(style_with_effects(0.1))['learned_from_videos'])
        line = next(line for line in rl.describe(style_with_effects()) if line.startswith('자막과 효과음'))
        self.assertIn('75%를 자막이 나올 때', line)
        self.assertIn('화면 자막과 같은 순간에 효과음을 넣을 수 있습니다', line)
        without = next(line for line in rl.describe(style_with_effects(sounds=False)) if line.startswith('자막과 효과음'))
        self.assertIn('효과음 파일이 없어 넣지 못합니다', without)


class PlanTests(unittest.TestCase):
    cuts = [{'source_start_sec': 0.0, 'source_end_sec': 4.0}, {'source_start_sec': 10.0, 'source_end_sec': 14.0}]
    rows = [{'start_sec': 1.0, 'end_sec': 2.5, 'text': '다람쥐가 갑자기 나타났어요'},
            {'start_sec': 11.0, 'end_sec': 12.0, 'text': '레벨 3 클리어했어요'}]

    def test_an_effect_on_a_caption_moment_is_marked_as_coming_with_it(self):
        manifest = {'episodes': [{'metadata': {}, 'timeline': [dict(cut) for cut in self.cuts]}]}
        seen = {}

        def chat(model, instruction, payload, schema=None, **_):
            seen.update(payload=payload, instruction=instruction)
            return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                    'screen_captions': [{'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!',
                                         'reason': '다람쥐가 나타나 놀람'}],
                    'sound_effects': [{'asset_index': 0, 'cut_index': 0, 'anchor_index': 0, 'reason': '다람쥐 등장 자막과 함께'},
                                      {'asset_index': 0, 'cut_index': 1, 'anchor_index': 0, 'reason': '레벨 클리어'}]}
        with patch('backend.local_ai.chat', side_effect=chat):
            apply_editing_style('model', manifest, self.rows, rl.apply(style_with_effects()), [], 30.0, 20.0)
        self.assertEqual(seen['payload']['available_settings']['sound_effects_with_captions'], 0.75)
        self.assertIn('plays as that caption appears', seen['instruction'])
        cues = manifest['episodes'][0]['metadata']['style_edit_plan']['sound_effect_cues']
        self.assertEqual([cue.get('with_screen_caption') for cue in cues], ['헉!', None])

    def test_no_pairing_offered_without_the_learned_share(self):
        manifest = {'episodes': [{'metadata': {}, 'timeline': [dict(cut) for cut in self.cuts]}]}
        seen = {}

        def chat(model, instruction, payload, schema=None, **_):
            seen.update(payload=payload)
            return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [], 'screen_captions': [],
                    'sound_effects': []}
        with patch('backend.local_ai.chat', side_effect=chat):
            apply_editing_style('model', manifest, self.rows, rl.apply(style_with_effects(0.1)), [], 30.0, 20.0)
        self.assertNotIn('sound_effects_with_captions', seen['payload']['available_settings'])


if __name__ == '__main__':
    unittest.main()
