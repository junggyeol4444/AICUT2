import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.longform_topic_planning import build_large_topic_partitions
from backend.local_ai import ModelEvidenceUncertain, produce, review_longform_plan, select_evidence


def extracted_entry(event, packet, quote=None):
    return {'id':event,'packet_index':packet,'source_offset':0,'source_is_fragment':False,
            'quote_status':'present' if quote else 'not_identified',
            'uncertainty':'맥락은 추가 확인 필요',
            'quotes':([{'summary':quote,'summary_is_hypothesis':True,'quote_start':1,'quote_end':4}] if quote else [])}


class LargeTopicPlanningTest(unittest.TestCase):
    def test_packet_extraction_cache_uses_model_digest_not_tag(self):
        proposed=[{'summary':'재료를 준비','context':'준비 과정','reason':'근거',
                   'independence_score':.5,'ranges':[{'first':0,'last':0,'reason':'준비'}]}]
        entries=[extracted_entry('e0',0,'준비')]
        answer={'videos':[{'summary':'준비 과정','reason':'재료 준비','context':'준비 과정',
                           'independence_score':.5,'chapters':[{'evidence_id':'e0','role':'준비','connection':'시작'}]}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'packets.json'
            checkpoint.write_text('{"signature":"old","packets":{}}',encoding='utf-8')
            with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}) as extract, \
                 patch('backend.local_ai.get_local_model_digest',side_effect=['digest-one','digest-two',None]), \
                 patch('backend.local_ai.chat',return_value=answer), \
                 patch('backend.local_ai.review_longform_plan',return_value={'approved':True}):
                for _ in range(3):
                    select_evidence('same-tag',proposed,[],longform=True,transport_characters=128,
                                    selection_characters=100000,transport_checkpoint=str(checkpoint))
            calls=[call.kwargs for call in extract.call_args_list]
            self.assertEqual([call['cache_identity'] for call in calls],['digest-one','digest-two',None])
            self.assertEqual(calls[0]['checkpoint']['signature'],'old')
            self.assertEqual(calls[1]['checkpoint']['signature'],'old')
            self.assertIsNone(calls[2]['checkpoint'])
            self.assertIsNone(calls[2]['save_checkpoint'])

    def test_failed_topic_response_retries_only_that_topic(self):
        proposed=[{'summary':'준비','context':'재료','reason':'준비','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'준비'}]},
                  {'summary':'반응','context':'제작','reason':'반응','independence_score':.5,
                   'ranges':[{'first':1,'last':1,'reason':'반응'}]}]
        entries=[{**extracted_entry('e0',0,'준비'),'uncertainty':'불확실'*4000},
                 {**extracted_entry('e1',1,'반응'),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'준비'},'proposals':[{'evidence_id':'e0'}]},
                                  {'topic':{'summary':'반응'},'proposals':[{'evidence_id':'e1'}]}],
                    'unassigned':[],'source_cards':[]}
        calls=[]
        def model(_model,_instruction,data,**_kwargs):
            identity=data['proposals'][0]['evidence_id'];calls.append(identity)
            if identity=='e1' and calls.count('e1')==1:
                return {'videos':[{'chapters':[{'evidence_id':'not-in-this-topic'}]}]}
            return {'videos':[{'summary':identity,'reason':'근거','context':'맥락',
                'independence_score':.8,'chapters':[{'evidence_id':identity,'role':'역할','connection':'연결'}]}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.chat',side_effect=model), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}):
            result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
        self.assertEqual(len(result),2)
        self.assertEqual(calls,['e0','e1','e1'])

    def test_global_review_rejection_replans_all_topics(self):
        proposed=[{'summary':name,'context':'맥락','reason':'근거','independence_score':.5,
                   'ranges':[{'first':i,'last':i,'reason':'역할'}]}
                  for i,name in enumerate(('준비','반응'))]
        entries=[{**extracted_entry(f'e{i}',i,name),'uncertainty':'불확실'*4000}
                 for i,name in enumerate(('준비','반응'))]
        partitions={'partitions':[{'topic':{'summary':name},'proposals':[{'evidence_id':f'e{i}'}]}
                                  for i,name in enumerate(('준비','반응'))], 'unassigned':[],'source_cards':[]}
        calls=[]
        def model(_model,_instruction,data,**_kwargs):
            identity=data['proposals'][0]['evidence_id'];calls.append((identity,data['revision_feedback']))
            return {'videos':[{'summary':identity,'reason':'근거','context':'맥락','independence_score':.8,
                               'chapters':[{'evidence_id':identity,'role':'역할','connection':'연결'}]}]}
        rejected={'approved':False,'reason':'두 영상의 관계를 다시 확인','chapter_checks':{},'video_checks':{}}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.chat',side_effect=model), \
             patch('backend.local_ai.review_longform_plan',side_effect=[rejected,{'approved':True}]):
            result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
        self.assertEqual(len(result),2)
        self.assertEqual([c[0] for c in calls],['e0','e1','e0','e1'])
        self.assertTrue(all(c[1] for c in calls[2:]))

    def test_partial_topic_videos_require_independent_duplicate_comparison(self):
        proposals=[{'evidence_id':'e0','summary':'곡괭이 제작 준비','context':'재료를 찾음'},
                   {'evidence_id':'e1','summary':'곡괭이 제작 반응','context':'제작을 시도함'}]
        stories=[{'summary':'곡괭이 제작 과정','context':'준비와 시도','reason':'제작 과정',
                  'topic_comparison_scope':'partial','chapter_plan':[{'evidence_id':'e0','role':'제작 준비','connection':'시작'}]},
                 {'summary':'곡괭이 만들기','context':'재료와 제작','reason':'제작 진행',
                  'topic_comparison_scope':'partial','chapter_plan':[{'evidence_id':'e1','role':'제작 반응','connection':'시작'}]}]
        base={'video_checks':{'0':{'grounded':True,'unsupported_claim':'','reason':'근거'},
                              '1':{'grounded':True,'unsupported_claim':'','reason':'근거'}},
              'chapter_checks':{'0:e0':{'source_quote':'제작 준비','reason':'준비','role_grounded':True,
                                         'explanation_specific':True,'relevance':'supported','connection':'supported'},
                                '1:e1':{'source_quote':'제작 반응','reason':'반응','role_grounded':True,
                                         'explanation_specific':True,'relevance':'supported','connection':'supported'}}}
        related=[{'video_id':'0','current_quote':'곡괭이 만들기','previous_quote':'곡괭이 제작 과정','reason':'같은 제작 과정'}]
        for decision,links,expected in [('DISTINCT',[],True),('DUPLICATE',related,False)]:
            answer={**base,'comparison_checks':{'1':{'decision':decision,'reason':'주제 비교','related':links}}}
            with self.subTest(decision=decision),patch('backend.local_ai.chat',return_value=answer) as call:
                reviewed=review_longform_plan('model',proposals,stories)
                self.assertEqual(reviewed['approved'],expected)
                self.assertEqual(call.call_args.args[2]['video_claims'][1]['summary'],'곡괭이 만들기')
                self.assertEqual(call.call_args.args[2]['video_claims'][1]['video_id'],'1')
                related_schema=call.call_args.kwargs['schema']['properties']['comparison_checks']['properties']['1']['properties']['related']['items']
                self.assertNotIn('enum',related_schema['properties']['video_id'])
                if not expected:self.assertIn('video-overlap:1',reviewed['unresolved_issues'])
        uncertain={**base,'comparison_checks':{'1':{'decision':'UNCERTAIN','reason':'비교 불가','related':related}}}
        with patch('backend.local_ai.chat',return_value=uncertain),self.assertRaises(ModelEvidenceUncertain):
            review_longform_plan('model',proposals,stories)
        invalid={**base,'comparison_checks':{'1':{'decision':'DUPLICATE','reason':'중복','related':[
            {**related[0],'previous_quote':'없는 장면'}]}}}
        with patch('backend.local_ai.chat',return_value=invalid),self.assertRaisesRegex(ValueError,'인용'):
            review_longform_plan('model',proposals,stories)
        invalid_id={**base,'comparison_checks':{'1':{'decision':'DUPLICATE','reason':'중복','related':[
            {**related[0],'video_id':'1'}]}}}
        with patch('backend.local_ai.chat',return_value=invalid_id),self.assertRaisesRegex(ValueError,'인용'):
            review_longform_plan('model',proposals,stories)

    def test_partial_comparison_survives_into_user_review_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            data={'production_mode':'longform','transcript':[{'start_sec':0,'end_sec':2,'text':'준비'}]}
            (root/'input.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
            story={'summary':'준비 과정','reason':'준비','context':'준비','independence_score':.5,
                   'composition_mode':'longform','topic_comparison_scope':'partial',
                   'ranges':[{'first':0,'last':0,'reason':'준비'}],
                   'chapter_plan':[{'summary':'준비','role':'준비','connection':'시작',
                                    'ranges':[{'first':0,'last':0,'reason':'준비'}]}]}
            review={'decision':'APPROVE','reason':'근거 확인','kept_ranges':story['ranges'],'removed_ranges':[]}
            def refine(_model,value,_rows,**_kwargs):
                return {**value,'edit_decisions':[{'first':0,'last':0,'action':'KEEP','reason':'준비'}]}
            args=SimpleNamespace(input=str(root/'input.json'),output=str(root/'output.json'),ollama_model='test')
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[story]), \
                 patch('backend.local_ai.refine_story',side_effect=refine), \
                 patch('backend.local_ai.review_edited_story',return_value=review):
                produce(args)
            output=json.loads((root/'output.json').read_text(encoding='utf-8'))
            self.assertEqual(output['episodes'][0]['metadata']['topic_comparison_scope'],'partial')
            self.assertTrue(output['episodes'][0]['metadata']['human_review_required'])

    def test_empty_partition_supported_replans_only_that_partition_with_its_quote(self):
        proposed=[{'summary':'재료 준비','context':'준비','reason':'준비','independence_score':.6,
                   'ranges':[{'first':0,'last':0,'reason':'준비'}]},
                  {'summary':'완성된 요리 반응','context':'완성된 요리를 맛봄','reason':'반응','independence_score':.6,
                   'ranges':[{'first':5,'last':5,'reason':'반응'}]}]
        entries=[{**extracted_entry('e0',0,'준비'),'uncertainty':'불확실'*4000},
                 {**extracted_entry('e1',1,'반응'),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'준비'},'proposals':[{'evidence_id':'e0'}]},
                    {'topic':{'summary':'반응'},'proposals':[{'evidence_id':'e1'}]}],
                    'unassigned':[],'source_cards':[]}
        calls=[]
        def model(model,instruction,data,**kwargs):
            ids=[p['evidence_id'] for p in data['proposals']]; calls.append((ids,data))
            if ids==['e0']:
                return {'videos':[{'summary':'준비','reason':'재료 준비','context':'준비 과정','independence_score':.6,
                    'chapters':[{'evidence_id':'e0','role':'재료 준비','connection':'시작'}]}]}
            self.assertEqual(ids,['e1'])
            if sum(ids==seen for seen,_ in calls)==1:return {'videos':[]}
            received=json.dumps(data,ensure_ascii=False)
            self.assertIn('완성된 요리',received)
            self.assertIn('반응 장면 재기획 필요',received)
            return {'videos':[{'summary':'완성 후 반응','reason':'맛을 봄','context':'완성된 요리','independence_score':.6,
                'chapters':[{'evidence_id':'e1','role':'완성 후 반응','connection':'시작'}]}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.review_empty_longform',return_value={'decision':'SUPPORTED',
                'reason':'반응 장면 재기획 필요','evidence':[{'evidence_id':'e1','quote':'완성된 요리'}]}) as empty, \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}), \
             patch('backend.local_ai.chat',side_effect=model):
            result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
        self.assertEqual([ids for ids,_ in calls].count(['e0']),1)
        self.assertEqual([ids for ids,_ in calls].count(['e1']),2)
        self.assertEqual([p['evidence_id'] for p in empty.call_args.args[1]],['e1'])
        self.assertEqual({c['evidence_id'] for story in result for c in story['chapter_plan']},{'e0','e1'})

    def test_empty_partition_no_content_only_affects_that_partition(self):
        self._check_empty_partition('NO_CONTENT')

    def test_empty_partition_uncertain_does_not_finalize_other_video(self):
        self._check_empty_partition('UNCERTAIN')

    def test_unquoted_empty_partition_is_rechecked_before_content_absence(self):
        proposed=[{'summary':text,'context':text,'reason':text,'independence_score':.5,
                   'ranges':[{'first':index,'last':index,'reason':text}]}
                  for index,text in enumerate(('준비','반응'))]
        entries=[{**extracted_entry('e0',0),'uncertainty':'불확실'*4000},
                 {**extracted_entry('e1',1),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'준비'},'proposals':[{'evidence_id':'e0'}]},
                    {'topic':{'summary':'반응'},'proposals':[{'evidence_id':'e1',
                       'source_hypotheses':[{'source_ref':{'packet_index':1,'source_offset':0}}]}]}]}
        first={'videos':[{'summary':'준비','reason':'준비','context':'준비','independence_score':.5,
                 'chapters':[{'evidence_id':'e0','role':'준비','connection':'시작'}]}]}
        second={'videos':[{'summary':'반응','reason':'반응','context':'반응','independence_score':.5,
                 'chapters':[{'evidence_id':'e1','role':'반응','connection':'시작'}]}]}
        rechecked={'rechecked':[{'id':'e1','packet_index':1,'source_offset':0,'decision':'RELEVANT',
            'reason':'확인한 반응','quotes':[{'summary':'관련 반응','summary_is_hypothesis':True,
                                             'quote_start':1,'quote_end':3}]}]}
        requests=[]
        def model(_model,_instruction,data,**_kwargs):
            requests.append(data)
            if len(requests)==1:return first
            if len(requests)==2:return {'videos':[]}
            self.assertEqual(data['proposals'][0]['source_hypotheses'][0]['recheck']['quotes'][0]['summary'],'관련 반응')
            return second
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.review_empty_longform',return_value={'decision':'NO_CONTENT','reason':'없음','evidence':[]}), \
             patch('backend.local_ai.recheck_unquoted_longform_evidence',return_value=rechecked) as recheck, \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}), \
             patch('backend.local_ai.chat',side_effect=model):
            result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
        self.assertEqual(len(requests),3)
        self.assertEqual(recheck.call_args.kwargs['only_fragments'],{(1,'e1',0)})
        self.assertEqual({c['evidence_id'] for story in result for c in story['chapter_plan']},{'e0','e1'})

    def test_unquoted_empty_partition_with_uncertain_recheck_cannot_finalize(self):
        proposed=[{'summary':text,'context':text,'reason':text,'independence_score':.5,
                   'ranges':[{'first':index,'last':index,'reason':text}]}
                  for index,text in enumerate(('준비','반응'))]
        entries=[{**extracted_entry('e0',0,'준비'),'uncertainty':'불확실'*4000},
                 {**extracted_entry('e1',1),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'준비'},'proposals':[{'evidence_id':'e0'}]},
                    {'topic':{'summary':'반응'},'proposals':[{'evidence_id':'e1'}]}]}
        first={'videos':[{'summary':'준비','reason':'준비','context':'준비','independence_score':.5,
                 'chapters':[{'evidence_id':'e0','role':'준비','connection':'시작'}]}]}
        uncertain={'rechecked':[{'id':'e1','packet_index':1,'source_offset':0,'decision':'UNCERTAIN'}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.review_empty_longform',return_value={'decision':'NO_CONTENT','reason':'없음','evidence':[]}), \
             patch('backend.local_ai.recheck_unquoted_longform_evidence',return_value=uncertain), \
             patch('backend.local_ai.chat',side_effect=[first,{'videos':[]}]), \
             self.assertRaises(ModelEvidenceUncertain):
            select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)

    def _check_empty_partition(self, decision):
        proposed=[{'summary':text,'context':text,'reason':text,'independence_score':.5,
                   'ranges':[{'first':index,'last':index,'reason':text}]}
                  for index,text in enumerate(('준비','반응'))]
        entries=[{**extracted_entry('e0',0,'준비'),'uncertainty':'불확실'*4000},
                 {**extracted_entry('e1',1,'반응'),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'준비'},'proposals':[{'evidence_id':'e0'}]},
                    {'topic':{'summary':'반응'},'proposals':[{'evidence_id':'e1'}]}],
                    'unassigned':[],'source_cards':[]}
        answer={'videos':[{'summary':'준비','reason':'준비','context':'준비','independence_score':.5,
                 'chapters':[{'evidence_id':'e0','role':'준비','connection':'시작'}]}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.chat',side_effect=[answer,{'videos':[]}]), \
             patch('backend.local_ai.review_empty_longform',return_value={'decision':decision,
                   'reason':'판단 결과','evidence':[]}) as empty, \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}):
            if decision=='UNCERTAIN':
                with self.assertRaises(ModelEvidenceUncertain):
                    select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
            else:
                result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
                self.assertEqual([c['evidence_id'] for c in result[0]['chapter_plan']],['e0'])
        self.assertEqual([p['evidence_id'] for p in empty.call_args.args[1]],['e1'])

    def test_partition_replanning_receives_rechecked_fragment_evidence(self):
        proposed=[{'summary':'준비'*200,'context':'준비','reason':'준비','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'준비'}]}]
        entries=[{**extracted_entry('e0',0),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'준비 과정'},'proposals':[{'evidence_id':'e0',
            'source_hypotheses':[{'summary':'미확인','source_ref':{'packet_index':0,'source_offset':0}}]}]}],
            'unassigned':[],'source_cards':[]}
        found={'rechecked':[{'id':'e0','packet_index':0,'source_offset':0,'decision':'RELEVANT',
            'reason':'준비를 확인','quotes':[{'summary':'재료 준비','summary_is_hypothesis':True,
                                           'quote_start':1,'quote_end':4}]}]}
        calls=[]
        def model(model,instruction,data,**kwargs):
            calls.append(data)
            if len(calls)==1:return {'videos':[]}
            recheck=data['proposals'][0]['source_hypotheses'][0]['recheck']
            self.assertEqual(recheck['quotes'][0]['summary'],'재료 준비')
            return {'videos':[{'summary':'준비 과정','reason':'재료 준비','context':'준비',
                'independence_score':.6,'chapters':[{'evidence_id':'e0','role':'재료 준비','connection':'시작'}]}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.review_empty_longform',return_value={'decision':'NO_CONTENT'}), \
             patch('backend.local_ai.recheck_unquoted_longform_evidence',return_value=found), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}), \
             patch('backend.local_ai.chat',side_effect=model):
            result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
        self.assertEqual(result[0]['chapter_plan'][0]['evidence_id'],'e0')
        self.assertEqual(len(calls),2)

    def test_complete_partition_pipeline_uses_evidence_ids_not_group_ids(self):
        proposals=[{'summary':name*300,'context':'방송 맥락','reason':'사건',
                    'independence_score':.5,'ranges':[{'first':i,'last':i,'reason':'맥락'}]}
                   for i,name in enumerate(('준비','반응','대화'))]
        calls=[]
        def model(model,instruction,data,**kwargs):
            schema=kwargs['schema'];calls.append(data)
            if 'entries' in data:
                return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                    'quotes':[{'text':entry['source_text'][:5],'summary':'사건 요약'}],
                    'uncertainty':'조각의 앞뒤 맥락 미확인'} for entry in data['entries']]}
            if 'decisions' in schema.get('properties',{}):
                return {'decisions':[{'card_id':card['id'],'decision':'INCLUDE','source_indices':[0],
                                      'reason':'같은 잠정 주제'} for card in data['cards']]}
            if 'groups' in schema.get('properties',{}):
                return {'groups':[{'card_ids':[card['id'] for card in data['cards']],
                    'summary':'잠정 제작 주제','uncertainty':'원본 검토 필요','reason':'가설'}]}
            if 'topics' in schema.get('properties',{}):
                return {'topics':[{'root_ids':[card['id'] for card in data['cards']],
                    'summary':'제작 과정','reason':'준비와 반응','uncertainty':'원본 검토 필요'}],
                    'unassigned':[]}
            self.assertIn('provisional_topic',data)
            return {'videos':[{'summary':'제작 과정','reason':'준비와 반응','context':'준비 후 반응',
                'independence_score':.7,'chapters':[{'evidence_id':'e2','role':'나중 반응','connection':'시작'},
                {'evidence_id':'e0','role':'이전 준비','connection':'앞선 상황'}]}]}
        with patch('backend.local_ai.chat',side_effect=model), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}) as review:
            result=select_evidence('model',proposals,[],longform=True,transport_characters=512,
                                   selection_characters=8000,selection_trigger_characters=1000)
        self.assertEqual([item['first'] for item in result[0]['ranges']],[2,0])
        self.assertTrue(any('provisional_topic' in call for call in calls))
        self.assertEqual(len(review.call_args.args[1]),3)

    def test_topic_partition_retains_uncertain_and_partial_event(self):
        proposals=[{'evidence_id':'e0','source_envelope':[0,1],'independence_score':.7},
                   {'evidence_id':'e1','source_envelope':[2,2],'independence_score':.6},
                   {'evidence_id':'e2','source_envelope':[3,3],'independence_score':.5}]
        extracted={'evidence':[extracted_entry('e0',0,'준비 가설'),
                               extracted_entry('e0',1,'반응 가설'),extracted_entry('e1',2),
                               extracted_entry('e2',3,'다른 내용 가설')]}
        def request(instruction,data,**kwargs):
            if 'topic' in data:
                return {'decisions':[{'card_id':card['id'],
                    'decision':'INCLUDE' if card['id']=='p0:q0' else 'EXCLUDE',
                    'source_indices':[0] if card['id']=='p0:q0' else [],'reason':'시험 판단'}
                    for card in data['cards']]}
            return {'topics':[{'root_ids':[card['id'] for card in data['cards']],
                'summary':'준비와 반응','reason':'연결 가능성','uncertainty':'원본 검토 필요'}], 'unassigned':[]}
        result=build_large_topic_partitions(proposals,extracted,request,max_characters=4000)
        partition=result['partitions'][0]
        self.assertEqual({p['evidence_id'] for p in partition['proposals']},{'e0','e1','e2'})
        event0=next(p for p in partition['proposals'] if p['evidence_id']=='e0')
        self.assertEqual(len(event0['source_hypotheses']),2)
        event2=next(p for p in partition['proposals'] if p['evidence_id']=='e2')
        self.assertEqual(event2['preliminary_decision'],'EXCLUDE')
        self.assertEqual(len(result['source_cards']),4)

    def test_many_unassigned_roots_remain_in_bounded_reconsideration_groups(self):
        count=45
        proposals=[{'evidence_id':f'e{i}','source_envelope':[i,i],'independence_score':.5} for i in range(count)]
        extracted={'evidence':[extracted_entry(f'e{i}',i,'사건 설명'*14) for i in range(count)]}
        def request(_instruction,data,**kwargs):
            properties=kwargs['schema']['properties']
            if 'groups' in properties:
                return {'groups':[{'card_ids':[card['id']],'summary':card['summary'],
                    'uncertainty':'연관성 미확인','reason':'아직 별개'} for card in data['cards']]}
            if 'topics' in properties:
                return {'topics':[],'unassigned':[{'root_id':card['id'],'reason':'연결 미확인'} for card in data['cards']]}
            self.fail('미배정 사건은 자동으로 주제나 컷을 만들지 않아야 합니다.')
        result=build_large_topic_partitions(proposals,extracted,request,max_characters=5000)
        self.assertEqual(result['comparison_scope'],'partial')
        self.assertGreater(len(result['partitions']),1)
        self.assertEqual({p['evidence_id'] for part in result['partitions'] for p in part['proposals']},
                         {p['evidence_id'] for p in proposals})
        for part in result['partitions']:
            self.assertLessEqual(len(json.dumps(part,ensure_ascii=False)),5000)
            self.assertTrue(all(p['preliminary_decision']=='UNCERTAIN' for p in part['proposals']))

    def test_large_unassigned_root_is_split_for_transport_without_losing_events(self):
        count=45
        proposals=[{'evidence_id':f'e{i}','source_envelope':[i,i],'independence_score':.5} for i in range(count)]
        extracted={'evidence':[extracted_entry(f'e{i}',i,'공통 주제 가설'*10) for i in range(count)]}
        def request(_instruction,data,**kwargs):
            properties=kwargs['schema']['properties']
            if 'groups' in properties:
                return {'groups':[{'card_ids':[card['id'] for card in data['cards']],
                    'summary':'잠정 공통 주제','uncertainty':'관계 검토 필요','reason':'운반 가설'}]}
            if 'topics' in properties:
                return {'topics':[],'unassigned':[{'root_id':card['id'],'reason':'연결 미확인'} for card in data['cards']]}
            self.fail('미배정 사건은 자동으로 주제나 컷을 만들지 않아야 합니다.')
        result=build_large_topic_partitions(proposals,extracted,request,max_characters=5000)
        self.assertGreater(len(result['partitions']),1)
        self.assertEqual(result['comparison_scope'],'partial')
        self.assertEqual({p['evidence_id'] for part in result['partitions'] for p in part['proposals']},
                         {p['evidence_id'] for p in proposals})
        for part in result['partitions']:
            self.assertLessEqual(len(json.dumps(part,ensure_ascii=False)),5000)

    def test_scoped_partition_cannot_cite_another_topic(self):
        proposed=[{'summary':'준비','context':'준비','reason':'준비','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'준비'}]},
                  {'summary':'반응','context':'반응','reason':'반응','independence_score':.5,
                   'ranges':[{'first':1,'last':1,'reason':'반응'}]}]
        huge='불확실'*4000
        entries=[{**extracted_entry('e0',0,'준비'),'uncertainty':huge},
                 {**extracted_entry('e1',1,'반응'),'uncertainty':huge}]
        partitions={'partitions':[{'topic':{'summary':'준비'},'proposals':[{'evidence_id':'e0'}]}],
                    'unassigned':[],'source_cards':[]}
        answer={'videos':[{'summary':'다른 사건','reason':'다른 사건','context':'다른 사건',
                  'independence_score':.5,'chapters':[{'evidence_id':'e1','role':'반응','connection':'연결'}]}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.chat',return_value=answer):
            with self.assertRaisesRegex(ValueError,'주제에 제공되지 않은 사건'):
                select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)

    def test_partitioned_planner_keeps_original_ranges_and_runs_full_review(self):
        proposed=[{'summary':'재료 준비','context':'재료','reason':'준비','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'준비'}]},
                  {'summary':'제작 반응','context':'제작','reason':'반응','independence_score':.5,
                   'ranges':[{'first':3,'last':3,'reason':'반응'}]}]
        entries=[{**extracted_entry('e0',0,'준비'),'uncertainty':'불확실'*4000},
                 {**extracted_entry('e1',1,'반응'),'uncertainty':'불확실'*4000}]
        partitions={'partitions':[{'topic':{'summary':'제작 과정'},
                    'proposals':[{'evidence_id':'e0'},{'evidence_id':'e1'}]}],
                    'unassigned':[],'source_cards':[],'comparison_scope':'partial'}
        answer={'videos':[{'summary':'제작 과정','reason':'준비와 반응','context':'준비 후 제작',
                  'independence_score':.8,'chapters':[{'evidence_id':'e1','role':'제작 반응','connection':'도입'},
                  {'evidence_id':'e0','role':'재료 준비','connection':'앞선 맥락'}]}]}
        with patch('backend.local_ai.extract_longform_evidence',return_value={'evidence':entries}), \
             patch('backend.local_ai.build_large_topic_partitions',return_value=partitions), \
             patch('backend.local_ai.chat',return_value=answer), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True}) as review:
            result=select_evidence('model',proposed,[],longform=True,transport_characters=128,selection_characters=10000)
        self.assertEqual([r['first'] for r in result[0]['ranges']],[3,0])
        self.assertEqual(result[0]['topic_comparison_scope'],'partial')
        self.assertTrue(result[0]['outline_review']['approved'])
        self.assertEqual(len(review.call_args.args[1]),2)


if __name__ == '__main__':unittest.main()
