import unittest
from unittest.mock import patch

from backend.style_worker import infer_production_principles, optional_production_principles
from backend.local_ai import ModelInputTooLarge


class ProductionPrinciplesTest(unittest.TestCase):
    def test_model_input_limit_splits_observations_and_keeps_original_citations(self):
        observations=[{'kind':'framing','start_sec':i*10,'end_sec':i*10+1,
                       'description':'화면'} for i in range(2)]
        def answer(_model,_instruction,data,**_kwargs):
            values=data['observations']
            if len(values)>1:raise ModelInputTooLarge('input limit')
            index=values[0]['observation_id']
            return {'principles':[{'title':f'장면 {index}','situation':'상황',
                'editing_choice':'화면','possible_purpose':'추정','when_not_to_apply':'다른 상황',
                'observation_ids':[index],'limitations':['확인 필요']}]}
        with patch('backend.local_ai.chat',side_effect=answer):
            rows,status,limitation=optional_production_principles('model',observations,[],[])
        self.assertEqual([row['description'] for row in rows],['장면 0','장면 1'])
        self.assertEqual([row['parameters']['supporting_observations'][0] for row in rows],observations)
        self.assertEqual(status,{'status':'completed','comparison_scope':'partial'})
        self.assertIn('나누어 분석',limitation)

    def test_failed_middle_batch_preserves_other_reviewable_principles(self):
        observations=[{'kind':'framing','start_sec':i*10,'end_sec':i*10+1,
                       'description':'관찰'+'가'*12000} for i in range(3)]
        def answer(_model,_instruction,data,**_kwargs):
            index=data['observations'][0]['observation_id']
            if index==1:raise ValueError('두 번째 구간 응답 오류')
            return {'principles':[{'title':f'관찰 {index}','situation':'상황',
                'editing_choice':'화면','possible_purpose':'추정','when_not_to_apply':'다른 상황',
                'observation_ids':[index],'limitations':['확인 필요']}]}
        with patch('backend.local_ai.chat',side_effect=answer):
            rows,status,limitation=optional_production_principles('model',observations,[],[])
        self.assertEqual([row['description'] for row in rows],['관찰 0','관찰 2'])
        self.assertEqual(status['status'],'partial')
        self.assertEqual([(item['start_sec'],item['end_sec']) for item in status['failed_ranges']],[(10,11)])
        self.assertIn('두 번째 구간 응답 오류',limitation)
        self.assertTrue(all(row['reviewed'] is False for row in rows))

    def test_failed_batch_cannot_save_a_partially_valid_response(self):
        observation={'kind':'framing','start_sec':0,'end_sec':1,'description':'화면'}
        good={'title':'화면','situation':'상황','editing_choice':'선택','possible_purpose':'추정',
              'when_not_to_apply':'다른 상황','observation_ids':[0],'limitations':[]}
        with patch('backend.local_ai.chat',return_value={'principles':[good,{**good,'observation_ids':[99]}]}):
            rows,status,_=optional_production_principles('model',[observation],[],[])
        self.assertEqual(rows,[])
        self.assertEqual(status['status'],'failed')

    def test_model_disconnect_stops_calls_and_marks_unprocessed_ranges(self):
        observations=[{'kind':'framing','start_sec':i*10,'end_sec':i*10+1,
                       'description':'가'*12000} for i in range(3)]
        good={'title':'화면','situation':'상황','editing_choice':'선택','possible_purpose':'추정',
              'when_not_to_apply':'다른 상황','observation_ids':[0],'limitations':[]}
        with patch('backend.local_ai.chat',side_effect=[{'principles':[good]},OSError('연결 중단')]) as model:
            rows,status,_=optional_production_principles('model',observations,[],[])
        self.assertEqual(model.call_count,2)
        self.assertEqual(len(rows),1)
        self.assertEqual(status['status'],'partial')
        self.assertEqual([(item['start_sec'],item['end_sec']) for item in status['failed_ranges']],[(10,11),(20,21)])

    def setUp(self):
        self.observations = [
            {'kind': 'subtitle', 'start_sec': 4, 'end_sec': 7,
             'description': '결과 단어 강조', 'parameters': {'exact_font_identity': 'unknown'},
             'observation_id': 99},
            {'kind': 'frame_measurement', 'start_sec': 0, 'end_sec': 10},
        ]
        self.principle = dict(title='결과 강조', situation='결과를 설명하는 대사',
                              editing_choice='결과 단어 자막', possible_purpose='결과 전달을 도왔을 가능성',
                              when_not_to_apply='결과가 확인되지 않은 장면', observation_ids=[0],
                              limitations=['정확한 폰트는 알 수 없음'])

    def test_retains_evidence_and_context_without_claiming_verified_intent(self):
        dialogue = [{'start_sec': 4, 'end_sec': 6, 'text': '결과입니다'},
                    {'start_sec': 20, 'end_sec': 22, 'text': '다른 상황'}]
        matches = [{'output_start_sec': 4, 'output_end_sec': 7,
                    'source_start_sec': 40, 'source_end_sec': 43}]
        with patch('backend.local_ai.chat', return_value={'principles': [self.principle]}) as call:
            result = infer_production_principles('chosen-model', self.observations, matches, dialogue)
        self.assertEqual(call.call_args.args[0], 'chosen-model')
        payload = call.call_args.args[2]
        self.assertEqual(payload['output_dialogue'], dialogue[:1])
        self.assertEqual(payload['observations'][0]['observation_id'], 0)
        self.assertEqual(len(payload['observations']), 1)
        item = result[0]
        self.assertFalse(item['reviewed'])
        self.assertEqual(item['parameters']['intent_status'], 'hypothesis')
        self.assertEqual(item['parameters']['supporting_observations'], self.observations[:1])
        self.assertEqual(item['parameters']['source_output_matches'], matches)
        self.assertEqual(item['parameters']['output_dialogue'], dialogue[:1])
        self.assertEqual((item['start_sec'], item['end_sec']), (4, 7))

    def test_rejects_unknown_duplicate_boolean_and_unobserved_citations(self):
        for ids in ([99], [0, 0], [True], [1], []):
            with self.subTest(ids=ids), patch('backend.local_ai.chat', return_value={
                'principles': [{**self.principle, 'observation_ids': ids}]
            }), self.assertRaises(ValueError):
                infer_production_principles('model', self.observations, [], [])

    def test_insufficient_evidence_can_produce_no_principles(self):
        with patch('backend.local_ai.chat', return_value={'principles': []}) as call:
            self.assertEqual(infer_production_principles('model', [], [], []), [])
            call.assert_not_called()
            self.assertEqual(infer_production_principles('model', self.observations, [], []), [])

    def test_requires_conditional_context_and_limitations(self):
        for change in ({'when_not_to_apply': ''}, {'limitations': '확실함'}):
            with patch('backend.local_ai.chat', return_value={
                'principles': [{**self.principle, **change}]
            }), self.assertRaises(ValueError):
                infer_production_principles('model', self.observations, [], [])
