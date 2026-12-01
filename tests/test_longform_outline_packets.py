import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.local_ai import (ModelEvidenceUncertain, _inspect_large_longform_review,
                              _review_empty_longform_packets, review_longform_plan, select_evidence)


def outline():
    proposals=[{'evidence_id':'e0','summary':'도구 준비'+'가'*30000,'context':''},
               {'evidence_id':'e1','summary':'물고기를 확인'+'나'*10000,'context':''}]
    story={'summary':'낚시 성공','context':'준비와 결과','reason':'과정',
           'chapter_plan':[{'evidence_id':'e1','role':'물고기를 확인','connection':'결과로 시작'},
                           {'evidence_id':'e0','role':'준비했다','connection':'앞선 상황 회상'}]}
    return proposals,[story]


class LargeOutlineReviewTest(unittest.TestCase):
    def test_empty_review_preserves_escaped_quote_through_memory(self):
        quote='"준비"\n경로 C:\\방송'
        source=[{'evidence_id':'e0','summary':quote,'reason':'','context':''},
                {'evidence_id':'e1','summary':'결과','reason':'','context':''}]
        packets=[[{'id':item['evidence_id'],'record':{key:item[key] for key in ('summary','reason','context')}}]
                 for item in source]
        for model_quote in (quote,json.dumps(quote,ensure_ascii=False)[1:-1]):
            calls=[]
            def request(model,instruction,data,**kwargs):
                calls.append(data)
                if len(calls)==1:
                    return {'decision':'INSUFFICIENT','reason':'다음 사건 필요','evidence':[],
                            'memory':[{'evidence_id':'e0','quote':model_quote,'summary':'준비 설명'}]}
                self.assertEqual(data['prior_memory'][0]['quote'],quote)
                return {'decision':'SUPPORTED','reason':'이전 준비와 연결','evidence':[
                    {'evidence_id':'e0','quote':json.dumps(quote,ensure_ascii=False)[1:-1],
                     'summary':'준비 설명'}], 'memory':[]}
            with self.subTest(model_quote=model_quote), \
                 patch('backend.local_ai.pack_longform_records',return_value=packets), \
                 patch('backend.local_ai.chat',side_effect=request):
                result=_review_empty_longform_packets('test',source)
            self.assertEqual(result['evidence'],[{'evidence_id':'e0','quote':quote}])

    def test_empty_review_rejects_quote_from_json_key_only(self):
        source=[{'evidence_id':'e0','summary':'다른 내용','reason':'','context':'summary'}]
        record={key:source[0][key] for key in ('summary','reason','context')}
        serialized=json.dumps(record,ensure_ascii=False)
        fragment=json.dumps('summary',ensure_ascii=False)
        packets=[[{'id':'e0','fragment':{'offset':serialized.index(fragment),
                  'total_characters':len(serialized),'serialized_text':fragment}}]]
        bad={'decision':'SUPPORTED','reason':'관계 있음','evidence':[
             {'evidence_id':'e0','quote':'summary','summary':'근거'}],'memory':[]}
        with patch('backend.local_ai.pack_longform_records',return_value=packets), \
             patch('backend.local_ai.chat',return_value=bad), \
             self.assertRaisesRegex(ValueError,'원본 인용'):
            _review_empty_longform_packets('test',source)

    def test_escaped_quotes_are_valid_only_at_exact_serialized_source_offsets(self):
        text='말한 내용: "문을 열어"\n경로 C:\\방송'
        checks={'0:e0':{'source_summary':text,'source_context':'','sampled_visual_evidence':[],
                         'proposed_role':'설명','proposed_connection':'시작'}}
        video=[{'summary':'설명','context':'방송','reason':'내용'}]
        quote='"문을 열어"\n경로 C:\\방송'
        answer={'items':[{'chapter_key':'0:e0','decision':'REVIEWED','source_quote':'','claim_quote':'',
            'reason':'원문 확인','uncertainty':'실제 장면 미확인',
            'source_quotes':[{'quote':quote,'summary':'대사와 경로'}]}]}
        with patch('backend.local_ai.chat',return_value=answer):
            result=_inspect_large_longform_review('test',checks,video)
        record={key:checks['0:e0'][key] for key in ('source_summary','source_context','sampled_visual_evidence')}
        serialized=json.dumps(record,ensure_ascii=False,allow_nan=False)
        self.assertEqual(result['grounded']['0:e0'][0]['quote'],quote)
        self.assertEqual(result['grounded']['0:e0'][0]['source_offset'],
                         serialized.index(json.dumps(quote,ensure_ascii=False)[1:-1]))
        # Some models copy the serialized escape spelling from source_text.
        # Its reversible decoding must preserve the same original citation.
        escaped=json.dumps(quote,ensure_ascii=False)[1:-1]
        answer['items'][0]['source_quotes'][0]['quote']=escaped
        with patch('backend.local_ai.chat',return_value=answer):
            result=_inspect_large_longform_review('test',checks,video)
        self.assertEqual(result['grounded']['0:e0'][0]['quote'],quote)
        self.assertEqual(result['grounded']['0:e0'][0]['source_offset'],serialized.index(escaped))

    def test_split_escape_or_whitespace_fragment_is_not_invented_source_content(self):
        video=[{'summary':'이야기','context':'방송','reason':'확인'}]
        for source,escape,fragment_start,fragment_length in [
                ('앞\\뒤','\\\\',1,1), ('앞\n뒤','\\n',0,2), ('앞   뒤','   ',0,3)]:
            with self.subTest(source=source):
                checks={'0:e0':{'source_summary':source,'source_context':'','sampled_visual_evidence':[],
                                 'proposed_role':'설명','proposed_connection':'시작'}}
                record={key:checks['0:e0'][key] for key in ('source_summary','source_context','sampled_visual_evidence')}
                serialized=json.dumps(record,ensure_ascii=False,allow_nan=False)
                split=serialized.index(escape)+fragment_start
                ranges=[(0,split),(split,split+fragment_length),(split+fragment_length,len(serialized))]
                packets=[[{'id':'0:e0','fragment':{'offset':start,'total_characters':len(serialized),
                           'serialized_text':serialized[start:end]}}] for start,end in ranges]
                def request(model,instruction,data,**kwargs):
                    part=data['source_parts'][0]['source_text']
                    quote='앞' if '앞' in part else '뒤' if '뒤' in part else None
                    return {'items':[{'chapter_key':'0:e0','decision':'REVIEWED' if quote else 'NO_QUOTABLE',
                        'source_quote':'','claim_quote':'','reason':'원문 확인' if quote else '인용할 문자가 없음',
                        'uncertainty':'부분 조각','source_quotes':[{'quote':quote,'summary':'확인'}] if quote else []}]}
                with patch('backend.local_ai.pack_longform_records',return_value=packets), \
                     patch('backend.local_ai.chat',side_effect=request) as calls:
                    result=_inspect_large_longform_review('test',checks,video)
                self.assertEqual(calls.call_count,3)
                self.assertEqual([item['quote'] for item in result['grounded']['0:e0']],['앞','뒤'])
                self.assertEqual(len(result['limitations']['0:e0']),1)

    def test_json_quote_wrapper_and_duplicate_are_normalized_only_for_actual_source(self):
        checks={'0:e0':{'source_summary':'철광석을 찾았다.','source_context':'','sampled_visual_evidence':[],
                         'proposed_role':'탐색','proposed_connection':'시작'}}
        video=[{'summary':'탐색','context':'철광석','reason':'과정'}]
        wrapped='"철광석을 찾았다."'
        answer={'items':[{'chapter_key':'0:e0','decision':'REVIEWED','source_quote':wrapped,'claim_quote':'',
            'reason':'문장 확인','uncertainty':'실제 장면 미확인',
            'source_quotes':[{'quote':wrapped,'summary':'탐색 설명'}]}]}
        with patch('backend.local_ai.chat',return_value=answer) as request:
            result=_inspect_large_longform_review('test',checks,video)
        self.assertEqual(request.call_count,1)
        self.assertEqual(result['grounded']['0:e0'][0]['quote'],'철광석을 찾았다.')
        self.assertIsNone(result['approved'])

    def test_uncertain_text_is_rechecked_without_forcing_a_decision(self):
        checks={'0:e0':{'source_summary':'철광석을 찾았다.','source_context':'','sampled_visual_evidence':[],
                         'proposed_role':'탐색','proposed_connection':'시작'}}
        video=[{'summary':'탐색','context':'철광석','reason':'과정'}];calls=[]
        uncertain={'items':[{'chapter_key':'0:e0','decision':'INCONCLUSIVE','source_quote':'','claim_quote':'',
                            'reason':'불확실','uncertainty':'장면 미확인','source_quotes':[]}]}
        def request(model,instruction,data,**kwargs):
            calls.append(data)
            if len(calls)==2:
                self.assertEqual(data['source_parts'],calls[0]['source_parts'])
                self.assertIn('INCONCLUSIVE를 유지',data['correction'])
            return uncertain
        with patch('backend.local_ai.chat',side_effect=request):
            with self.assertRaises(ModelEvidenceUncertain):
                _inspect_large_longform_review('test',checks,video)
        self.assertEqual(len(calls),2)

    def test_valid_uncertainty_is_preserved_if_followup_responses_are_invalid(self):
        checks={'0:e0':{'source_summary':'철광석을 찾았다.','source_context':'','sampled_visual_evidence':[],
                         'proposed_role':'탐색','proposed_connection':'시작'}}
        video=[{'summary':'탐색','context':'철광석','reason':'과정'}]
        uncertain={'items':[{'chapter_key':'0:e0','decision':'INCONCLUSIVE','source_quote':'','claim_quote':'',
                            'reason':'불확실','uncertainty':'장면 미확인','source_quotes':[]}]}
        with patch('backend.local_ai.chat',side_effect=[uncertain,{'items':[]},{'items':[]}]) as request:
            with self.assertRaises(ModelEvidenceUncertain):
                _inspect_large_longform_review('test',checks,video)
        self.assertEqual(request.call_count,3)

    def test_invalid_unquotable_response_retries_same_packet_with_error_before_saving(self):
        checks={'0:e0':{'source_summary':'철광석을 찾아 곡괭이를 제작하려 한다.',
            'source_context':'','sampled_visual_evidence':[], 'proposed_role':'제작 목표를 설명',
            'proposed_connection':'제작 계획의 시작'}}
        video=[{'summary':'곡괭이 제작 계획','context':'철광석 탐색과 계획','reason':'제작 계획'}]
        invalid={'chapter_key':'0:e0','decision':'NO_QUOTABLE','source_quote':'','claim_quote':'',
                 'reason':'인용 없음','uncertainty':'판단 필요','source_quotes':[]}
        good={'chapter_key':'0:e0','decision':'REVIEWED','source_quote':'','claim_quote':'',
              'reason':'원문 확인','uncertainty':'실제 제작은 미확인',
              'source_quotes':[{'quote':'철광석을 찾아 곡괭이를 제작하려 한다.','summary':'제작 계획'}]}
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'review.json';calls=[]
            def request(model,instruction,data,**kwargs):
                self.assertFalse(path.exists())
                calls.append(data)
                if len(calls)==1:return {'items':[invalid]}
                self.assertEqual(data['source_parts'],calls[0]['source_parts'])
                self.assertIn('원본 내용이 포함된 조각',data['correction'])
                return {'items':[good]}
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.chat',side_effect=request):
                result=_inspect_large_longform_review('test',checks,video,checkpoint=path)
            self.assertIsNone(result['approved'])
            self.assertEqual(len(calls),2)
            self.assertEqual(len(json.loads(path.read_text(encoding='utf-8'))['packets']),1)

    def test_invalid_responses_exhaust_retry_without_saving_or_approval(self):
        checks={'0:e0':{'source_summary':'철광석을 찾았다','source_context':'','sampled_visual_evidence':[],
                         'proposed_role':'탐색','proposed_connection':'시작'}}
        video=[{'summary':'탐색','context':'철광석','reason':'과정'}]
        answer={'items':[{'chapter_key':'0:e0','decision':'NO_QUOTABLE','source_quote':'','claim_quote':'',
                          'reason':'없음','uncertainty':'판단 필요','source_quotes':[]}]}
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'review.json'
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.chat',return_value=answer) as request:
                with self.assertRaisesRegex(ValueError,'마지막 오류.*원본 내용이 포함된 조각'):
                    _inspect_large_longform_review('test',checks,video,checkpoint=path)
            self.assertEqual(request.call_count,3)
            self.assertFalse(path.exists())

    def test_unquotable_metadata_fragment_does_not_decide_video_but_is_retained(self):
        proposals=[{'evidence_id':'e0','summary':'도구 준비','context':'',
                    'sampled_visual_evidence':[{} for _ in range(7000)]}]
        stories=[{'summary':'도구 준비','context':'준비 과정','reason':'준비',
                  'chapter_plan':[{'evidence_id':'e0','role':'도구 준비','connection':'준비로 시작'}]}]
        def request(model,instruction,data,**kwargs):
            if 'source_parts' in data:
                result=[]
                for part in data['source_parts']:
                    has_quote='도구 준비' in part['source_text']
                    result.append({'chapter_key':part['chapter_key'],'decision':'REVIEWED' if has_quote else 'NO_QUOTABLE',
                        'source_quote':'','claim_quote':'','reason':'원문 인용' if has_quote else '빈 화면 메타데이터',
                        'uncertainty':'샘플 사이 미확인',
                        'source_quotes':[{'quote':'도구 준비','summary':'도구 준비'}] if has_quote else []})
                return {'items':result}
            self.assertTrue(data['chapter_claims']['0:e0']['fragment_limitations'])
            return {'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'가상 확인',
                'uncertainty':'샘플 사이 미확인',
                'supporting_evidence':[{'chapter_key':'0:e0','source_quote':'도구 준비'}]}},
                'chapter_checks':{'0:e0':{'source_quote':'도구 준비','reason':'가상 확인','role_grounded':True,
                    'explanation_specific':True,'relevance':'supported','connection':'supported'}}}
        with patch('backend.local_ai.chat',side_effect=request):
            result=review_longform_plan('test',proposals,stories)
        self.assertTrue(result['approved'])
        self.assertTrue(result['fragment_limitations']['0:e0'])
        self.assertTrue(all(v['decision']=='NO_QUOTABLE' for v in result['fragment_limitations']['0:e0']))

    def test_entire_chapter_without_quotation_remains_uncertain(self):
        proposals=[{'evidence_id':'e0','summary':'','context':'',
                    'sampled_visual_evidence':[{} for _ in range(7000)]}]
        stories=[{'summary':'준비','context':'과정','reason':'기획',
                  'chapter_plan':[{'evidence_id':'e0','role':'준비','connection':'시작'}]}]
        def request(model,instruction,data,**kwargs):
            return {'items':[{'chapter_key':p['chapter_key'],'decision':'NO_QUOTABLE','source_quote':'',
                'claim_quote':'','reason':'인용 불가','uncertainty':'내용 여부 확인 필요','source_quotes':[]}
                for p in data['source_parts']]}
        with patch('backend.local_ai.chat',side_effect=request):
            with self.assertRaises(ModelEvidenceUncertain):
                review_longform_plan('test',proposals,stories)

    def test_source_text_cannot_be_dismissed_as_unquotable_metadata(self):
        proposals,stories=outline()
        def request(model,instruction,data,**kwargs):
            return {'items':[{'chapter_key':p['chapter_key'],'decision':'NO_QUOTABLE','source_quote':'',
                'claim_quote':'','reason':'메타데이터 주장','uncertainty':'부분 자료','source_quotes':[]}
                for p in data['source_parts']]}
        with patch('backend.local_ai.chat',side_effect=request):
            with self.assertRaisesRegex(ValueError,'원본 내용이 포함된 조각'):
                review_longform_plan('test',proposals,stories)

    def test_grounded_fragments_are_separately_reviewed_as_one_nonlinear_story(self):
        proposals,stories=outline(); calls=[]
        def request(model,instruction,data,**kwargs):
            calls.append(data)
            if 'source_parts' in data:
                items=[]
                for part in data['source_parts']:
                    source=part['source_text']; key=part['chapter_key']
                    choices=['도구 준비','가'] if key=='0:e0' else ['물고기를 확인','나']
                    quote=next((q for q in choices if q in source),None)
                    if quote is None:
                        items.append({'chapter_key':key,'decision':'INCONCLUSIVE','source_quote':'',
                            'claim_quote':'','reason':'인용할 내용 없음','uncertainty':'부분 조각','source_quotes':[]})
                    else:
                        items.append({'chapter_key':key,'decision':'REVIEWED','source_quote':'',
                            'claim_quote':'','reason':'원문 인용','uncertainty':'부분 조각',
                            'source_quotes':[{'quote':quote,'summary':'원문 일부'}]})
                return {'items':items}
            self.assertEqual(list(data['chapter_claims']),['0:e1','0:e0'])
            self.assertEqual(data['chapter_claims']['0:e0']['previous_chapter_key'],'0:e1')
            self.assertTrue(all(v['fragment_evidence'] for v in data['chapter_claims'].values()))
            self.assertTrue(all(v['source_summary']=='' and v['source_context']==''
                                for v in data['chapter_claims'].values()))
            self.assertIn('not verified footage',instruction)
            self.assertIn('not continuous action',instruction)
            return {'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'가상 확인',
                    'uncertainty':'조각 사이 상황은 추가 확인 필요','supporting_evidence':[
                        {'chapter_key':'0:e1','source_quote':'물고기를 확인'},
                        {'chapter_key':'0:e0','source_quote':'도구 준비'}]}},
                    'chapter_checks':{key:{'source_quote':quote,'reason':'가상 확인','role_grounded':True,
                        'explanation_specific':True,'relevance':'supported','connection':'supported'}
                        for key,quote in [('0:e1','물고기를 확인'),('0:e0','도구 준비')]}}
        with patch('backend.local_ai.chat',side_effect=request):
            result=review_longform_plan('test',proposals,stories)
        self.assertTrue(result['approved'])
        self.assertEqual(result['review_basis'],'validated_partial_quotes_and_independent_overall_review')
        self.assertEqual(set(result['fragment_evidence']),{'0:e0','0:e1'})
        self.assertTrue(all(q['summary_is_hypothesis'] and q['uncertainty']
            for quotes in result['fragment_evidence'].values() for q in quotes))
        self.assertIn('chapter_claims',calls[-1])  # separate global model review

    def test_global_review_cannot_cite_original_text_absent_from_presented_quotes(self):
        proposals,stories=outline()
        def request(model,instruction,data,**kwargs):
            if 'source_parts' in data:
                return {'items':[{'chapter_key':p['chapter_key'],'decision':'REVIEWED',
                    'source_quote':'','claim_quote':'','reason':'원문 인용','uncertainty':'부분 자료',
                    'source_quotes':[{'quote':'가' if p['chapter_key']=='0:e0' else '나','summary':'일부'}]}
                    for p in data['source_parts']]}
            return {'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'가상 확인',
                    'uncertainty':'부분 자료','supporting_evidence':[{'chapter_key':'0:e0','source_quote':'가'}]}},
                    'chapter_checks':{key:{'source_quote':quote,'reason':'가상 확인','role_grounded':True,
                        'explanation_specific':True,'relevance':'supported','connection':'supported'}
                        for key,quote in [('0:e1','물고기를 확인'),('0:e0','도구 준비')]}}
        with patch('backend.local_ai.chat',side_effect=request):
            result=review_longform_plan('test',proposals,stories)
        self.assertFalse(result['approved'])

    def test_grounded_video_requires_source_citation_and_uncertainty(self):
        proposals,stories=outline()
        def request(model,instruction,data,**kwargs):
            if 'source_parts' in data:
                return {'items':[{'chapter_key':p['chapter_key'],'decision':'REVIEWED',
                    'source_quote':'','claim_quote':'','reason':'원문 인용','uncertainty':'부분 자료',
                    'source_quotes':[{'quote':'가' if p['chapter_key']=='0:e0' else '나','summary':'일부'}]}
                    for p in data['source_parts']]}
            return {'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'가상 확인',
                    'uncertainty':'부분 자료','supporting_evidence':[]}},'chapter_checks':{}}
        def response(model,instruction,data,**kwargs):
            result=request(model,instruction,data,**kwargs)
            if 'video_checks' in result:
                result['chapter_checks']={key:{'source_quote':quote,'reason':'가상 확인',
                    'role_grounded':True,'explanation_specific':True,'relevance':'supported',
                    'connection':'supported'} for key,quote in [('0:e1','나'),('0:e0','가')]}
            return result
        with patch('backend.local_ai.chat',side_effect=response):
            with self.assertRaisesRegex(ValueError,'근거 또는 불확실성'):
                review_longform_plan('test',proposals,stories)

    def test_selected_longform_is_not_approved_from_partial_review(self):
        proposal={'summary':'도구 준비'+'가'*30000,'reason':'준비','context':'낚시',
                  'independence_score':.5,'ranges':[{'first':0,'last':0}]}
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                return {'items':[{'id':e['id'],'source_offset':e['source_offset'],'quotes':[],
                                  'uncertainty':'부분 자료'} for e in data['entries']]}
            if 'source_parts' in data:
                return {'items':[{'chapter_key':p['chapter_key'],'decision':'INCONCLUSIVE',
                    'source_quote':'','claim_quote':'','reason':'부분 자료','uncertainty':'맥락 확인 필요','source_quotes':[]} for p in data['source_parts']]}
            return {'videos':[{'summary':'준비','reason':'준비 과정','context':'도구 준비',
                'independence_score':.5,'chapters':[{'evidence_id':'e0','role':'도구 준비',
                                                     'connection':'준비 장면'}]}]}
        with patch('backend.local_ai.chat',side_effect=request):
            with self.assertRaisesRegex(ModelEvidenceUncertain,'인용하지 못한 원본 조각'):
                select_evidence('test',[proposal],[],longform=True)

    def test_all_fragments_are_inspected_but_partial_review_does_not_approve(self):
        proposals,stories=outline(); seen=[]
        def request(model,instruction,data,**kwargs):
            seen.extend((p['chapter_key'],p['source_offset']) for p in data['source_parts'])
            return {'items':[{'chapter_key':p['chapter_key'],'decision':'INCONCLUSIVE',
                'source_quote':'','claim_quote':'','reason':'부분 자료','uncertainty':'맥락 확인 필요','source_quotes':[]} for p in data['source_parts']]}
        with patch('backend.local_ai.chat',side_effect=request):
            with self.assertRaisesRegex(ModelEvidenceUncertain,'인용하지 못한 원본 조각'):
                review_longform_plan('test',proposals,stories)
        self.assertEqual({key for key,offset in seen},{'0:e0','0:e1'})
        self.assertGreater(len(seen),2)
        self.assertEqual(seen[0][0],'0:e1')  # editorial order, not source-time sorting

    def test_contradiction_requires_exact_source_and_claim_and_never_approves(self):
        proposals,stories=outline()
        proposals[0]['summary']='도구를 완성하지 못했다'+'가'*30000
        stories[0]['summary']='도구를 완성했다'
        def request(model,instruction,data,**kwargs):
            result=[]
            for part in data['source_parts']:
                if '도구를 완성하지 못했다' in part['source_text']:
                    result.append({'chapter_key':part['chapter_key'],'decision':'CONTRADICTION',
                        'source_quote':'도구를 완성하지 못했다','claim_quote':'도구를 완성했다','reason':'완성 여부가 반대','uncertainty':'부분 자료','source_quotes':[]})
                else:result.append({'chapter_key':part['chapter_key'],'decision':'INCONCLUSIVE',
                        'source_quote':'','claim_quote':'','reason':'부분 자료','uncertainty':'맥락 확인 필요','source_quotes':[]})
            return {'items':result}
        with patch('backend.local_ai.chat',side_effect=request):
            result=review_longform_plan('test',proposals,stories)
        self.assertFalse(result['approved'])
        self.assertTrue(result['unresolved_issues'])
        self.assertEqual(next(iter(result['unresolved_issues'].values()))['source_quote'],'도구를 완성하지 못했다')

    def test_malformed_fragment_review_cannot_produce_rejection_or_approval(self):
        proposals,stories=outline()
        def request(model,instruction,data,**kwargs):
            return {'items':[{'chapter_key':p['chapter_key'],'decision':'CONTRADICTION',
                'source_quote':'없는 원문','claim_quote':'낚시 성공','reason':'조작','uncertainty':'부분 자료','source_quotes':[]} for p in data['source_parts']]}
        with patch('backend.local_ai.chat',side_effect=request):
            with self.assertRaisesRegex(ValueError,'인용'):
                review_longform_plan('test',proposals,stories)

    def test_resume_reuses_validated_fragments_only(self):
        proposals,stories=outline();calls=[]
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'outline.json'
            def interrupted(model,instruction,data,**kwargs):
                calls.append(data)
                if len(calls)>1:raise RuntimeError('중단')
                return {'items':[{'chapter_key':p['chapter_key'],'decision':'REVIEWED',
                    'source_quote':'','claim_quote':'','reason':'원문 확인','uncertainty':'맥락 확인 필요',
                    'source_quotes':[{'quote':'물고기를 확인','summary':'화면 확인'}]} for p in data['source_parts']]}
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.chat',side_effect=interrupted):
                with self.assertRaises(RuntimeError):
                    review_longform_plan('test',proposals,stories,checkpoint=path)
            self.assertEqual(len(json.loads(path.read_text(encoding='utf-8'))['packets']),1)
            def resumed(model,instruction,data,**kwargs):
                self.assertNotEqual(data,calls[0])
                return {'items':[{'chapter_key':p['chapter_key'],'decision':'INCONCLUSIVE',
                    'source_quote':'','claim_quote':'','reason':'부분 자료','uncertainty':'맥락 확인 필요','source_quotes':[]} for p in data['source_parts']]}
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.chat',side_effect=resumed) as request:
                with self.assertRaises(ModelEvidenceUncertain):
                    review_longform_plan('test',proposals,stories,checkpoint=path)
            self.assertGreater(request.call_count,0)


if __name__=='__main__':unittest.main()
