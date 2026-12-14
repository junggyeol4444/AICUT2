"""Names a screen caption writes without a title ('민수 등장') must be names the episode itself uses (C20)."""
import importlib.util
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import local_ai
from backend.local_ai import screen_caption_choices, style_cut_evidence

HAS_KIWI = importlib.util.find_spec('kiwipiepy') is not None


class FakeTagger:
    """Tags the given words as proper nouns, everything else as common nouns."""
    def __init__(self, names):
        self.names = names

    def tokenize(self, text):
        return [SimpleNamespace(form=word, tag='NNP' if word in self.names else 'NNG') for word in text.split()]


class NameTests(unittest.TestCase):
    cuts = [{'source_start_sec': 0.0, 'source_end_sec': 4.0}, {'source_start_sec': 10.0, 'source_end_sec': 14.0}]
    rows = [{'start_sec': 1.0, 'end_sec': 2.5, 'text': '민수야 다람쥐가 나타났어'},
            {'start_sec': 11.0, 'end_sec': 12.0, 'text': '레벨 3 클리어했어요'}]
    setting = {'max_characters': 12}

    def refused(self, text, kind='explanation', evidence=None):
        evidence = evidence or style_cut_evidence(self.cuts, [4.0, 4.0], self.rows, {})
        return screen_caption_choices([{'cut_index': 0, 'anchor_index': 0, 'kind': kind, 'text': text,
                                        'reason': '다람쥐가 나타남'}], evidence, self.setting)[1]

    def test_a_proper_noun_the_episode_never_says_is_refused(self):
        with patch.object(local_ai, '_proper_noun_tagger', return_value=FakeTagger({'지훈', '민수', '서울'})):
            self.assertEqual(self.refused('지훈 다람쥐 발견'),
                             [{'text': '지훈 다람쥐 발견', 'why': '이 영상의 대사·화면 설명에 없는 이름(“지훈”)'}])
            self.assertEqual(self.refused('서울 다람쥐', kind='reaction')[0]['why'],
                             '이 영상의 대사·화면 설명에 없는 이름(“서울”)')
            self.assertEqual(self.refused('민수 다람쥐 발견'), [])  # said in the episode
            self.assertEqual(self.refused('다람쥐 발견'), [])
            seen = style_cut_evidence(self.cuts, [4.0, 4.0], self.rows, {'visual_evidence': [
                {'source_time_sec': 1.5, 'visible': '지훈 이름표를 단 사람'}]})
            self.assertEqual(self.refused('지훈 다람쥐 발견', evidence=seen), [])

    def test_without_the_analyzer_only_titled_names_are_checked(self):
        with patch.object(local_ai, '_proper_noun_tagger', return_value=None):
            self.assertEqual(self.refused('지훈 다람쥐 발견'), [])
            self.assertEqual(self.refused('지훈님 다람쥐 발견')[0]['why'],
                             '이 영상의 대사·화면 설명에 없는 사람 이름·호칭(“지훈님”)')

    def test_the_plan_says_which_name_check_ran(self):
        from tests.test_screen_captions import style_with_screen
        from backend import reference_learning as rl
        for tagger, expected in ((FakeTagger({'지훈'}), 'proper_nouns'), (None, 'titles_only')):
            manifest = {'episodes': [{'metadata': {}, 'timeline': [dict(cut) for cut in self.cuts]}]}

            def chat(model, instruction, payload, schema=None, **_):
                return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                        'screen_captions': [{'cut_index': 0, 'anchor_index': 0, 'kind': 'explanation',
                                             'text': '지훈 다람쥐', 'reason': '다람쥐가 나타남'}]}
            with patch('backend.local_ai.chat', side_effect=chat), \
                    patch.object(local_ai, '_proper_noun_tagger', return_value=tagger):
                local_ai.apply_editing_style('model', manifest, self.rows, rl.apply(style_with_screen(per_minute=6.0)),
                                             [], 30.0, 20.0)
            plan = manifest['episodes'][0]['metadata']['style_edit_plan']
            self.assertEqual(plan['screen_captions_name_check'], expected)
            self.assertEqual(bool(plan.get('screen_captions_refused')), expected == 'proper_nouns')

    @unittest.skipUnless(HAS_KIWI, 'kiwipiepy is not installed in this Python')
    def test_the_real_analyzer_finds_names_written_without_a_title(self):
        tagger = local_ai._proper_noun_tagger()
        self.assertIsNotNone(tagger)
        self.assertEqual(local_ai._proper_nouns('지훈 다람쥐 발견', tagger), ['지훈'])
        self.assertEqual(local_ai._proper_nouns('현우랑 같이 출발', tagger), ['현우'])
        self.assertEqual(local_ai._proper_nouns('헉! 대박 다람쥐 발견', tagger), [])
        self.assertEqual(self.refused('지훈 다람쥐 발견')[0]['why'], '이 영상의 대사·화면 설명에 없는 이름(“지훈”)')
        self.assertEqual(self.refused('민수 다람쥐 발견'), [])


if __name__ == '__main__':
    unittest.main()
