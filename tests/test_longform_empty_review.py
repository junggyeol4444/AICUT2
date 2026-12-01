import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.local_ai import _review_empty_longform_packets, select_evidence


def sources():
    return [dict(evidence_id=f'e{i}',summary=text+'가'*100,reason='',context='')
            for i,text in enumerate(('도구 준비','다른 장면','관련 없는 대화','물고기 확인'))]


class EmptyLongformPacketsTest(unittest.TestCase):
    def test_packet_supported_result_replans_actual_selection(self):
        proposal=dict(summary='도구 준비'+'가'*14000,reason='준비',context='낚시',
                      independence_score=0,ranges=[{'first':0,'last':0}])
        planners=[]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                return {'items':[{'id':e['id'],'source_offset':e['source_offset'],'quotes':[],
                                  'uncertainty':'부분 근거 확인'} for e in data['entries']]}
            if 'source_parts' in data:
                self.assertIn('도구 준비',data['source_parts'][0]['source_text'])
                return {'decision':'SUPPORTED','reason':'준비 근거 재기획',
                        'evidence':[{'evidence_id':'e0','quote':'도구 준비','summary':'준비'}], 'memory':[]}
            planners.append(data)
            if len(planners)==1:return {'videos':[]}
            self.assertIn('도구 준비',data['correction'])
            return {'videos':[{'summary':'준비','reason':'준비 과정','context':'낚시 준비',
                               'independence_score':.5,'chapters':[{'evidence_id':'e0',
                               'role':'도구를 준비','connection':'낚시 준비 장면'}]}]}
        with patch('backend.local_ai.chat',side_effect=request), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'확인'}):
            result=select_evidence('test',[proposal],[],longform=True)
        self.assertEqual(len(planners),2)
        self.assertEqual(result[0]['ranges'][0]['first'],0)

    def test_distant_packet_can_use_previously_cited_memory(self):
        seen=[]
        def request(model,instruction,data,**kwargs):
            entries=data['source_parts']; seen.extend(e['id'] for e in entries)
            memory=data['prior_memory']
            if any('도구 준비' in e['source_text'] for e in entries):
                memory=[{'evidence_id':'e0','quote':'도구 준비','summary':'준비 언급'}]
            if any('물고기 확인' in e['source_text'] for e in entries):
                self.assertEqual(memory[0]['evidence_id'],'e0')
                return {'decision':'SUPPORTED','reason':'준비와 결과 검토 필요',
                    'evidence':memory+[{'evidence_id':'e3','quote':'물고기 확인','summary':'결과 언급'}],
                    'memory':memory}
            return {'decision':'INSUFFICIENT','reason':'다음 자료 확인 필요','evidence':[],'memory':memory}
        with patch('backend.local_ai.chat',side_effect=request):
            result=_review_empty_longform_packets('test',sources(),input_characters=600)
        self.assertEqual(result['decision'],'SUPPORTED')
        self.assertEqual([e['evidence_id'] for e in result['evidence']],['e0','e3'])
        self.assertTrue({'e0','e1','e2','e3'}.issubset(seen))

    def test_packet_negatives_do_not_establish_global_no_content(self):
        def request(model,instruction,data,**kwargs):
            return {'decision':'INSUFFICIENT','reason':'부분 자료','evidence':[],'memory':[]}
        with patch('backend.local_ai.chat',side_effect=request):
            result=_review_empty_longform_packets('test',sources(),input_characters=600)
        self.assertEqual(result['decision'],'UNCERTAIN')

    def test_invalid_or_unsupported_quote_is_not_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'review.json'
            invalid={'decision':'SUPPORTED','reason':'발견',
                     'evidence':[{'evidence_id':'e3','quote':'물고기 확인','summary':'결과'}], 'memory':[]}
            with patch('backend.local_ai.get_local_model_digest',return_value='model-digest'), \
                 patch('backend.local_ai.chat',return_value=invalid):
                with self.assertRaises(ValueError):
                    _review_empty_longform_packets('test',sources(),input_characters=600,checkpoint=path)
            self.assertFalse(path.exists())

    def test_resume_reuses_validated_packet_and_keeps_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'review.json'; calls=[]
            def interrupted(model,instruction,data,**kwargs):
                calls.append(data)
                if len(calls)>1:raise RuntimeError('중단')
                return {'decision':'INSUFFICIENT','reason':'다음 자료 확인', 'evidence':[],
                        'memory':[{'evidence_id':'e0','quote':'도구 준비','summary':'준비'}]}
            with patch('backend.local_ai.get_local_model_digest',return_value='model-digest'), \
                 patch('backend.local_ai.chat',side_effect=interrupted):
                with self.assertRaises(RuntimeError):
                    _review_empty_longform_packets('test',sources(),input_characters=600,checkpoint=path)
            self.assertEqual(len(json.loads(path.read_text(encoding='utf-8'))['packets']),1)
            def resumed(model,instruction,data,**kwargs):
                self.assertEqual(data['prior_memory'][0]['quote'],'도구 준비')
                return {'decision':'INSUFFICIENT','reason':'부분 자료','evidence':[],
                        'memory':data['prior_memory']}
            with patch('backend.local_ai.get_local_model_digest',return_value='model-digest'), \
                 patch('backend.local_ai.chat',side_effect=resumed) as request:
                result=_review_empty_longform_packets('test',sources(),input_characters=600,checkpoint=path)
            self.assertEqual(result['decision'],'UNCERTAIN')
            self.assertGreater(request.call_count,0)


if __name__=='__main__':unittest.main()
