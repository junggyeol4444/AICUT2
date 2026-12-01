import unittest
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge, refine_story


class DialogueVisualContextTest(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {'start_sec': 1, 'end_sec': 2, 'text': '첫 발화'},
            {'start_sec': 5, 'end_sec': 6, 'text': '두 번째 발화'},
        ]
        self.story = {'summary': '한 주제', 'context': '', 'composition_mode': 'longform',
                      'ranges': [{'first': 0, 'last': 1}],
                      'dialogue_visual_context': [
                          {'source_time_sec': 1.5, 'visible': '메뉴', 'uncertain': '행동 불명'},
                          {'source_time_sec': 3, 'visible': '시간 밖 화면', 'uncertain': ''},
                          {'source_time_sec': 5.5, 'visible': '장면', 'uncertain': '이전 행동 불명'},
                          {'source_time_sec': 6, 'visible': '끝 경계 화면', 'uncertain': ''},
                      ]}

    def test_decisions_receive_only_stills_within_actual_dialogue(self):
        def response(_model, instruction, data, **_kwargs):
            self.assertIn('not proof of movement', instruction)
            self.assertEqual([frame['source_time_sec'] for frame in data['sampled_visual_context']],
                             [1.5, 5.5])
            return {'decisions': [
                {'first': 0, 'last': 0, 'action': 'KEEP', 'reason': '상황 설명'},
                {'first': 1, 'last': 1, 'action': 'REMOVE', 'reason': '주제 밖'},
            ]}
        with patch('backend.local_ai.chat', side_effect=response):
            result = refine_story('model', self.story, self.rows)
        self.assertEqual([(item['first'], item['last']) for item in result['ranges']], [(0, 0)])

    def test_actual_model_limit_splits_and_scopes_visual_context(self):
        calls = []
        def response(_model, _instruction, data, **_kwargs):
            ids = [row['id'] for row in data['transcript']]
            calls.append((ids, [frame['source_time_sec'] for frame in data['sampled_visual_context']]))
            if len(ids) > 1:
                raise ModelInputTooLarge('입력 한도')
            return {'decisions': [{'first': ids[0], 'last': ids[0], 'action': 'KEEP', 'reason': '필요한 설명'}]}
        with patch('backend.local_ai.chat', side_effect=response):
            result = refine_story('model', self.story, self.rows)
        self.assertEqual(calls, [([0, 1], [1.5, 5.5]), ([0], [1.5]), ([1], [5.5])])
        self.assertEqual(result['dialogue_context_scope'], 'partial_model_input_limit')
        self.assertEqual([(item['first'], item['last']) for item in result['ranges']], [(0, 1)])


if __name__ == '__main__':
    unittest.main()
