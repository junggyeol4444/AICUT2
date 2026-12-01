import unittest
from unittest.mock import patch
from backend.local_ai import select_evidence, refine_story


class ProductionKnowledgeTest(unittest.TestCase):
    def setUp(self):
        self.proposed=[{'summary':'실패 원인을 설명하고 해결함','reason':'과정 이해','context':'설명과 결과',
            'independence_score':.8,'ranges':[{'first':0,'last':1}]}]
        self.patterns=[{'pattern_id':'p1','title':'결과 먼저 공개','description':'궁금증을 유도한 뒤 원인을 설명',
            'confidence':.9,'evidence':[{'start_sec':20,'end_sec':30,'reason':'참고 영상의 구성'}]}]
        self.story={'summary':'실패 원인과 해결','reason':'현재 사건의 과정','context':'설명과 결과',
            'independence_score':.8,'evidence_ids':['e0']}

    def test_model_can_skip_reference_without_changing_source_ranges(self):
        for action,refs in [('SKIP',[]),('APPLY',['e0'])]:
            decision={'action':action,'reason':'현재 사건의 정보 전달 순서를 고려','source_evidence_ids':refs}
            with patch('backend.local_ai.chat',return_value={'stories':[{**self.story,'pattern_decisions':{'p1':decision}}]}) as call:
                result=select_evidence('local-model',self.proposed,[],production_patterns=self.patterns)
            self.assertEqual(call.call_args.args[2]['production_patterns'],self.patterns)
            self.assertEqual(result[0]['ranges'],self.proposed[0]['ranges'])
            self.assertEqual(result[0]['production_knowledge'][0],{'pattern':self.patterns[0],**decision})
            self.assertIn('pattern_decisions',call.call_args.kwargs['schema']['properties']['stories']['items']['required'])

    def test_applying_patterns_requires_current_content_evidence(self):
        for decisions in ({}, {'p1':{'action':'APPLY','reason':'인기','source_evidence_ids':[]}},
                          {'p1':{'action':'APPLY','reason':'연결','source_evidence_ids':['e9']}}):
            with patch('backend.local_ai.chat',return_value={'stories':[{**self.story,'pattern_decisions':decisions}]}),self.assertRaises(ValueError):
                select_evidence('model',self.proposed,[],production_patterns=self.patterns)

    def test_knowledge_is_passed_into_actual_dialogue_editing(self):
        knowledge=[{'pattern':self.patterns[0],'action':'SKIP','reason':'현재 주제에는 맞지 않음','source_evidence_ids':[]}]
        story={**self.proposed[0],'production_knowledge':knowledge}
        rows=[{'start_sec':0,'end_sec':1,'text':'원인'}, {'start_sec':1,'end_sec':2,'text':'해결'}]
        with patch('backend.local_ai.chat',return_value={'decisions':[{'first':0,'last':1,'action':'KEEP','reason':'맥락 유지'}]}) as call:
            edited=refine_story('model',story,rows)
        self.assertEqual(call.call_args.args[2]['production_knowledge'],knowledge)
        self.assertEqual(edited['production_knowledge'],knowledge)
