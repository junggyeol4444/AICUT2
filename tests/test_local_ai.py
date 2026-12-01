import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import json
import io
from backend.local_ai import chat, discover_chunk
from backend.local_ai import select_evidence, produce, refine_story, review_edited_story, observe_story_frames
from backend.worker_paths import current_worker_command
from backend.local_ai import build_manifest
from backend.database import Database
from backend.environment import DEFAULTS, stt_options


class LocalAiTest(unittest.TestCase):
    def test_longform_review_can_cite_only_the_retained_sampled_visual(self):
        from backend.local_ai import review_longform_plan
        frame={'source_time_sec':12,'visible':'문이 닫혀 있다','uncertain':'문 뒤는 모름'}
        proposals=[{'evidence_id':'e0','summary':'게임 화면','context':'',
                    'sampled_visual_evidence':[frame]}]
        stories=[{'summary':'닫힌 문','chapter_plan':[{'evidence_id':'e0','role':'문 상태',
                   'connection':'닫힌 문을 보여준다','sampled_visual_evidence':[frame]}]}]
        response={'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'관찰'}},
            'chapter_checks':{'0:e0':{'source_quote':'문이 닫혀 있다','reason':'화면 상태',
                'role_grounded':True,'explanation_specific':True,'relevance':'supported','connection':'supported'}}}
        with patch('backend.local_ai.chat',return_value=response) as call:
            self.assertTrue(review_longform_plan('model',proposals,stories)['approved'])
        self.assertEqual(call.call_args.args[2]['chapter_claims']['0:e0']['sampled_visual_evidence'],[frame])
        response['chapter_checks']['0:e0']['source_quote']='문을 열었다'
        with patch('backend.local_ai.chat',return_value=response):
            self.assertFalse(review_longform_plan('model',proposals,stories)['approved'])

    def test_empty_longform_with_unquoted_packets_is_uncertain_not_no_content(self):
        from backend.local_ai import ModelEvidenceUncertain
        proposals=[dict(summary=label,reason='상황',context='해당 대화의 일상 잡담',independence_score=0,
                        ranges=[dict(first=i,last=i)],visual_evidence=[{'source_time_sec':i,
                            'visible':label*20,'uncertain':'음향 미확인'}])
                   for i,label in enumerate(['대화','풍경'])]
        calls=[]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                calls.append('packet')
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                                  'quotes':[],'uncertainty':'이 조각의 내용 미확인'}
                                 for entry in data['entries']]}
            if 'proposals' in data:
                calls.append('planning')
                return {'videos':[]}
            if 'source_events' in data:
                calls.append('review')
                return {'decision':'NO_CONTENT','reason':'검토할 인용 없음','evidence':[]}
            if 'entry' in data:
                calls.append('recheck')
                return {'id':data['entry']['id'],'source_offset':data['entry']['source_offset'],
                        'decision':'UNCERTAIN','reason':'이 조각을 판정할 수 없음','quotes':[]}
            self.fail('unexpected model request')
        with patch('backend.local_ai.chat',side_effect=request),self.assertRaises(ModelEvidenceUncertain):
            select_evidence('model',proposals,[],longform=True,transport_characters=400)
        self.assertIn('packet',calls)
        self.assertIn('recheck',calls)

    def test_unquoted_fragments_rechecked_as_no_quotable_allow_independent_no_content(self):
        proposals=[dict(summary=label,reason='상황',context='일상 잡담',independence_score=0,
                        ranges=[dict(first=i,last=i)],visual_evidence=[{'source_time_sec':i,
                            'visible':label*20,'uncertain':'음향 미확인'}])
                   for i,label in enumerate(['대화','풍경'])]
        calls=[]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                calls.append('packet')
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                                  'quotes':[],'uncertainty':'원문 인용 미확인'} for entry in data['entries']]}
            if 'proposals' in data:
                calls.append('planning');return {'videos':[]}
            if 'source_events' in data:
                calls.append('review');return {'decision':'NO_CONTENT','reason':'독립 주제 없음','evidence':[]}
            if 'entry' in data:
                calls.append(('recheck',data['entry']['id'],data['entry']['source_offset']))
                return {'id':data['entry']['id'],'source_offset':data['entry']['source_offset'],
                        'decision':'NO_QUOTABLE','reason':'이 조각은 인용할 내용 없음','quotes':[]}
            self.fail('unexpected model request')
        with patch('backend.local_ai.chat',side_effect=request):
            self.assertEqual(select_evidence('model',proposals,[],longform=True,transport_characters=400),[])
        self.assertEqual({item[1] for item in calls if isinstance(item,tuple)},{'e0','e1'})
        self.assertIn('review',calls)

    def test_new_quote_from_unquoted_fragment_replans_with_verified_provenance(self):
        proposals=[dict(summary=label,reason='상황',context='일상 잡담',independence_score=0,
                        ranges=[dict(first=i,last=i)],visual_evidence=[{'source_time_sec':i,
                            'visible':label*20,'uncertain':'음향 미확인'}])
                   for i,label in enumerate(['대화','풍경'])]
        calls=[]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                                  'quotes':[],'uncertainty':'원문 인용 미확인'} for entry in data['entries']]}
            if 'entry' in data:
                entry=data['entry'];calls.append(('recheck',entry['id']))
                if entry['id']=='e0':
                    return {'id':'e0','source_offset':entry['source_offset'],'decision':'RELEVANT',
                            'reason':'대화 근거 발견','quotes':[{'text':'대화','summary':'대화가 언급됨'}]}
                return {'id':entry['id'],'source_offset':entry['source_offset'],
                        'decision':'NO_QUOTABLE','reason':'이 조각은 인용할 내용 없음','quotes':[]}
            if 'source_events' in data:
                return {'decision':'NO_CONTENT','reason':'독립 주제 없음','evidence':[]}
            if 'proposals' in data:
                calls.append('planning')
                if calls.count('planning')==1:return {'videos':[]}
                self.assertIn('packet_evidence.recheck',data['correction'])
                rechecks=[part['recheck'] for p in data['proposals'] for part in p['packet_evidence'] if 'recheck' in part]
                relevant=[r for r in rechecks if r['decision']=='RELEVANT']
                self.assertTrue(relevant)
                self.assertTrue(relevant[0]['quotes'][0]['summary_is_hypothesis'])
                self.assertNotIn('text',relevant[0]['quotes'][0])
                return {'videos':[{'summary':'대화','reason':'내용 확인','context':'대화의 상황',
                    'independence_score':0.5,'chapters':[{'evidence_id':'e0',
                    'role':'대화 소개','connection':'대화 상황을 소개'}]}]}
            self.fail('unexpected model request')
        with patch('backend.local_ai.chat',side_effect=request), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'근거 확인'}):
            result=select_evidence('model',proposals,[],longform=True,transport_characters=400)
        self.assertEqual(len(result),1)
        self.assertEqual(calls.count('planning'),2)
        self.assertEqual(result[0]['ranges'],[{'first':0,'last':0}])

    def test_relevant_quote_cannot_hide_another_uncertain_fragment(self):
        from backend.local_ai import ModelEvidenceUncertain
        proposals=[dict(summary=label,reason='상황',context='일상 잡담',independence_score=0,
                        ranges=[dict(first=i,last=i)],visual_evidence=[{'source_time_sec':i,
                            'visible':label*20,'uncertain':'음향 미확인'}])
                   for i,label in enumerate(['대화','풍경'])]
        rechecked=[]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                                  'quotes':[],'uncertainty':'원문 인용 미확인'} for entry in data['entries']]}
            if 'proposals' in data:return {'videos':[]}
            if 'source_events' in data:return {'decision':'NO_CONTENT','reason':'독립 주제 없음','evidence':[]}
            if 'entry' in data:
                entry=data['entry'];rechecked.append(entry['id'])
                if entry['id']=='e0':
                    return {'id':'e0','source_offset':entry['source_offset'],'decision':'RELEVANT',
                            'reason':'대화 발견','quotes':[{'text':'대화','summary':'대화 언급'}]}
                return {'id':entry['id'],'source_offset':entry['source_offset'],
                        'decision':'UNCERTAIN','reason':'이 조각 판정 불가','quotes':[]}
            self.fail('unexpected model request')
        with patch('backend.local_ai.chat',side_effect=request),self.assertRaises(ModelEvidenceUncertain):
            select_evidence('model',proposals,[],longform=True,transport_characters=400)
        self.assertEqual(set(rechecked),{'e0','e1'})

    def test_reviewed_empty_longform_remains_valid_no_content(self):
        proposals=[dict(summary=label,reason='상황',context='해당 대화의 일상 잡담',independence_score=0,
                        ranges=[dict(first=i,last=i)],visual_evidence=[{'source_time_sec':i,
                            'visible':label*20,'uncertain':'음향 미확인'}])
                   for i,label in enumerate(['대화','풍경'])]
        calls=[]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                calls.append('packet')
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                    'quotes':[{'text':'대화' if '대화' in entry['source_text'] else '풍경',
                               'summary':'해당 원문에 언급된 내용'}],
                    'uncertainty':'방송의 나머지 부분은 여기서 알 수 없음'} for entry in data['entries']]}
            if 'proposals' in data:
                calls.append('planning')
                self.assertTrue(all(any(p['quotes'] for p in proposal['packet_evidence'])
                                    for proposal in data['proposals']))
                return {'videos':[]}
            if 'source_events' in data:
                calls.append('review')
                self.assertEqual({p['evidence_id'] for p in data['source_events']},{'e0','e1'})
                return {'decision':'NO_CONTENT','reason':'제공된 상황에서 관련된 주제가 없음',
                        'evidence':[{'evidence_id':event['evidence_id'],'quote':event['summary']}
                                    for event in data['source_events']]}
            self.fail('unexpected model request')
        with patch('backend.local_ai.chat',side_effect=request):
            self.assertEqual(select_evidence('model',proposals,[],longform=True,transport_characters=400),[])
        self.assertIn('packet',calls)
        self.assertIn('review',calls)

    def test_empty_longform_gets_independent_review_and_replans_only_with_evidence(self):
        proposal=dict(summary='낚시 준비',reason='준비',context='목표',independence_score=0,
                      ranges=[dict(first=0,last=0)])
        review={'decision':'SUPPORTED','reason':'낚시 준비 설명이 있음',
                'evidence':[{'evidence_id':'e0','quote':'낚시 준비'}]}
        outline=dict(summary='낚시 준비',reason='준비 과정',context='도구 준비',independence_score=.5,
            chapters=[dict(evidence_id='e0',role='준비 과정',connection='준비부터 설명')])
        with patch('backend.local_ai.chat',side_effect=[{'videos':[]},review,{'videos':[outline]}]) as model, \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'검토'}):
            result=select_evidence('model',[proposal],[],longform=True)
        self.assertEqual(len(result),1)
        self.assertIn('낚시 준비',model.call_args.args[2]['correction'])
        with patch('backend.local_ai.chat',side_effect=[{'videos':[]},
                {'decision':'NO_CONTENT','reason':'독립 주제 없음','evidence':[]}]) as model:
            self.assertEqual(select_evidence('model',[proposal],[],longform=True),[])
        self.assertEqual(model.call_count,2)
        from backend.local_ai import ModelEvidenceUncertain
        with patch('backend.local_ai.chat',side_effect=[{'videos':[]},
                {'decision':'UNCERTAIN','reason':'근거 부족','evidence':[]}]),self.assertRaises(ModelEvidenceUncertain):
            select_evidence('model',[proposal],[],longform=True)

    def test_longform_packets_keep_all_events_for_global_nonlinear_planning(self):
        proposals=[dict(summary=label,reason='방송 관찰',context='맥락',independence_score=0,
                        ranges=[dict(first=first,last=first)],visual_evidence=[{'source_time_sec':first,
                            'visible':label*120,'uncertain':'샘플 사이 미확인'}])
                   for label,first in [('준비',0),('결과',9)]]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                return {'items':[{'id':entry['id'],
                    'source_offset':entry['source_offset'],
                    'quotes':[{'text':'준비','summary':'준비가 언급됨'}] if '준비' in entry['source_text'] else [],
                    'uncertainty':'부분 내용이며 나머지 확인 필요'} for entry in data['entries']]}
            self.assertEqual([p['evidence_id'] for p in data['proposals']],['e0','e1'])
            self.assertTrue(all(p['packet_evidence'] for p in data['proposals']))
            quotes=[q for p in data['proposals'] for packet in p['packet_evidence'] for q in packet['quotes']]
            self.assertTrue(quotes)
            self.assertTrue(all('text' not in q and q['summary_is_hypothesis'] for q in quotes))
            return {'videos':[dict(summary='도전 과정',reason='목표의 전개',context='준비와 결과',
                independence_score=.5,chapters=[dict(evidence_id='e1',role='결과 확인',connection='결과로 시작'),
                dict(evidence_id='e0',role='앞선 준비',connection='이전 상황 회상')])]}
        with patch('backend.local_ai.chat',side_effect=request) as call,patch(
                'backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'근거 확인'}) as review:
            result=select_evidence('model',proposals,[],longform=True,transport_characters=300)
        self.assertGreater(call.call_count,1)
        self.assertEqual([(cut['first'],cut['last']) for cut in result[0]['ranges']],[(9,9),(0,0)])
        self.assertTrue(review.call_args.args[1][0]['sampled_visual_evidence'])

    def test_packet_planning_does_not_reinsert_large_source_descriptions(self):
        huge_summary='낚시 준비 '*5000
        proposals=[dict(summary=huge_summary,reason='준비 장면',context='낚시 준비 과정',
                        independence_score=0,ranges=[dict(first=0,last=0)]),
                   dict(summary='잡은 물고기를 확인',reason='결과 장면',context='낚시 결과',
                        independence_score=0,ranges=[dict(first=9,last=9)])]
        def request(model,instruction,data,**kwargs):
            if 'entries' in data:
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                    'quotes':[{'text':'낚시 준비','summary':'낚시 준비가 언급됨'}]
                             if '낚시 준비' in entry['source_text'] else [],
                    'uncertainty':'부분 자료는 전체 맥락 확인 필요'} for entry in data['entries']]}
            self.assertEqual([p['evidence_id'] for p in data['proposals']],['e0','e1'])
            self.assertTrue(all('summary' not in p and 'reason' not in p and 'context' not in p
                                for p in data['proposals']))
            self.assertLess(len(json.dumps(data,ensure_ascii=False)),len(huge_summary))
            self.assertTrue(all(p['packet_evidence'] for p in data['proposals']))
            self.assertTrue(any(q['summary_is_hypothesis'] and q['quote_end']>q['quote_start']
                                for p in data['proposals'] for part in p['packet_evidence']
                                for q in part['quotes']))
            return {'videos':[dict(summary='낚시',reason='준비와 결과',context='낚시 과정',
                independence_score=.5,chapters=[dict(evidence_id='e0',role='준비',connection='준비 상황'),
                dict(evidence_id='e1',role='결과',connection='준비 후 결과')])]}
        with patch('backend.local_ai.chat',side_effect=request),patch(
                'backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'확인'}) as review:
            result=select_evidence('model',proposals,[],longform=True,transport_characters=12000)
        self.assertEqual([cut['first'] for cut in result[0]['ranges']],[0,9])
        self.assertEqual(review.call_args.args[1][0]['summary'],huge_summary)
        self.assertEqual(review.call_args.args[1][1]['summary'],'잡은 물고기를 확인')

    def test_context_overflow_does_not_silently_truncate_or_retry_same_input(self):
        from urllib.error import HTTPError
        from backend.local_ai import ModelInputTooLarge
        requests=[]
        def fail(request, **kwargs):
            requests.append(json.loads(request.data))
            raise HTTPError(request.full_url,400,'bad request',{},io.BytesIO(
                b'{"error":"request exceeds the available context size"}'))
        with patch('backend.local_ai.urllib.request.build_opener',return_value=SimpleNamespace(open=fail)):
            with self.assertRaises(ModelInputTooLarge):
                chat('model','instruction',{'source':'evidence'})
        self.assertEqual(len(requests),1)
        self.assertIs(requests[0]['truncate'],False)
        self.assertIs(requests[0]['shift'],False)

    def test_dialogue_refinement_preserves_planned_nonlinear_playback_order(self):
        rows=[{'start_sec':i*10,'end_sec':i*10+5,'text':f'대사 {i}'} for i in range(4)]
        story={'summary':'사건의 회상','composition_mode':'longform',
               'ranges':[{'first':2,'last':3},{'first':0,'last':1}]}
        answer={'decisions':[{'first':0,'last':1,'action':'KEEP','reason':'앞선 맥락'},
                             {'first':2,'last':3,'action':'KEEP','reason':'현재 상황'}]}
        with patch('backend.local_ai.chat',return_value=answer) as call:
            result=refine_story('model',story,rows)
        self.assertEqual([line['id'] for line in call.call_args.args[2]['transcript']],[2,3,0,1])
        self.assertEqual([(cut['first'],cut['last']) for cut in result['ranges']],[(2,3),(0,1)])

    def test_empty_context_replans_and_generic_connection_is_not_approved(self):
        proposal=dict(summary='재료 발견',reason='진전',context='',independence_score=0,
                      ranges=[dict(first=0,last=0)])
        invalid=dict(summary='재료 확보',reason='진행',context=' ',independence_score=.5,
                     chapters=[dict(evidence_id='e0',role='summary',connection='start')])
        corrected={**invalid,'context':'재료를 찾는 과정',
                   'chapters':[dict(evidence_id='e0',role='재료 발견',connection='찾기 시작')]} 
        with patch('backend.local_ai.chat',side_effect=[{'videos':[invalid]},{'videos':[corrected]}]) as call, \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'근거 일치'}):
            result=select_evidence('test',[proposal],[],longform=True)
        self.assertEqual(call.call_count,2)
        self.assertIn('progression',call.call_args.args[2]['correction'])
        self.assertEqual(result[0]['context'],'재료를 찾는 과정')
        from backend.local_ai import review_longform_plan
        review_response={'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'일치'}},
            'chapter_checks':{'0:e0':{'source_quote':'재료 발견','reason':'역할과 연결이 표식뿐',
                'role_grounded':True,'explanation_specific':False,'relevance':'supported','connection':'supported'}}}
        with patch('backend.local_ai.chat',return_value=review_response):
            result=review_longform_plan('test',[dict(evidence_id='e0',summary='재료 발견',context='')],
                [dict(summary='재료 확보',context='재료를 찾는 과정',chapter_plan=[
                    dict(evidence_id='e0',role='summary',connection='start')])])
        self.assertFalse(result['approved'])
        self.assertIn('표식뿐',result['reason'])

    def test_moved_unsupported_claim_survives_repeated_reviews(self):
        from backend.local_ai import review_longform_plan
        proposals = [dict(evidence_id='e0', summary='재료를 발견했다.', context='')]
        stories = [dict(summary='재료 확보', chapter_plan=[
            dict(evidence_id='e0', role='발견', connection='판매 완료 후 발견')])]
        issue = {'grounded':False, 'unsupported_claim':'판매 완료', 'reason':'판매 근거 없음'}
        feedback = {'previous_videos':[], 'video_checks':{'0':issue}}
        for attempt in range(2):
            response = {
                'video_checks':{'0':{'grounded':True, 'unsupported_claim':'', 'reason':'주제 일치'}},
                'chapter_checks':{'0:e0':{'explanation_specific':True,'role_grounded':True, 'relevance':'supported',
                    'connection':'supported', 'source_quote':'재료를 발견했다.', 'reason':'발견'}},
                'revision_checks':{'video:0':{'resolved':False, 'reason':'판매 주장이 연결 문구에 남음'}}}
            with patch('backend.local_ai.chat', return_value=response) as call:
                review = review_longform_plan('test', proposals, stories, feedback)
            self.assertFalse(review['approved'])
            self.assertEqual(review['unresolved_issues']['video:0'], issue)
            self.assertEqual(call.call_args.args[2]['previous_rejection'], feedback)
            feedback = {**review, 'previous_videos':stories}
        stories[0]['chapter_plan'][0]['connection'] = '재료 확보의 시작'
        response['revision_checks']['video:0'] = {
            'resolved':True, 'reason':'판매 주장이 모든 항목에서 제거됨'}
        with patch('backend.local_ai.chat', return_value=response):
            review = review_longform_plan('test', proposals, stories, feedback)
        self.assertTrue(review['approved'])
        self.assertEqual(review['unresolved_issues'], {})

    def test_revision_cannot_pass_without_rechecking_previous_objections(self):
        from backend.local_ai import review_longform_plan
        proposals = [dict(evidence_id='e0', summary='재료 발견', context='')]
        stories = [dict(summary='재료 확보', chapter_plan=[
            dict(evidence_id='e0', role='발견', connection='준비')])]
        response = {'video_checks':{'0':{}}, 'chapter_checks':{'0:e0':{}}}
        with patch('backend.local_ai.chat', return_value=response):
            with self.assertRaisesRegex(ValueError, '수정 검토가 누락'):
                review_longform_plan('test', proposals, stories, {'reason':'이동 근거 없음'})

    def test_overall_approval_cannot_override_unsupported_chapter_or_invented_quote(self):
        from backend.local_ai import review_longform_plan
        proposals=[dict(evidence_id='e0',summary='재료를 발견했다.',context='')]
        stories=[dict(summary='재료 확보',chapter_plan=[dict(evidence_id='e0',role='진전',connection='발견')])]
        for relevance, quote, approved in [('supported','재료를 발견했다.',True),
                                            ('unrelated','재료를 발견했다.',False),
                                            ('supported','검 제작을 완료했다.',False),
                                            ('supported','재료를  발견했다.',True)]:
            response={
                'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'사실 일치'}},'chapter_checks':{'0:e0':{
                'explanation_specific':True,'role_grounded':True,'relevance':relevance,'connection':'supported','source_quote':quote,'reason':'근거 검토'}}}
            with self.subTest(relevance=relevance,quote=quote), patch('backend.local_ai.chat',return_value=response):
                result=review_longform_plan('test',proposals,stories)
                self.assertEqual(result['approved'],approved)

    def test_video_description_cannot_invent_outcome_from_supported_chapters(self):
        from backend.local_ai import review_longform_plan
        proposals=[dict(evidence_id='e0',summary='재료를 발견했다.',context='')]
        stories=[dict(summary='완제품 판매 성공',context='판매했다',chapter_plan=[
            dict(evidence_id='e0',role='준비',connection='재료 확보')])]
        response={'approved':True,'reason':'장면 연결 가능',
            'video_checks':{'0':{'grounded':False,'unsupported_claim':'판매 성공','reason':'판매 근거 없음'}},
            'chapter_checks':{'0:e0':{'explanation_specific':True,'role_grounded':True,'relevance':'supported','connection':'supported',
                'source_quote':'재료를 발견했다.','reason':'준비 단계'}}}
        with patch('backend.local_ai.chat',return_value=response):
            result=review_longform_plan('test',proposals,stories)
        self.assertFalse(result['approved'])
        self.assertIn('판매 성공',result['reason'])

    def test_relevant_chapter_cannot_borrow_an_omitted_chapters_action(self):
        from backend.local_ai import review_longform_plan
        proposals=[dict(evidence_id='e0',summary='재료를 발견했다.',context=''),
                   dict(evidence_id='e1',summary='공방으로 이동했다.',context='')]
        stories=[dict(summary='재료 확보',chapter_plan=[
            dict(evidence_id='e0',role='공방 이동',connection='탐색의 진행')])]
        response={'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'주제 일치'}},
            'chapter_checks':{'0:e0':{'explanation_specific':True,'role_grounded':False,'relevance':'supported','connection':'supported',
                'source_quote':'재료를 발견했다.','reason':'이동은 제외된 e1에만 있다'}}}
        with patch('backend.local_ai.chat',return_value=response) as call:
            result=review_longform_plan('test',proposals,stories)
        self.assertFalse(result['approved'])
        self.assertEqual(call.call_args.args[2]['video_claims'][0]['retained_evidence_ids'],['e0'])
        self.assertEqual(list(call.call_args.args[2]['chapter_claims']),['0:e0'])

    def test_review_keeps_distant_source_context_without_copying_previous_chapter(self):
        from backend.local_ai import review_longform_plan
        huge='도구 준비'+'가'*12000
        proposals=[dict(evidence_id='e0',summary=huge,context=''),
                   dict(evidence_id='e1',summary='물고기를 확인했다',context='')]
        stories=[dict(summary='낚시 과정',context='준비와 결과',reason='과정',chapter_plan=[
            dict(evidence_id='e1',role='결과 확인',connection='결과 장면'),
            dict(evidence_id='e0',role='도구 준비',connection='앞선 준비를 회상')])]
        response={'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'일치'}},
            'chapter_checks':{key:{'source_quote':quote,'reason':'자료 일치','role_grounded':True,
                'explanation_specific':True,'relevance':'supported','connection':'supported'}
                for key,quote in [('0:e1','물고기를 확인했다'),('0:e0','도구 준비')]}}
        with patch('backend.local_ai.chat',return_value=response) as call:
            result=review_longform_plan('test',proposals,stories)
        self.assertTrue(result['approved'])
        data=call.call_args.args[2]; claims=data['chapter_claims']
        self.assertEqual(list(claims),['0:e1','0:e0'])
        self.assertIsNone(claims['0:e1']['previous_chapter_key'])
        self.assertEqual(claims['0:e0']['previous_chapter_key'],'0:e1')
        self.assertEqual(claims['0:e0']['source_summary'],huge)
        self.assertNotIn('source_proposals',data)
        self.assertEqual(json.dumps(data,ensure_ascii=False).count(huge),1)

    def test_repeated_topic_alternatives_are_rejected_before_review(self):
        proposal=dict(summary='재료 확보',reason='진전',context='',independence_score=0,
                      ranges=[dict(first=0,last=0)])
        outline=dict(summary='재료 확보',reason='진전',context='재료 획득',independence_score=.5,
                     chapters=[dict(evidence_id='e0',role='발견',connection='목표의 진전')])
        with patch('backend.local_ai.chat',return_value={'videos':[outline,dict(outline)]}) as call, \
             patch('backend.local_ai.review_longform_plan') as review:
            with self.assertRaisesRegex(ValueError,'same topic'):
                select_evidence('test',[proposal],[],longform=True)
        review.assert_not_called()
        self.assertEqual(call.call_count,3)
        self.assertEqual(call.call_args.kwargs['schema']['properties']['videos']['maxItems'],1)

    def test_replanning_receives_rejected_draft_and_chapter_specific_feedback(self):
        proposal=dict(summary='재료 확보',reason='진전',context='',independence_score=0,
                      ranges=[dict(first=0,last=0)])
        outline=dict(summary='재료 확보',reason='진전',context='발견',independence_score=.5,
                     chapters=[dict(evidence_id='e0',role='진전',connection='잘못된 원인')])
        rejection={'approved':False,'reason':'인과 관계를 제거하세요',
            'video_checks':{'0':{'grounded':False,'unsupported_claim':'완료','reason':'계획뿐'}},'chapter_checks':{
            '0:e0':{'connection':'unsupported','reason':'근거 없는 원인'}}}
        with patch('backend.local_ai.chat',return_value={'videos':[outline]}) as call, patch(
                'backend.local_ai.review_longform_plan',side_effect=[rejection,{'approved':True,'reason':'수정 확인'}]):
            select_evidence('test',[proposal],[],longform=True)
        feedback=call.call_args.args[2]['revision_feedback']
        self.assertEqual(feedback['chapter_checks'],rejection['chapter_checks'])
        self.assertEqual(feedback['video_checks'],rejection['video_checks'])
        self.assertEqual(feedback['previous_videos'][0]['chapters'],outline['chapters'])

    def test_longform_recomposition_retains_original_discovery_without_reanalyzing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'input.json';output=root/'output.json'
            rows=[{'start_sec':0,'end_sec':2,'text':'준비'}, {'start_sec':8,'end_sec':10,'text':'결과'}]
            story={'summary':'하나의 도전','reason':'준비와 결과','context':'같은 목표','independence_score':0,
                   'ranges':[{'first':0,'last':0},{'first':1,'last':1}]}
            source.write_text(json.dumps({'transcript':rows}),encoding='utf-8')
            args=SimpleNamespace(input=str(source),output=str(output),ollama_model='test')
            with patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}),patch(
                'backend.local_ai.select_evidence',return_value=[]):
                produce(args)
            manifest=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(len(manifest['events']),1)
            self.assertEqual([(m['start_sec'],m['end_sec']) for m in manifest['events'][0]['mentions']],[(0,2),(8,10)])
            source.write_text(json.dumps({'transcript':rows,'reuse_discovered_events':True,**manifest}),encoding='utf-8')
            args.output=str(root/'recomposed.json')
            with patch('backend.local_ai.discover_chunk',side_effect=AssertionError('must reuse source events')),patch(
                'backend.local_ai.select_evidence',return_value=[]) as select:
                produce(args)
            self.assertEqual(select.call_args.args[1][0]['ranges'],[
                {'first':0,'last':0,'reason':'하나의 도전'}, {'first':1,'last':1,'reason':'하나의 도전'}])

    def test_legacy_derived_events_restore_from_saved_transcript_instead_of_failing(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'input.json'
            source.write_text(json.dumps({'transcript':[{'start_sec':0,'end_sec':2,'text':'내용'}],
                'reuse_discovered_events':True,'events':[{'event_id':'derived'}],
                'candidates':[{'candidate_id':'c','event_ids':['derived']}],
                'episodes':[{'candidate_ids':['c'],'metadata':{'composition_mode':'longform'}}]}),encoding='utf-8')
            with patch('backend.local_ai.discover_chunk',return_value={'stories':[]}) as discover:
                produce(SimpleNamespace(input=str(source),output=str(root/'out.json'),ollama_model='test'))
            discover.assert_called_once()

    def test_longform_joins_chapters_without_repeating_overlapping_evidence(self):
        proposals = [dict(summary='준비', reason='맥락', context='', independence_score=0,
                          ranges=[dict(first=0,last=2)]),
                     dict(summary='시도와 결과', reason='진행', context='', independence_score=0,
                          ranges=[dict(first=2,last=5)])]
        with patch('backend.local_ai.chat', return_value={'videos': [dict(summary='도전 과정',
                reason='준비에서 결과로',context='준비 다음 시도와 결과',independence_score=0.8,
                chapters=[dict(evidence_id='e0',role='준비',connection='시작'),dict(evidence_id='e1',role='결과',connection='시도 이후')])]}) as call, patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'근거 일치'}) as review:
            result=select_evidence('test',proposals,[],longform=True)[0]
        self.assertEqual(result['composition_mode'],'longform')
        self.assertEqual([(r['first'],r['last']) for r in result['ranges']],[(0,2),(3,5)])
        self.assertEqual(len(result['chapter_plan']),2)
        self.assertIn('LONG-FORM',call.call_args.args[1])
        reviewed = review.call_args.args[2][0]
        self.assertEqual(reviewed['chapter_plan'][1]['ranges'], [dict(first=3,last=5)])
        self.assertNotIn('outline_review', reviewed)

    def test_overlap_review_uses_only_retained_dialogue_and_frames(self):
        rows=[{'start_sec':i*10,'end_sec':i*10+5,'text':text} for i,text in
              enumerate(['도전 준비','시도','성공했다','계속 시도','다시 준비'])]
        proposals=[dict(summary='준비와 성공',reason='진전',context='',independence_score=0,
                        ranges=[dict(first=0,last=2)]),
                   dict(summary='성공 후 진행',reason='진전',context='성공',independence_score=0,
                        ranges=[dict(first=2,last=4)],visual_evidence=[
                            {'source_time_sec':22,'visible':'성공 화면'},
                            {'source_time_sec':32,'visible':'다시 시도'}])]
        outline=dict(summary='도전 과정',reason='시도',context='준비와 시도',independence_score=.5,
            chapters=[dict(evidence_id='e0',role='준비',connection='시작'),
                      dict(evidence_id='e1',role='성공',connection='성공 이후')])
        with patch('backend.local_ai.chat',return_value={'videos':[outline]}),patch(
                'backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'검사'}) as review:
            select_evidence('test',proposals,[],longform=True,rows=rows)
        second=review.call_args.args[2][0]['chapter_plan'][1]
        self.assertEqual(second['retained_source_text'],'계속 시도 다시 준비')
        self.assertEqual(second['summary'],'계속 시도 다시 준비')
        self.assertEqual([f['source_time_sec'] for f in second['sampled_visual_evidence']],[32])
        response={'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'일치'}},
            'chapter_checks':{'0:e0':{'source_quote':'준비와 성공','reason':'준비','role_grounded':True,
                'explanation_specific':True,'relevance':'supported','connection':'supported'},
                '0:e1':{'source_quote':'성공','reason':'이 대사는 제거됨','role_grounded':True,
                'explanation_specific':True,'relevance':'supported','connection':'supported'}}}
        from backend.local_ai import review_longform_plan
        with patch('backend.local_ai.chat',return_value=response) as call:
            verdict=review_longform_plan('test',[dict(evidence_id='e0',summary='준비와 성공',context=''),
                dict(evidence_id='e1',summary='성공 후 진행',context='성공')],review.call_args.args[2])
        self.assertFalse(verdict['approved'])
        self.assertEqual(call.call_args.args[2]['chapter_claims']['0:e1']['source_summary'],'계속 시도 다시 준비')

    def test_empty_or_duplicate_chapter_requires_replanning(self):
        proposal = dict(summary='도전', reason='맥락', context='', independence_score=0,
                        ranges=[dict(first=0,last=2)])
        for second in ('e0', 'e1'):
            with self.subTest(second=second):
                outline = dict(summary='도전 과정', reason='진행', context='준비와 결과',
                               independence_score=0.8, chapters=[
                                   dict(evidence_id='e0', role='준비', connection='시작'),
                                   dict(evidence_id=second, role='결과', connection='이후')])
                repaired = {**outline, 'chapters': outline['chapters'][:1]}
                with patch('backend.local_ai.chat', side_effect=[{'videos':[outline]}, {'videos':[repaired]}]) as call, patch(
                        'backend.local_ai.review_longform_plan', return_value={'approved':True,'reason':'근거 일치'}) as review:
                    result = select_evidence('test', [proposal, proposal], [], longform=True)
                self.assertEqual(call.call_count, 2)
                self.assertTrue(call.call_args.args[2]['correction'])
                self.assertEqual(review.call_count, 1)
                self.assertEqual(len(result[0]['chapter_plan']), 1)

    def test_unsupported_longform_connection_is_retried_and_not_accepted(self):
        proposal=dict(summary='사냥 통계',reason='통계',context='',independence_score=0,ranges=[dict(first=0,last=0)])
        outline=dict(summary='사냥으로 돈 벌기',reason='추측',context='추측',independence_score=0.5,chapters=[dict(evidence_id='e0',role='수입',connection='추측')])
        with patch('backend.local_ai.chat',return_value={'videos':[outline]}), patch(
                'backend.local_ai.review_longform_plan',return_value={'approved':False,'reason':'수입 인과관계 근거 없음'}) as review:
            with self.assertRaisesRegex(ValueError, '수입 인과관계 근거 없음'):
                select_evidence('test',[proposal],[],longform=True)
        self.assertEqual(review.call_count,3)

    def test_longform_review_keeps_setup_in_context_of_later_payoff(self):
        story=dict(summary='전체 도전', composition_mode='longform',
                   ranges=[dict(first=0,last=0),dict(first=1,last=1)],
                   editorial_focus={'event':'준비와 결과'}, chapter_plan=[
                       dict(evidence_id='e0',summary='준비',ranges=[dict(first=0,last=0)]),
                       dict(evidence_id='e1',summary='결과',ranges=[dict(first=1,last=1)])])
        chapter=dict(decision='APPROVE',reason='장 역할',keep_cut_ids=[0],anchor_cut_ids=[0],supported_summary='근거 요약')
        final=dict(decision='APPROVE',reason='준비와 결과 연결',title='도전',context='도전 과정',
                   chapters={'e1':dict(role='결과',connection='이후'),'e0':dict(role='준비',connection='시작')})
        with patch('backend.local_ai.chat',side_effect=[chapter,chapter,final]) as call, patch(
                'backend.local_ai.review_longform_plan',
                return_value={'approved':True,'reason':'실제 대사와 일치'}) as grounding:
            result=review_edited_story('test',story,[{'text':'준비하자'},{'text':'성공했다'}])
        self.assertEqual(result['decision'],'APPROVE')
        self.assertEqual(len(result['chapter_reviews']),2)
        self.assertEqual([c['evidence_id'] for c in result['grounded_chapter_plan']],['e0','e1'])
        self.assertTrue(all('one chapter INSIDE' in c.args[1] for c in call.call_args_list[:2]))
        self.assertTrue(all('incomplete setups with no supported outcome' not in c.args[1] for c in call.call_args_list))
        self.assertEqual(call.call_args.args[2]['retained_chapters'][0]['anchor_dialogue'],[{'id':0,'text':'준비하자'}])
        self.assertEqual([p['summary'] for p in grounding.call_args.args[1]], ['준비하자','성공했다'])

    def test_final_longform_cannot_override_ranges_or_skip_claim_grounding(self):
        story = dict(summary='재료 확보', composition_mode='longform',
                     ranges=[dict(first=0,last=0)], chapter_plan=[
                         dict(evidence_id='e0',summary='준비',ranges=[dict(first=0,last=0)])])
        chapter = dict(decision='APPROVE',reason='준비',keep_cut_ids=[0],
                       anchor_cut_ids=[0],supported_summary='재료 확보')
        for fields in ({'role':'준비','connection':'시작','ranges':[{'first':99,'last':100}]},
                       {'role':'','connection':'시작'}, {'role':123,'connection':'시작'}):
            final = dict(decision='APPROVE',reason='연결',title='재료 확보',
                         context='재료를 찾음',chapters={'e0':fields})
            with patch('backend.local_ai.chat',side_effect=[chapter,final]), patch(
                    'backend.local_ai.review_longform_plan') as grounding:
                with self.assertRaisesRegex(ValueError, '역할과 연결 설명만'):
                    review_edited_story('test',story,[{'text':'재료를 찾았다'}])
            grounding.assert_not_called()
        final = dict(decision='APPROVE',reason='판매 완료',title='판매 성공',
                     context='재료를 팔았다',chapters={'e0':{'role':'판매','connection':'수익 발생'}})
        with patch('backend.local_ai.chat',side_effect=[chapter,dict(final),dict(final)]), patch(
                'backend.local_ai.review_longform_plan',
                return_value={'approved':False,'reason':'판매 대사 없음'}):
            result = review_edited_story('test',story,[{'text':'재료를 찾았다'}])
        self.assertEqual(result['decision'],'REJECT')
        self.assertEqual(result['kept_ranges'],[])
        self.assertIn('판매 대사 없음',result['reason'])
        corrected = dict(decision='APPROVE',reason='재료 발견',title='재료 확보',
                         context='발견 과정',chapters={'e0':{'role':'발견','connection':'준비'}})
        with patch('backend.local_ai.chat',side_effect=[chapter,dict(final),corrected]) as call, patch(
                'backend.local_ai.review_longform_plan',
                side_effect=[{'approved':False,'reason':'판매 대사 없음'},
                             {'approved':True,'reason':'발견 근거 있음'}]) as grounding:
            result = review_edited_story('test',story,[{'text':'재료를 찾았다'}])
        self.assertEqual(result['decision'],'APPROVE')
        self.assertEqual(result['grounded_summary'],'재료 확보')
        self.assertEqual(result['kept_ranges'][0]['first'],0)
        self.assertIn('판매 대사 없음', call.call_args.args[2]['previous_rejection']['reason'])
        self.assertEqual(grounding.call_count,2)

    def test_dropping_unrelated_chapter_still_requires_full_video_continuity(self):
        story=dict(summary='가설',composition_mode='longform',ranges=[dict(first=0,last=1)],
                   chapter_plan=[dict(evidence_id='e0',summary='잡담',ranges=[dict(first=0,last=0)]),
                                 dict(evidence_id='e1',summary='결과',ranges=[dict(first=1,last=1)])])
        with patch('backend.local_ai.chat',side_effect=[
            dict(decision='REJECT',reason='주제 밖',keep_cut_ids=[],anchor_cut_ids=[],supported_summary=''),
            dict(decision='APPROVE',reason='반응',keep_cut_ids=[0],anchor_cut_ids=[0],supported_summary='놀랐다'),
            dict(decision='REJECT',reason='배경이 없어 이해할 수 없다',title='',context='',chapters=[])]) as call:
            result=review_edited_story('test',story,[{'text':'일정 잡담'},{'text':'놀랐다'}])
        self.assertEqual(result['decision'],'REJECT')
        self.assertEqual(result['kept_ranges'],[])
        self.assertEqual(len(call.call_args.args[2]['retained_chapters']),1)

    def test_optional_repair_failure_preserves_rejection_and_other_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'input.json').write_text(json.dumps({'production_mode':'highlight','transcript': [
                {'start_sec': i, 'end_sec': i+1, 'text': '대사'} for i in range(3)]}), encoding='utf-8')
            rejected = {'summary': '제외', 'reason': '검토', 'independence_score': .5,
                        'ranges': [{'first': 0, 'last': 1}], 'edit_decisions': []}
            accepted = {'summary': '유지', 'reason': '검토', 'independence_score': .5,
                        'ranges': [{'first': 2, 'last': 2, 'reason': '완결'}], 'edit_decisions': []}
            with patch('backend.local_ai.chat', return_value={'stories': [rejected, accepted]}), \
                 patch('backend.local_ai.select_evidence', return_value=[rejected, accepted]), \
                 patch('backend.local_ai.refine_story', side_effect=[dict(rejected), ValueError('overlap'), dict(accepted)]), \
                 patch('backend.local_ai.review_edited_story', side_effect=[
                     {'decision': 'REJECT', 'reason': '관련 없는 대사'},
                     {'decision': 'APPROVE', 'reason': '완결', 'kept_ranges': accepted['ranges'], 'removed_ranges': []}]):
                produce(SimpleNamespace(input=str(root/'input.json'), output=str(root/'output.json'), ollama_model='test'))
            result = json.loads((root/'output.json').read_text(encoding='utf-8'))
            self.assertEqual(len(result['episodes']), 1)
            self.assertEqual(result['episodes'][0]['metadata']['title'], '유지')
            self.assertIn('보완 편집을 완료하지 못해', next(c for c in result['candidates'] if c['decision']=='REJECT')['decision_reason'])

    def test_unrelated_visuals_are_not_used_as_negative_evidence_for_spoken_content(self):
        with patch('backend.local_ai.chat', return_value={'decision': 'APPROVE',
                   'reason': '이야기 결말', 'keep_cut_ids': [0]}) as call:
            result = review_edited_story('test', {'summary': '경험담', 'ranges': [{'first': 0, 'last': 0}]},
                [{'text': '분실한 열쇠를 찾아서 다행이었어요'}], [{'visible': '게임 메뉴'}])
        self.assertNotIn('게임 메뉴', json.dumps(call.call_args.args[2], ensure_ascii=False))
        self.assertEqual(result['review_basis'], 'spoken_content_coherence_only')

    @patch('backend.local_ai.get_local_model_digest', side_effect=lambda model: 'digest-' + model)
    def test_refinement_failure_resume_reuses_global_selection_but_changed_model_does_not(self, _digest):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory)/'input.json', Path(directory)/'output.json'
            source.write_text(json.dumps({'production_mode':'highlight','transcript': [{'start_sec': 0, 'end_sec': 2, 'text': '사건'}]}), encoding='utf-8')
            args = SimpleNamespace(input=str(source), output=str(output), ollama_model='test')
            story = {'summary': '사건', 'reason': '근거', 'independence_score': .8,
                     'ranges': [{'first': 0, 'last': 0}]}
            with patch('backend.local_ai.chat', return_value={'stories': [story]}), \
                 patch('backend.local_ai.select_evidence', return_value=[story]) as selection, \
                 patch('backend.local_ai.refine_story', side_effect=RuntimeError('interrupted')):
                with self.assertRaises(RuntimeError): produce(args)
                with self.assertRaises(RuntimeError): produce(args)
                self.assertEqual(selection.call_count, 1)
                args.ollama_model = 'changed'
                with self.assertRaises(RuntimeError): produce(args)
                self.assertEqual(selection.call_count, 2)

    def test_discovery_retries_bad_ids_without_renumbering_or_clamping(self):
        bad = {'stories': [{'ranges': [{'first': 0, 'last': 99999}]}]}
        good = {'stories': [{'ranges': [{'first': 310, 'last': 311}]}]}
        with patch('backend.local_ai.chat', side_effect=[bad, good]) as call:
            result = discover_chunk('test', 'events', [{'id': 310, 'text': '문제'},
                {'id': 311, 'text': '해결'}], [], 0)
        self.assertEqual(result, good)
        self.assertEqual(call.call_count, 2)
        fields = call.call_args.kwargs['schema']['properties']['stories']['items']['properties']
        self.assertEqual(fields['ranges']['items']['properties']['first']['enum'], [310, 311])
        self.assertEqual(call.call_args.args[2]['validation_feedback']['invalid_ranges'], bad['stories'][0]['ranges'])

    def test_discovery_repeated_invalid_evidence_fails_instead_of_becoming_no_content(self):
        for span in ({'first': 2, 'last': 1}, {'first': True, 'last': 2}, {'first': 1, 'last': 3}):
            with self.subTest(span=span), patch('backend.local_ai.chat', return_value={'stories': [{'ranges': [span]}]}) as call:
                with self.assertRaisesRegex(ValueError, '완료된 구간'):
                    discover_chunk('test', 'events', [{'id': 1, 'text': 'a'}, {'id': 3, 'text': 'b'}], [], 0)
                self.assertEqual(call.call_count, 2)

    def test_context_exhaustion_retries_instead_of_accepting_truncated_candidates(self):
        requests = []
        responses = [{'done_reason': 'length', 'message': {'content': '{'}},
                     {'done_reason': 'stop', 'message': {'content': '{"stories":[]}'}}]
        def open_request(request, **kwargs):
            requests.append(json.loads(request.data))
            return io.BytesIO(json.dumps(responses.pop(0)).encode())
        with patch('backend.local_ai.urllib.request.build_opener', return_value=SimpleNamespace(open=open_request)):
            self.assertEqual(chat('local', 'events', {}, context_tokens=8192), {'stories': []})
        self.assertEqual([r['options']['num_ctx'] for r in requests], [8192, 16384])
        self.assertEqual([r['options']['num_predict'] for r in requests], [4096, 8192])

    def test_explicit_visual_response_budget_expands_after_actual_truncation(self):
        requests=[]
        def open_request(request, **kwargs):
            requests.append(json.loads(request.data))
            return io.BytesIO(json.dumps({'done_reason':'length' if len(requests)==1 else 'stop',
                'message':{'content':'{' if len(requests)==1 else '{"visible":"화면","uncertain":"동작 미확인"}'}}).encode())
        with patch('backend.local_ai.urllib.request.build_opener',return_value=SimpleNamespace(open=open_request)):
            result=chat('local','observe',{},context_tokens=8192,output_tokens=512,images=[b'frame'])
        self.assertEqual(result['visible'],'화면')
        self.assertEqual([r['options']['num_predict'] for r in requests],[512,1024])
        self.assertEqual(requests[0]['messages'][-1]['images'],requests[1]['messages'][-1]['images'])

    def test_truncated_response_at_ceiling_is_never_accepted_or_retried_forever(self):
        def open_request(request, **kwargs):
            return io.BytesIO(b'{"done_reason":"length","message":{"content":"{}"}}')
        with patch('backend.local_ai.urllib.request.build_opener',return_value=SimpleNamespace(open=open_request)) as opener:
            with self.assertRaisesRegex(ValueError,'길이 한도'):
                chat('local','observe',{},context_tokens=16384,output_tokens=8192)
        self.assertEqual(opener.call_count,1)

    def test_rejected_story_can_remove_irrelevant_tail_but_must_pass_review_again(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = [{'start_sec': i, 'end_sec': i+1, 'text': t}
                    for i,t in enumerate(['열쇠를 잃었다', '열쇠를 찾았다', '내일 일정은'])]
            (root/'input.json').write_text(json.dumps({'production_mode':'highlight','transcript': rows}), encoding='utf-8')
            story = {'summary': '열쇠 찾기', 'reason': '분실과 발견', 'independence_score': .8,
                     'ranges': [{'first': 0, 'last': 2}]}
            responses = [{'stories': [story]}, {'stories': [{**story, 'evidence_ids': ['e0']}]},
                {'decisions': [{'first': 0, 'last': 2, 'action': 'KEEP', 'reason': '사건'}]},
                {'decision': 'REJECT', 'reason': '끝의 일정은 무관함', 'keep_cut_ids': []},
                {'decisions': [{'first': 0, 'last': 1, 'action': 'KEEP', 'reason': '분실과 발견'},
                               {'first': 2, 'last': 2, 'action': 'REMOVE', 'reason': '일정은 무관함'}]},
                {'decision': 'APPROVE', 'reason': '찾은 결과로 마무리됨', 'keep_cut_ids': [0, 1]}]
            with patch('backend.local_ai.chat', side_effect=responses) as call:
                produce(SimpleNamespace(input=str(root/'input.json'), output=str(root/'output.json'), ollama_model='test'))
            self.assertEqual(call.call_args_list[4].args[2]['review_feedback'], '끝의 일정은 무관함')
            episode = json.loads((root/'output.json').read_text(encoding='utf-8'))['episodes'][0]
            self.assertEqual(episode['timeline'][0]['source_end_sec'], 2)
            self.assertEqual(episode['metadata']['editorial_review']['decision'], 'APPROVE')

    def test_visual_checkpoint_resumes_without_reading_or_reanalyzing_the_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'source.mkv'
            source.write_bytes(b'source identity')
            rows = [{'start_sec': 10, 'end_sec': 12}]
            story = {'ranges': [{'first': 0, 'last': 0}]}
            with patch('backend.local_ai.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=b'jpeg')), \
                 patch('backend.local_ai.chat', return_value={'visible': '화면', 'uncertain': '행동 미확인'}):
                first = observe_story_frames('vision', 'ffmpeg', str(source), story, rows, root/'cache.json')
            with patch('backend.local_ai.subprocess.run') as run, patch('backend.local_ai.chat') as chat_call:
                second = observe_story_frames('vision', 'ffmpeg', str(source), story, rows, root/'cache.json')
            run.assert_not_called()
            chat_call.assert_not_called()
            self.assertEqual(first, second)

    def test_visual_evidence_uses_source_samples_without_candidate_title(self):
        rows = [{'start_sec': 20, 'end_sec': 24}, {'start_sec': 100, 'end_sec': 110}]
        story = {'summary': '검증되지 않은 성공', 'ranges': [{'first': 1, 'last': 1}, {'first': 0, 'last': 0}]}
        with patch('backend.local_ai.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=b'jpeg')) as run, \
             patch('backend.local_ai.chat', return_value={'visible': '블록 화면', 'uncertain': '행동은 알 수 없음'}) as call:
            result = observe_story_frames('vision', 'ffmpeg', 'source.mkv', story, rows)
        self.assertEqual([r['source_time_sec'] for r in result], [105, 22])
        self.assertNotIn(story['summary'], str(call.call_args))
        self.assertEqual(call.call_args.kwargs['images'], [b'jpeg'])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(call.call_args.kwargs['schema']['properties']['visible']['maxLength'], 2000)
        with patch('backend.local_ai.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=b'jpeg')), \
             patch('backend.local_ai.chat', return_value={'visible': '반복'*1001, 'uncertain': ''}):
            with self.assertRaisesRegex(ValueError, '유효한 관찰'):
                observe_story_frames('vision', 'ffmpeg', 'source.mkv', story, rows)
        with patch('backend.local_ai.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=b'')):
            with self.assertRaises(ValueError):
                observe_story_frames('vision', 'ffmpeg', 'source.mkv', story, rows)

    def test_no_transcript_or_visual_evidence_is_uncertain_and_clears_stale_manifest(self):
        from backend.local_ai import ModelEvidenceUncertain
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory)/'input.json', Path(directory)/'output.json'
            source.write_text(json.dumps({'production_mode':'highlight','transcript': []}), encoding='utf-8')
            output.write_text(json.dumps({'episodes': [{'episode_id': 'old'}]}), encoding='utf-8')
            with patch('backend.local_ai.chat') as call, self.assertRaisesRegex(
                    ModelEvidenceUncertain, '대사와 화면 분석 근거가 없어'):
                produce(SimpleNamespace(input=str(source), output=str(output), ollama_model='test'))
            call.assert_not_called()
            self.assertFalse(output.exists())

    def test_review_removes_subject_change_inside_a_coarse_keep_group(self):
        rows = [{'text': t} for t in ('발견했다', '오늘 일정은', '이게 철광맥이야', '성공했다')]
        story = {'summary': '발견', 'ranges': [{'first': 0, 'last': 3, 'reason': '발견 반응'}]}
        with patch('backend.local_ai.chat', return_value={
                'decision': 'APPROVE', 'reason': '일정은 별개', 'keep_cut_ids': [0, 2, 3]}) as call:
            result = review_edited_story('test', story, rows)
        self.assertEqual(len(call.call_args.args[2]['selected_dialogue']), 4)
        self.assertEqual([(s['first'], s['last']) for s in result['kept_ranges']], [(0, 0), (2, 3)])
        self.assertEqual([(s['first'], s['last']) for s in result['removed_ranges']], [(1, 1)])

    def test_review_preserves_nonlinear_source_order_and_rejects_new_reordering(self):
        rows = [{'text': str(i)} for i in range(5)]
        story = {'summary': '사건', 'ranges': [{'first': 4, 'last': 4}, {'first': 0, 'last': 1}]}
        with patch('backend.local_ai.chat', return_value={
                'decision': 'APPROVE', 'reason': '원인과 결과', 'keep_cut_ids': [0, 1, 2]}):
            result = review_edited_story('test', story, rows)
        self.assertEqual([(s['first'], s['last']) for s in result['kept_ranges']], [(4, 4), (0, 1)])
        with patch('backend.local_ai.chat', return_value={
                'decision': 'APPROVE', 'reason': '잘못된 순서', 'keep_cut_ids': [2, 0]}):
            with self.assertRaises(ValueError):
                review_edited_story('test', story, rows)

    def test_final_plan_repairs_boundaries_and_keeps_distant_order(self):
        proposal = {'summary': '사건', 'reason': '근거', 'independence_score': .8,
                    'ranges': [{'first': 0, 'last': 1}, {'first': 8, 'last': 9}]}
        wrong = {'stories': [{**proposal, 'ranges': [{'first': 0, 'last': 9}]}]}
        good = {'stories': [{**proposal, 'evidence_ids': ['e1', 'e0']}]}
        with patch('backend.local_ai.chat', side_effect=[wrong, good]) as call:
            result = select_evidence('test', [{**proposal, 'ranges': [r]} for r in proposal['ranges']], [])
        self.assertEqual(result[0]['ranges'], [proposal['ranges'][1], proposal['ranges'][0]])
        self.assertEqual(call.call_count, 2)

    def test_global_planning_keeps_all_cuts_without_repeating_cut_explanations(self):
        ranges = [{'first': i, 'last': i, 'reason': 'DETAIL ' * 1000} for i in [1, 5, 2]]
        proposal = {'summary': '사건', 'reason': '근거', 'context': '', 'independence_score': .8, 'ranges': ranges}
        with patch('backend.local_ai.chat', side_effect=[{'stories': [{**proposal, 'evidence_ids': ['e0']}]}, {'decisions': [{'first': 0, 'last': 0, 'action': 'KEEP', 'reason': '사건 설명'}]}, {'decision':'APPROVE','reason':'독립된 사건','keep_cut_ids':[0]}]) as call:
            result = select_evidence('test', [proposal], [])
        self.assertEqual(result[0]['ranges'], ranges)
        payload = call.call_args.args[2]
        self.assertNotIn('DETAIL', json.dumps(payload))
        self.assertEqual(payload['proposals'][0]['source_envelope'], [1, 5])

    def test_unknown_evidence_fails_closed_and_no_content_is_valid(self):
        proposal = {'ranges': [{'first': 0, 'last': 0}]}
        for refs in [['missing'], [True], [], None]:
            with self.subTest(refs=refs), patch('backend.local_ai.chat', return_value={'stories': [{'evidence_ids': refs}]}):
                with self.assertRaises(ValueError):
                    select_evidence('test', [proposal], [])
        with patch('backend.local_ai.chat', return_value={'stories': []}):
            self.assertEqual(select_evidence('test', [proposal], []), [])

    @patch('backend.local_ai.get_local_model_digest', side_effect=lambda model: 'digest-' + model)
    def test_final_failure_resume_reuses_validated_proposals(self, _digest):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory)/'input.json', Path(directory)/'output.json'
            source.write_text(json.dumps({'production_mode':'highlight','transcript': [{'start_sec': 0, 'end_sec': 2, 'text': '사건'}]}), encoding='utf-8')
            args = SimpleNamespace(input=str(source), output=str(output), ollama_model='test')
            proposal = {'summary': '사건', 'reason': '근거', 'independence_score': .8, 'ranges': [{'first': 0, 'last': 0}]}
            with patch('backend.local_ai.chat', side_effect=[{'stories': [proposal]}] + [{'stories': [{'evidence_ids': ['bad']}]}]*3):
                with self.assertRaises(ValueError):
                    produce(args)
            changed = json.loads(source.read_text(encoding='utf-8'))
            changed['project'] = {'status': 'FAILED', 'progress': 88}
            source.write_text(json.dumps(changed), encoding='utf-8')
            with patch('backend.local_ai.chat', side_effect=[{'stories': [{**proposal, 'evidence_ids': ['e0']}]}, {'decisions': [{'first': 0, 'last': 0, 'action': 'KEEP', 'reason': '사건 설명'}]}, {'decision':'APPROVE','reason':'독립된 사건','keep_cut_ids':[0]}]) as call:
                produce(args)
                self.assertEqual(call.call_count, 3)
            self.assertEqual(len(json.loads(output.read_text(encoding='utf-8'))['episodes']), 1)

    def test_frozen_worker_rebind_preserves_saved_command(self):
        command = ['python', r'C:\Temp\_MEIold\backend\local_ai.py', 'produce']
        rebound = current_worker_command(command)
        self.assertTrue(Path(rebound[1]).is_file())
        self.assertIn('_MEIold', command[1])
        custom = ['python', r'C:\custom\local_ai.py', 'produce']
        self.assertEqual(current_worker_command(custom), custom)

    def test_nonlinear_evidence_and_empty_content(self):
        rows = [{'start_sec': 2, 'end_sec': 5}, {'start_sec': 50, 'end_sec': 62}]
        story = {'summary': '사건', 'reason': '근거', 'independence_score': .7,
                 'ranges': [{'first': 1, 'last': 1}, {'first': 0, 'last': 0}]}
        result = build_manifest([story], rows)
        self.assertEqual([c['source_start_sec'] for c in result['episodes'][0]['timeline']], [50, 2])
        self.assertEqual(build_manifest([], rows)['episodes'], [])
        story['ranges'][0]['first'] = -1
        with self.assertRaises(ValueError):
            build_manifest([story], rows)

    def test_existing_model_command_is_offline_and_uses_selected_track(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'model.bin').touch()
            options = stt_options({**DEFAULTS, 'stt_enabled': True, 'stt_backend': 'faster-whisper',
                'local_model_path': directory, 'python_executable': 'python', 'ollama_model': 'test',
                'stt_track_index': 2}, directory)
            self.assertIn(directory, options['stt_executable'])
            self.assertEqual(options['stt_track_index'], 2)
            self.assertIn('test', options['producer_executable'])

    def test_output_folder_survives_database_reopen_per_project(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, 'db.sqlite3')
            db = Database(path)
            a = db.create_project({'file_path': 'a.mkv', 'name': 'a'})['project_id']
            b = db.create_project({'file_path': 'b.mkv', 'name': 'b'})['project_id']
            db.run_options(a, {'render_output_directory': directory})
            self.assertEqual(Database(path).run_options(a)['render_output_directory'], directory)
            self.assertEqual(db.run_options(b), {})


class DialogueEditingTest(unittest.TestCase):
    def test_batches_receive_neighbors_without_allowing_them_as_edit_targets(self):
        rows = [dict(start_sec=i, end_sec=i+1, text=f'대사 {i} '+ '설명'*1600)
                for i in range(3)]
        story = dict(summary='질문과 답변', composition_mode='longform',
                     ranges=[dict(first=0,last=2)], editorial_focus={'event':'질문과 답변'})
        calls = []
        def answer(model, instruction, payload, **kwargs):
            ids = [r['id'] for r in payload['transcript']]
            context = [r['id'] for r in payload['boundary_context']]
            calls.append((ids, context))
            self.assertFalse(set(ids) & set(context))
            self.assertIn('read-only context', instruction)
            # First answer attempts to keep a context-only ID; validator must retry.
            selected = context if len(calls) == 1 else ids
            return {'decisions':[dict(first=i,last=i,action='KEEP',reason='맥락 유지') for i in selected]}
        with patch('backend.local_ai.chat',side_effect=answer):
            result=refine_story('test',story,rows)
        self.assertEqual(calls, [([0],[1]),([0],[1]),([1],[0,2]),([2],[1])])
        self.assertEqual([(r['first'],r['last']) for r in result['ranges']],[(0,2)])

    def test_longform_batch_resume_retains_completed_work_and_compact_context(self):
        rows = [dict(start_sec=i, end_sec=i+1, text='설명'*1600) for i in range(3)]
        story = dict(summary='진행 과정', composition_mode='longform', ranges=[dict(first=0,last=2)],
                     editorial_focus={'event':'준비와 결과', 'chapters':[
                         {'summary':'준비', 'role':'맥락', 'connection':'시작',
                          'ranges':[dict(first=0,last=2)]}]})
        def answer(model, instruction, payload, **kwargs):
            self.assertNotIn('ranges', payload['editorial_focus']['chapters'][0])
            self.assertNotIn('If the whole event lacks a meaningful self-contained outcome', instruction)
            return {'decisions':[dict(first=r['id'],last=r['id'],action='KEEP',reason='전체 맥락')
                                 for r in payload['transcript']]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory)/'batches.json'
            with patch('backend.local_ai.chat',side_effect=[answer('test','',{'editorial_focus':{'chapters':[{}]},'transcript':[{'id':0}]}), RuntimeError('stop')]):
                with self.assertRaises(RuntimeError):
                    refine_story('test',story,rows,checkpoint=checkpoint)
            with patch('backend.local_ai.chat',side_effect=answer) as call:
                result=refine_story('test',story,rows,checkpoint=checkpoint)
            self.assertEqual(call.call_count,2)
            self.assertEqual([(r['first'],r['last']) for r in result['ranges']],[(0,2)])

    def test_duplicate_ranges_retry_as_one_required_decision_per_utterance(self):
        rows = [dict(start_sec=i, end_sec=i+1, text='대사') for i in range(4)]
        story = {'summary': '사건', 'ranges': [{'first': 3, 'last': 3}, {'first': 1, 'last': 1}]}
        invalid = {'decisions': [{'first': 1, 'last': 1, 'action': 'KEEP', 'reason': '중복'}]*2}
        atomic = {'utterances': {'1': {'action': 'KEEP', 'reason': '원인'}, '3': {'action': 'KEEP', 'reason': '결과'}}}
        with patch('backend.local_ai.chat', side_effect=[invalid]*3+[atomic]) as call:
            result = refine_story('test', story, rows)
        self.assertEqual([s['first'] for s in result['ranges']], [3, 1])
        self.assertEqual(call.call_args.kwargs['schema']['properties']['utterances']['required'], ['1', '3'])

    def test_removes_repetition_preserves_nonlinear_order_and_reasons(self):
        rows = [dict(start_sec=i*10, end_sec=i*10+3, text=t) for i,t in enumerate(['배경', '반복', '결과'])]
        story = dict(summary='사건', ranges=[dict(first=0,last=2)])
        decisions = [dict(first=2,last=2,action='KEEP',reason='결과 제시'),
                     dict(first=0,last=0,action='KEEP',reason='원인 설명'),
                     dict(first=1,last=1,action='REMOVE',reason='같은 설명 반복')]
        with patch('backend.local_ai.chat', return_value={'decisions': decisions}):
            result = refine_story('test', story, rows)
        self.assertEqual([r['first'] for r in result['ranges']], [2,0])
        self.assertEqual(result['edit_decisions'], decisions)

    def test_refinement_schema_limits_both_boundaries_to_supplied_ids(self):
        rows = [dict(start_sec=i, end_sec=i+1, text='대사') for i in range(4)]
        story = {'summary': '사건', 'ranges': [{'first': 2, 'last': 3}]}
        with patch('backend.local_ai.chat', return_value={'decisions': [
                {'first': 2, 'last': 3, 'action': 'KEEP', 'reason': '사건 설명'}]}) as call:
            refine_story('test', story, rows)
        fields = call.call_args.kwargs['schema']['properties']['decisions']['items']['properties']
        self.assertEqual(fields['first']['enum'], [2, 3])
        self.assertEqual(fields['last']['enum'], [2, 3])

    def test_rejects_missing_duplicate_and_unavailable_evidence(self):
        rows=[dict(start_sec=i,end_sec=i+1,text='말') for i in range(3)]
        story=dict(summary='사건',ranges=[dict(first=0,last=0),dict(first=2,last=2)])
        for decisions in [[dict(first=0,last=0,action='KEEP',reason='배경')],
                          [dict(first=0,last=2,action='KEEP',reason='빈 근거 연결')],
                          [dict(first=0,last=0,action='KEEP',reason='중복')]*2]:
            with self.subTest(decisions=decisions), patch('backend.local_ai.chat', return_value={'decisions':decisions}):
                with self.assertRaises(ValueError): refine_story('test',story,rows)

    def test_no_content_is_valid(self):
        with patch('backend.local_ai.chat', return_value={'decisions':[dict(first=0,last=0,action='REMOVE',reason='맥락 없는 대기')]}):
            result=refine_story('test',dict(summary='대기',ranges=[dict(first=0,last=0)]),[dict(start_sec=0,end_sec=2,text='잠깐')])
        self.assertEqual(result['ranges'],[])

    def test_large_event_batches_preserve_all_evidence_without_fixed_duration(self):
        rows=[dict(start_sec=i*100,end_sec=i*100+2,text='설명'*2000) for i in range(4)]
        story=dict(summary='사건',ranges=[dict(first=0,last=3)])
        def answer(model,instruction,payload,schema=None,**kwargs):
            if 'dialogue' in payload:
                return {'event': '사건', 'ending': '결과', 'exclude': '다른 주제', 'anchor_ids': [0, 3]}
            self.assertEqual(payload['editorial_focus']['anchor_ids'], [0, 3])
            self.assertEqual(payload['editorial_focus']['anchor_dialogue'][1]['text'], rows[3]['text'])
            return {'decisions':[dict(first=r['id'],last=r['id'],action='KEEP',reason='맥락') for r in payload['transcript']]}
        with patch('backend.local_ai.chat',side_effect=answer) as call:
            result=refine_story('test',story,rows)
        self.assertGreater(call.call_count,1)
        self.assertEqual([(r['first'], r['last']) for r in result['ranges']],[(0,3)])

    def test_retained_dialogue_joins_reason_boundaries_but_not_removed_or_source_gaps(self):
        from backend.local_ai import join_retained_dialogue
        ranges = [{'first': i, 'last': i, 'reason': str(i)} for i in (0, 1, 3, 4)]
        self.assertEqual([(r['first'],r['last']) for r in join_retained_dialogue(
            ranges, [{'first': 0, 'last': 3}, {'first': 4, 'last': 4}])], [(0,1),(3,3),(4,4)])

    def test_global_focus_cannot_invent_anchor_evidence(self):
        from backend.local_ai import plan_event_focus
        with patch('backend.local_ai.chat', return_value={
                'event': '사건', 'ending': '결과', 'exclude': '', 'anchor_ids': [9]}):
            with self.assertRaisesRegex(ValueError, '원본 대사'):
                plan_event_focus('test', {'summary': '가설', 'ranges': [{'first': 0, 'last': 0}]},
                                 [{'text': '실제 발언'}])


    @patch('backend.local_ai.get_local_model_digest', side_effect=lambda model: 'digest-' + model)
    def test_editorial_rejection_prevents_renderable_episode(self, _digest):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'input.json').write_text(json.dumps({'production_mode':'highlight','transcript':[{'start_sec':0,'end_sec':3,'text':'잠깐 기다려'}]}),encoding='utf-8')
            story={'summary':'가설','reason':'초안','independence_score':.8,'ranges':[{'first':0,'last':0}]}
            args=SimpleNamespace(input=str(root/'input.json'),output=str(root/'output.json'),ollama_model='test')
            with patch('backend.local_ai.chat',side_effect=[{'stories':[story]}, {'stories':[{**story,'evidence_ids':['e0']}]},
                 {'decisions':[{'first':0,'last':0,'action':'KEEP','reason':'배경'}]},
                 {'decision':'REJECT','reason':'사건의 결과가 없음','keep_cut_ids':[]}]):
                produce(args)
            self.assertEqual(json.loads((root/'output.json').read_text(encoding='utf-8'))['episodes'],[])
            rejected = json.loads((root/'output.json').read_text(encoding='utf-8'))['candidates'][0]
            self.assertEqual(rejected['decision'], 'REJECT')
            self.assertEqual(rejected['decision_reason'], '사건의 결과가 없음')
            audit=json.loads((root/'output.edits.json').read_text(encoding='utf-8'))
            self.assertEqual(next(iter(audit.values()))['editorial_review']['decision'],'REJECT')

    def test_continuous_speech_is_not_cut_at_each_reason_boundary(self):
        rows=[{'start_sec':1,'end_sec':2},{'start_sec':2,'end_sec':4},{'start_sec':9,'end_sec':10}]
        story={'summary':'사건','reason':'근거','independence_score':.8,'ranges':[{'first':i,'last':i,'reason':str(i)} for i in range(3)]}
        timeline=build_manifest([story],rows)['episodes'][0]['timeline']
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in timeline],[(1,4),(9,10)])
