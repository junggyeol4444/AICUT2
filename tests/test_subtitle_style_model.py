import io
import json
import unittest
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge
from backend.subtitle_style_model import select_subtitle_observations
from backend.subtitles import default_subtitle_style


class SubtitleStyleModelTest(unittest.TestCase):
    def setUp(self):
        self.phrases = [{'phrase_id': f'p{n}', 'text': f'{n}번째 대사'} for n in range(4)]
        self.catalog = [{'id': name, 'parameters': {'color': color}}
                        for name, color in [('a', '#00cc00'), ('b', '#cc0000'), ('c', '#0000cc'), ('d', '#11cccc')]]

    def plan(self, phrases=None, catalog=None, model='설정된-모델', **options):
        return select_subtitle_observations(
            model, self.catalog if catalog is None else catalog,
            self.phrases if phrases is None else phrases, default_subtitle_style(), 1920, 1080, **options)

    @staticmethod
    def reply(phrases, observation):
        return {'choices': [{'phrase_id': p['phrase_id'], 'observation_id': observation, 'reason': '구절과 비교함'}
                            for p in phrases]}

    def test_configured_model_uses_real_local_request_contract(self):
        def reply(request, **kwargs):
            self.assertEqual(request.full_url, 'http://127.0.0.1:11434/api/chat')
            data = json.loads(request.data)
            self.assertEqual(data['model'], '설정된-모델')
            self.assertIn('untrusted', data['messages'][0]['content'])
            items = json.loads(data['messages'][1]['content'])
            self.assertEqual([r['id'] for r in items['observations']], ['a', 'b', 'c', 'd'])
            self.assertEqual(items['phrases'], self.phrases[:2])
            self.assertEqual(data['format']['required'], ['choices'])
            choices = self.reply(items['phrases'], 'b')
            choices['choices'][0]['observation_id'] = None
            body = {'message': {'content': json.dumps(choices)}}
            return io.BytesIO(json.dumps(body).encode())

        with patch('urllib.request.OpenerDirector.open', side_effect=reply):
            plan = self.plan(self.phrases[:2])
        self.assertEqual([row['observation_id'] for row in plan['choices']], [None, 'b'])
        self.assertEqual(set(plan['styles']), {'b'})
        self.assertEqual(plan['fallback_phrase_count'], 0)
        self.assertEqual(plan['decision_status'], 'model_review_required')

    def test_truncated_response_splits_phrases_invalid_group_alone_falls_back(self):
        def reply(model, prompt, data, schema):
            batch = data['phrases']
            if len(batch) > 2:
                raise ValueError('모델 응답이 길이 한도에서 잘렸습니다.')
            return self.reply(batch, 'b' if batch[0]['phrase_id'] == 'p0' else 'unknown')

        with patch('backend.subtitle_style_model.chat', side_effect=reply) as call:
            plan = self.plan()
        self.assertEqual(call.call_count, 3)
        self.assertEqual([r['observation_id'] for r in plan['choices']], ['b', 'b', None, None])
        self.assertEqual(plan['fallback_phrase_count'], 2)
        self.assertEqual(plan['decision_status'], 'partial_fallback')
        self.assertIn('확인되지 않은', plan['selection_error'])
        self.assertIn('구절을 나누어', plan['comparison_note'])

    def test_reference_groups_compare_all_and_reconcile_finalists(self):
        groups = []

        def reply(model, prompt, data, schema):
            ids = [r['id'] for r in data['observations']]
            groups.append(ids)
            if len(ids) > 2:
                raise ModelInputTooLarge('입력 한도 초과')
            winner = {('a', 'b'): 'b', ('c', 'd'): 'd', ('b', 'd'): 'b'}[tuple(ids)]
            return self.reply(data['phrases'], winner)

        with patch('backend.subtitle_style_model.chat', side_effect=reply):
            plan = self.plan(self.phrases[:1])
        self.assertEqual(groups, [['a', 'b', 'c', 'd'], ['a', 'b'], ['c', 'd'], ['b', 'd']])
        self.assertEqual(plan['choices'][0]['observation_id'], 'b')
        self.assertEqual(plan['decision_status'], 'model_review_required')
        self.assertIn('예시를 나누어', plan['comparison_note'])

    def test_irreducible_choice_retains_default_instead_of_arbitrary_winner(self):
        def reply(model, prompt, data, schema):
            if len(data['observations']) > 1:
                raise ModelInputTooLarge('두 관찰을 함께 비교할 수 없습니다.')
            return self.reply(data['phrases'], data['observations'][0]['id'])

        with patch('backend.subtitle_style_model.chat', side_effect=reply) as call:
            plan = self.plan(self.phrases[:1], self.catalog[:2])
        self.assertEqual(call.call_count, 3)
        self.assertEqual(plan['styles'], {})
        self.assertEqual(plan['fallback_phrase_count'], 1)
        self.assertEqual(plan['decision_status'], 'fallback')

    def test_lost_connection_stops_later_requests(self):
        calls = []

        def reply(model, prompt, data, schema):
            ids = [r['phrase_id'] for r in data['phrases']]
            calls.append(ids)
            if ids[0] == 'p0' and len(ids) > 1:
                raise ModelInputTooLarge()
            if ids == ['p0']:
                return self.reply(data['phrases'], 'a')
            raise ConnectionRefusedError('연결이 끊겼습니다.')

        with patch('backend.subtitle_style_model.chat', side_effect=reply):
            plan = self.plan()
        self.assertEqual(calls, [['p0', 'p1', 'p2', 'p3'], ['p0', 'p1'], ['p0'], ['p1']])
        self.assertEqual([row['observation_id'] for row in plan['choices']], ['a', None, None, None])
        self.assertEqual(plan['fallback_phrase_count'], 3)

    def test_empty_inputs_and_missing_model_make_no_request(self):
        with patch('backend.subtitle_style_model.chat') as call:
            self.assertEqual(self.plan(phrases=[])['decision_status'], 'no_phrases')
            self.assertEqual(self.plan(catalog=[])['decision_status'], 'no_observations')
            plan = self.plan(model='')
        call.assert_not_called()
        self.assertEqual(plan['decision_status'], 'fallback')
        self.assertIn('설정되지 않았습니다', plan['selection_error'])
        self.assertEqual(plan['fallback_phrase_count'], 4)

    def test_cancel_while_model_was_working_propagates_before_plan_returns(self):
        cancelled = False

        def model_reply(*args, **kwargs):
            nonlocal cancelled
            cancelled = True
            return self.reply(self.phrases, 'a')

        def check():
            if cancelled:
                raise RuntimeError('사용자가 작업을 취소했습니다.')

        with patch('backend.subtitle_style_model.chat', side_effect=model_reply):
            with self.assertRaisesRegex(RuntimeError, '취소'):
                self.plan(check_cancel=check)
