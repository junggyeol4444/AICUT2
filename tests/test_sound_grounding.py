import copy
import json
from pathlib import Path
import tempfile
import unittest

from backend.sound_grounding import find_sound_support


def make_manifest(windows, summary='경보음일 가능성'):
    return {'events':[{'event_id':'event','mentions':[
        {'start_sec':start,'end_sec':end,'role':'오디오 트랙 1 · 소리 분석 관찰 범위'} for start,end in windows]}],
            'candidates':[{'candidate_id':'sound','event_ids':['event'],'summary':summary,'decision':'HOLD',
                           'required_context':'종류와 경계 불명'}], 'episodes':[]}


def cite(hint,source,quote):
    return {'hint_id':hint['hint_id'],'source_id':source['source_id'],'quote':quote,'reason':'통신 장애 복구와 관련'}


class SoundGroundingTest(unittest.TestCase):
    def setUp(self):
        self.manifest = make_manifest([(10,12),(90,92)])
        self.rows = [
            {'start_sec':2,'end_sec':3,'track_index':1,'text':'어제 점심 얘기'},
            {'start_sec':10,'end_sec':11,'track_index':1,'text':'주 회선이 끊겼어'},
            {'start_sec':10,'end_sec':11,'track_index':0,'text':'같은 시각의 다른 트랙'},
            {'start_sec':12,'end_sec':13,'text':'측정 구간이 끝난 뒤의 말'},
            {'start_sec':300,'end_sec':302,'text':'예비 회선으로 연결을 복구했어'}]
        self.frames = [{'source_time_sec':90.,'basis':'single_sampled_frame','visible':'연결 오류 표시',
                        'uncertain':'원인은 알 수 없음'}]

    def test_distant_context_and_exact_evidence_are_not_cut_boundaries(self):
        calls = []
        def ask(instruction, payload, *, schema):
            calls.append(payload)
            hint = payload['hints'][0]
            if payload['phase']=='anchor':
                return {'citations':[cite(hint,s,s['text']) for s in payload['sources']]}
            # Explicitly link to the second anchor, the source-screen observation.
            return {'citations':[cite(h,p,'연결을 복구했어') for p in payload['sources'] if p['source_id']=='u4'
                                 for h in payload['hints'] if h['modality']=='visual']}
        original=copy.deepcopy(self.manifest)
        data=find_sound_support(self.manifest,self.rows,self.frames,ask)['sound']
        self.assertEqual(original,self.manifest)
        self.assertEqual(data['anchor_utterance_ids'],[1])
        self.assertEqual(data['anchor_frame_times'],[90])
        self.assertEqual(data['utterance_ids'],[1,4])
        self.assertEqual([s['source_id'] for s in calls[0]['sources']],['u1','f0'])
        context=data['citations'][-1]
        self.assertEqual((context['linked_anchor_source_id'],context['start_sec'],context['end_sec']),('f0',300,302))
        visual=data['citations'][1]
        self.assertNotIn('end_sec',visual)
        self.assertEqual(visual['uncertain'],'원인은 알 수 없음')

    def test_invented_or_unrelated_evidence_leaves_original_held(self):
        cases = [(lambda h,s: {'citations':[cite(h,s,'실제 원문에는 없는 말')]}),
                 (lambda h,s: {'citations':[{**cite(h,s,s['text']),'source_id':'u4'}]}),
                 (lambda h,s: {'citations':[dict(cite(h,s,s['text']),hint_id='unknown')]}),
                 (lambda h,s: {'citations':[]})]
        for index,reply in enumerate(cases):
            errors=[]
            def ask(instruction,payload,*,schema):
                self.assertEqual(payload['phase'],'anchor')
                return reply(payload['hints'][0],payload['sources'][0])
            result=find_sound_support(self.manifest,self.rows,[],ask,on_issue=lambda cid,msg:errors.append((cid,msg)))
            self.assertFalse(result)
            self.assertEqual(bool(errors),index<3)
            self.assertEqual(self.manifest['candidates'][0]['decision'],'HOLD')
        no_anchor = make_manifest([(20,90)])
        self.assertFalse(find_sound_support(no_anchor,self.rows,self.frames,
            lambda *a,**kw:self.fail('open interval end was treated as a visual anchor')))

    def test_fragments_and_distinct_candidates_do_not_share_invented_evidence(self):
        manifest=make_manifest([(0,1)])
        manifest['candidates'].insert(0,{**manifest['candidates'][0],'candidate_id':'huge','summary':'길다'*1000})
        rows=[{'text':'무'*900+'고장 기록','start_sec':0,'end_sec':1}, {'text':'수리 완료','start_sec':25,'end_sec':26}]
        errors=[];requests=[]
        def ask(instruction,payload,*,schema):
            requests.append(payload)
            self.assertLessEqual(len(json.dumps(payload,ensure_ascii=False,separators=(',',':'))),650)
            hint=payload['hints'][0]
            cites=[]
            for s in payload['sources']:
                for word in ('고장 기록','수리 완료'):
                    if word in s['text']:
                        cites.append(cite(hint,s,word))
            return {'citations':cites}
        data=find_sound_support(manifest,rows,[],ask,packet_characters=650,on_issue=lambda cid,msg:errors.append(cid))
        self.assertEqual(errors,['huge'])
        self.assertEqual(data['sound']['utterance_ids'],[0,1])
        self.assertEqual(data['sound']['citations'][0]['quote_offset'],900)
        self.assertGreater(sum(p['phase']=='anchor' for p in requests),1)

    def test_cache_rechecks_current_input_and_failed_context_stays_held(self):
        calls=[]
        def ask(instruction,payload,*,schema):
            calls.append(payload['phase'])
            return {'citations':[cite(payload['hints'][0],s,s['text']) for s in payload['sources']]}
        with tempfile.TemporaryDirectory() as directory:
            kwargs={'checkpoint':Path(directory)/'source.json','model_identity':'model-digest'}
            find_sound_support(self.manifest,self.rows,[],ask,**kwargs)
            count=len(calls)
            find_sound_support(self.manifest,self.rows,[],ask,**kwargs)
            self.assertEqual(len(calls),count)
            changed=copy.deepcopy(self.rows);changed[-1]['text']='다시 측정한 대사'
            def unavailable(instruction,payload,*,schema):
                self.assertEqual(payload['phase'],'context')
                raise ValueError('model offline')
            errors=[]
            self.assertFalse(find_sound_support(self.manifest,changed,[],unavailable,
                on_issue=lambda cid,reason:errors.append(reason),**kwargs))
            self.assertEqual(errors,['model offline'])
            find_sound_support(self.manifest,changed,[],ask,**kwargs)
            self.assertEqual(calls[count:],['context'])

    def test_overlapping_sentence_needs_cited_words_at_the_sound(self):
        row = {'start_sec':1, 'end_sec':20, 'text':'대기 중 경보 발생',
               'words':[{'word':w,'start_sec':a,'end_sec':b} for w,a,b in
                        [('대기',1,2),('중',2,3),('경보',16,17),('발생',17,18)]]}
        def ask(instruction,payload,*,schema):
            return {'citations':[cite(payload['hints'][0],s,'경보 발생') for s in payload['sources']]}
        self.assertFalse(find_sound_support(make_manifest([(2,3)]), [row], [], ask))
        self.assertFalse(find_sound_support(make_manifest([(3,16)]), [row], [], ask))
        data = find_sound_support(make_manifest([(16,17)]), [row], [], ask)
        self.assertEqual(data['sound']['citations'][0]['quote'], '경보 발생')

    def test_bad_context_reply_does_not_drop_an_independent_topic_in_the_same_packet(self):
        manifest = make_manifest([(10,11)])
        second = make_manifest([(50,51)])
        manifest['events'].append(dict(second['events'][0],event_id='other'))
        manifest['candidates'].append(dict(second['candidates'][0],candidate_id='other',event_ids=['other']))
        rows=[{'start_sec':t,'end_sec':t+1,'text':words} for t,words in
              [(10,'회선이 끊겼어'),(50,'전구가 고장났어'),(90,'회선을 복구했어')]]
        failed=[]
        def ask(instruction,payload,*,schema):
            if payload['phase']=='anchor':
                return {'citations':[cite(payload['hints'][0],s,s['text']) for s in payload['sources']]}
            return {'citations':[cite(h,s,s['text'] if h['text']==rows[0]['text'] else '없는 인용')
                                 for h in payload['hints'] for s in payload['sources'] if s['source_id']=='u2']}
        result=find_sound_support(manifest,rows,[],ask,on_issue=lambda cid,message:failed.append(cid))
        self.assertEqual(failed,['other'])
        self.assertEqual(result['sound']['utterance_ids'],[0,2])
        self.assertEqual(result['sound']['citations'][-1]['linked_anchor_quote'],rows[0]['text'])
