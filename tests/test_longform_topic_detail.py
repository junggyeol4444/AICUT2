import json
import unittest
from backend.longform_topic_detail import combine_topic_roots, review_topic_members


def hierarchy():
    cards=[{'id':f'p{i}','summary':f'사건 설명 {i}','uncertainty':'맥락 미확인',
            'source_refs':[{'evidence_id':'e0' if i<2 else 'e1','packet_index':i,'source_offset':i*10}]}
           for i in range(3)]
    nodes={c['id']:{**c,'children':[]} for c in cards}
    nodes['@h']={'id':'@h','summary':'주제 가설','uncertainty':'연결 미확인','children':['p0','p2'],
                 'source_refs':cards[0]['source_refs']+cards[2]['source_refs']}
    return {'nodes':nodes,'root_ids':['@h','p1'],'source_cards':cards}


def response(_instruction,data,**_kwargs):
    return {'decisions':[{'card_id':c['id'],'decision':'INCLUDE','reason':'관련 후보',
                          'source_indices':[0]} for c in data['cards']]}


class TopicDetailTests(unittest.TestCase):
    def test_combines_selected_roots_without_changing_source_or_losing_fragments(self):
        source=hierarchy();before=json.dumps(source,ensure_ascii=False,sort_keys=True)
        combined=combine_topic_roots(source,['@h','p1'],'결합 주제','관계 미확인')
        self.assertEqual(json.dumps(source,ensure_ascii=False,sort_keys=True),before)
        self.assertEqual({c['id'] for c in combined['source_cards']},{'p0','p1','p2'})
        result=review_topic_members(combined,response,max_characters=1000)
        self.assertEqual({r['card_id'] for r in next(iter(result['topics'].values()))},{'p0','p1','p2'})
        selected=combine_topic_roots(source,['p1'],'단독 주제','불확실')
        self.assertEqual([c['id'] for c in selected['source_cards']],['p1'])
        self.assertEqual(len(source['source_cards']),3)

    def test_combination_rejects_duplicates_unknown_or_forged_roots(self):
        for roots in ([],['p1','p1'],['not-a-root']):
            with self.subTest(roots=roots), self.assertRaises(ValueError):
                combine_topic_roots(hierarchy(),roots,'주제','불확실')
        source=hierarchy();source['nodes']['@h']['source_refs']=[]
        with self.assertRaisesRegex(ValueError,'출처'):
            combine_topic_roots(source,['@h'],'주제','불확실')

    def test_preserves_fragment_provenance_and_does_not_compare_other_roots(self):
        h=hierarchy()
        def compare(instruction,data,**kwargs):
            result=response(instruction,data,**kwargs)
            if data['topic']['id']=='p1':result['decisions'][0].update(decision='UNCERTAIN',source_indices=[])
            return result
        result=review_topic_members(h,compare,max_characters=1000)
        self.assertEqual([r['card_id'] for r in result['topics']['@h']],['p0','p2'])
        self.assertEqual(result['topics']['p1'][0]['decision'],'UNCERTAIN')
        self.assertEqual(result['uncompared']['@h'],['p1'])
        self.assertEqual(result['topics']['@h'][0]['cited_refs'],h['source_cards'][0]['source_refs'])
        self.assertEqual(result['topics']['@h'][0]['scope'],'source_card_only')

    def test_missing_or_forged_source_indices_retry_and_do_not_checkpoint(self):
        for bad in ({'decisions':[]}, {'decisions':[{'card_id':'p1','decision':'INCLUDE',
                  'reason':'가상','source_indices':[99]}]}):
            saved=[]; calls=[]
            def fail(_instruction,data,**_kwargs):calls.append(data);return bad
            single=hierarchy();single['root_ids']=['@h','p1']
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                review_topic_members(single,fail,cache_identity='digest',save_checkpoint=saved.append)
            self.assertEqual(len(calls),3)
            self.assertIn('correction',calls[1])
            self.assertFalse(saved)

    def test_wrong_source_offset_is_retried_with_card_specific_allowed_index(self):
        h=hierarchy();calls=[]
        def compare(instruction,data,**kwargs):
            calls.append(data)
            for card in data['cards']:
                self.assertEqual([ref['source_index'] for ref in card['source_refs']],[0])
            if len(calls)==1:
                result=response(instruction,data,**kwargs)
                result['decisions'][0]['source_indices']=[99]
                return result
            if len(calls)==2:
                self.assertIn('사건 후보 p0',data['correction'])
                self.assertIn('허용 source_index: [0]',data['correction'])
            return response(instruction,data,**kwargs)
        result=review_topic_members(h,compare,max_characters=4000)
        self.assertEqual(result['topics']['@h'][0]['cited_refs'],h['source_cards'][0]['source_refs'])
        self.assertNotIn('source_index',result['topics']['@h'][0]['cited_refs'][0])

    def test_unquoted_only_include_is_retried_as_uncertain_not_invented(self):
        h=hierarchy(); h['source_cards'][0]['source_refs'][0]['quote_status']='not_identified'
        h['nodes']['p0']['source_refs'][0]['quote_status']='not_identified'
        calls=[]
        def compare(instruction,data,**kwargs):
            calls.append(data)
            result=response(instruction,data,**kwargs)
            if len(calls)==2:
                self.assertIn('사건 후보 p0',data['correction'])
                self.assertIn('UNCERTAIN',data['correction'])
                result['decisions'][0].update(decision='UNCERTAIN',source_indices=[])
            return result
        result=review_topic_members(h,compare,max_characters=4000)
        self.assertEqual(result['topics']['@h'][0]['decision'],'UNCERTAIN')
        self.assertEqual(result['topics']['@h'][0]['cited_refs'],[])

    def test_resume_revalidates_and_invalidates_changed_source(self):
        h=hierarchy();saved=[];calls=[]
        def interrupted(instruction,data,**kwargs):
            calls.append(data)
            if len(calls)>1:raise RuntimeError('interrupted')
            return response(instruction,data,**kwargs)
        with self.assertRaises(RuntimeError):
            review_topic_members(h,interrupted,cache_identity='digest',save_checkpoint=saved.append)
        calls=[]
        def next_request(instruction,data,**kwargs):calls.append(data);return response(instruction,data,**kwargs)
        review_topic_members(h,next_request,cache_identity='digest',checkpoint=saved[-1])
        self.assertEqual([c['topic']['id'] for c in calls],['p1'])
        h['source_cards'][0]['source_refs'][0]['source_offset']=50
        calls.clear()
        review_topic_members(h,next_request,cache_identity='digest',checkpoint=saved[-1])
        self.assertEqual([c['topic']['id'] for c in calls],['@h','p1'])
        h['nodes']['p0']['summary']='변조된 설명'
        with self.assertRaisesRegex(ValueError,'변조'):
            review_topic_members(h,next_request,cache_identity='digest',checkpoint=saved[-1])

    def test_unknown_digest_disables_resume_and_checkpoint(self):
        calls=[];saved=[]
        def collect(instruction,data,**kwargs):calls.append(data);return response(instruction,data,**kwargs)
        review_topic_members(hierarchy(),collect,checkpoint={'signature':'anything','batches':{}},save_checkpoint=saved.append)
        self.assertEqual(len(calls),2)
        self.assertEqual(saved,[])

    def test_resume_keeps_later_completed_batches_if_interrupted(self):
        h=hierarchy(); saved=[]
        review_topic_members(h,response,cache_identity='digest',save_checkpoint=saved.append)
        checkpoint=json.loads(json.dumps(saved[-1]))
        missing=next(iter(checkpoint['batches']))
        later=next(key for key in checkpoint['batches'] if key!=missing)
        del checkpoint['batches'][missing]
        resumed=[]
        def stop_after_repair(value):
            resumed.append(value)
            raise RuntimeError('중단')
        with self.assertRaisesRegex(RuntimeError,'중단'):
            review_topic_members(h,response,cache_identity='digest',checkpoint=checkpoint,
                                 save_checkpoint=stop_after_repair)
        self.assertIn(missing,resumed[-1]['batches'])
        self.assertIn(later,resumed[-1]['batches'])

    def test_leaf_exclude_never_claims_entire_event_excluded(self):
        def compare(instruction,data,**kwargs):
            result=response(instruction,data,**kwargs)
            for item in result['decisions']:
                if item['card_id']=='p0':item.update(decision='EXCLUDE',source_indices=[])
            return result
        result=review_topic_members(hierarchy(),compare)
        self.assertEqual(result['topics']['@h'][0]['decision'],'EXCLUDE')
        self.assertEqual(result['topics']['p1'][0]['decision'],'INCLUDE')
        self.assertNotIn('episodes',result)

    def test_unquoted_fragment_alone_cannot_support_include(self):
        h=hierarchy()
        h['source_cards'][0]['source_refs'][0]['quote_status']='not_identified'
        with self.assertRaisesRegex(ValueError,'인용을 찾지 못한'):
            review_topic_members(h,response)

