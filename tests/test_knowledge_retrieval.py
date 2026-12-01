import unittest
import json
from unittest.mock import patch

from backend.local_ai import retrieve_production_patterns


class KnowledgeRetrievalTest(unittest.TestCase):
    def setUp(self):
        self.patterns=[{'pattern_id':'p1','title':'반전 강조','confidence':.99},
                       {'pattern_id':'p2','title':'원인 설명','confidence':.2}]
        self.events=[{'evidence_id':'e0','summary':'원인 설명과 해결'}]
        self.limit=max(len(json.dumps([p],ensure_ascii=False)) for p in self.patterns)

    def test_retrieves_by_source_context_without_confidence_cutoff(self):
        with patch('backend.local_ai.chat',side_effect=[{'relevant':[]},{'relevant':[
                {'pattern_id':'p2','reason':'현재 사건의 원인 설명','evidence_ids':['e0']}]}]) as call:
            result=retrieve_production_patterns('chosen',self.patterns,self.events,batch_characters=self.limit)
        self.assertEqual(call.call_count,2)
        self.assertEqual([p['pattern_id'] for p in result],['p2'])
        self.assertEqual(result[0]['retrieval_context']['evidence_ids'],['e0'])
        self.assertNotIn('retrieval_context',self.patterns[1])

    def test_invalid_or_duplicate_evidence_never_becomes_knowledge(self):
        for row in ({'pattern_id':'foreign','reason':'이유','evidence_ids':['e0']},
                    {'pattern_id':'p1','reason':'이유','evidence_ids':['missing']},
                    {'pattern_id':'p1','reason':'이유','evidence_ids':[]},
                    {'pattern_id':'p1','reason':'','evidence_ids':['e0']},
                    {'pattern_id':'p1','reason':'이유','evidence_ids':['e0','e0']}):
            with self.subTest(row=row),patch('backend.local_ai.chat',return_value={'relevant':[row]}),self.assertRaises(ValueError):
                retrieve_production_patterns('model',self.patterns,self.events,batch_characters=self.limit)

    def test_small_catalog_avoids_an_extra_model_call(self):
        with patch('backend.local_ai.chat') as call:
            self.assertEqual(retrieve_production_patterns('model',self.patterns,self.events),self.patterns)
        call.assert_not_called()

    def test_no_applicable_knowledge_is_valid(self):
        with patch('backend.local_ai.chat',return_value={'relevant':[]}):
            self.assertEqual(retrieve_production_patterns('model',self.patterns,self.events,batch_characters=self.limit),[])

    def test_large_pattern_fragments_return_original_once(self):
        patterns=[{'pattern_id':'p1','title':'맥락 '+('설명\n"인용" '*100)}]
        pieces=[]
        def respond(model,instruction,data,**kwargs):
            self.assertLessEqual(len(json.dumps(data['patterns'],ensure_ascii=False)),240)
            pieces.extend(p['record_fragment']['serialized_text'] for p in data['patterns'])
            return {'relevant':[{'pattern_id':'p1','reason':'원인 설명 참고','evidence_ids':['e0']}]}
        with patch('backend.local_ai.chat',side_effect=respond):
            result=retrieve_production_patterns('model',patterns,self.events,batch_characters=240)
        self.assertEqual(json.loads(''.join(pieces)),patterns[0])
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['title'],patterns[0]['title'])
        self.assertNotIn('record_fragment',result[0])

    def test_later_fragments_preserve_all_source_event_links(self):
        patterns=[{'pattern_id':'p1','title':'긴 참고 자료 '+('맥락 '*150)}]
        events=[{'evidence_id':'e0','summary':'초반 준비'},
                {'evidence_id':'e1','summary':'나중 결과'}]
        calls=[]
        def respond(_model,_instruction,data,**_kwargs):
            calls.append(data['patterns'][0])
            later=len(calls)>1
            return {'relevant':[{'pattern_id':'p1',
                'reason':'결과의 변화' if later else '준비의 맥락',
                'evidence_ids':['e1'] if later else ['e0']}]}
        with patch('backend.local_ai.chat',side_effect=respond):
            result=retrieve_production_patterns('model',patterns,events,batch_characters=240)
        self.assertGreater(len(calls),1)
        self.assertEqual(len(result),1)
        context=result[0]['retrieval_context']
        self.assertEqual(context['evidence_ids'],['e0','e1'])
        self.assertEqual(context['matches'],[{'reason':'준비의 맥락','evidence_ids':['e0']},
                                             {'reason':'결과의 변화','evidence_ids':['e1']}])
        self.assertNotIn('retrieval_context',patterns[0])
