import hashlib
import json
import unittest

from backend.longform_topic_hierarchy import build_topic_hierarchy, topic_cards_from_evidence, propose_cross_root_topics


def cards(count=9):
    return [{'id':f'p{i}','summary':f'사건 {i} '+('설명'*28),'uncertainty':'일부 맥락 미확인',
             'source_refs':[{'evidence_id':f'e{i}','packet_index':i,'source_offset':0,
                             'quote_start':0,'quote_end':2,'quote_status':'quoted'}]}
            for i in range(count)]


def grouped(instruction,data,**kwargs):
    ids=[card['id'] for card in data['cards']]
    return {'groups':[{'card_ids':ids,'summary':'잠정 주제','uncertainty':'다른 사건과의 연결 미확인',
                       'reason':'가상 묶음'}]}


class TopicHierarchyTest(unittest.TestCase):
    def _many_distinct_roots(self):
        root_cards=[{'id':f'r{i}','summary':f'사건 {i} '+('설명'*110),
                     'uncertainty':'주제 관계 미확인'} for i in range(60)]
        return {'cards':root_cards, 'root_ids':[card['id'] for card in root_cards]}

    def _root_response(self, instruction, data, **kwargs):
        allowed=kwargs['schema']['properties']['topics']['items']['properties']['root_ids']['items']['enum']
        topics=[]; assigned=set()
        if 'r0' in allowed and 'r59' in allowed:
            topics=[{'root_ids':['r59','r0'],'summary':'멀리 떨어진 연결 후보',
                     'reason':'앞뒤 관련성 가설','uncertainty':'원본 검토 필요'}]
            assigned={'r0','r59'}
        return {'topics':topics, 'unassigned':[{'root_id':identity,'reason':'관계 미확인'}
                                               for identity in allowed if identity not in assigned]}

    def test_large_root_review_preserves_all_and_compares_distant_roots(self):
        hierarchy=self._many_distinct_roots(); requests=[]; limit=5000
        def model(instruction,data,**kwargs):
            requests.append((instruction,data,kwargs['schema']))
            return self._root_response(instruction,data,**kwargs)
        result=propose_cross_root_topics(hierarchy,model,max_characters=limit)
        self.assertEqual(result.get('comparison_scope'),'partial')
        assigned={root for topic in result['topics'] for root in topic['root_ids']}
        unassigned={item['root_id'] for item in result['unassigned']}
        self.assertEqual(assigned|unassigned,set(hierarchy['root_ids']))
        self.assertFalse(assigned&unassigned)
        self.assertTrue(any({'r0','r59'}.issubset(set(topic['root_ids'])) for topic in result['topics']))
        self.assertTrue(any('r0' in schema['properties']['topics']['items']['properties']['root_ids']['items']['enum']
                            and 'r59' in schema['properties']['topics']['items']['properties']['root_ids']['items']['enum']
                            for _,_,schema in requests))
        for instruction,data,schema in requests:
            # A character transport bound does not establish the actual model token budget.
            self.assertLessEqual(len(json.dumps({'instruction':instruction,'data':data,'schema':schema},
                                                ensure_ascii=False)),limit)

    def test_large_root_review_resumes_valid_batches_and_invalidates_changed_digest(self):
        hierarchy=self._many_distinct_roots(); saved=[]; calls=[]; limit=5000
        def interrupted(instruction,data,**kwargs):
            calls.append((instruction,data,kwargs['schema']))
            if len(calls)==2:raise RuntimeError('중단')
            return self._root_response(instruction,data,**kwargs)
        with self.assertRaisesRegex(RuntimeError,'중단'):
            propose_cross_root_topics(hierarchy,interrupted,max_characters=limit,
                                      cache_identity='digest-one',save_checkpoint=saved.append)
        self.assertTrue(saved)
        first=json.dumps(calls[0],ensure_ascii=False,sort_keys=True)
        resumed=[]
        def model(instruction,data,**kwargs):
            resumed.append((instruction,data,kwargs['schema']))
            return self._root_response(instruction,data,**kwargs)
        result=propose_cross_root_topics(hierarchy,model,max_characters=limit,
                                         cache_identity='digest-one',checkpoint=saved[-1])
        self.assertNotIn(first,[json.dumps(call,ensure_ascii=False,sort_keys=True) for call in resumed])
        covered={root for topic in result['topics'] for root in topic['root_ids']}|{v['root_id'] for v in result['unassigned']}
        self.assertEqual(covered,set(hierarchy['root_ids']))
        resumed.clear()
        propose_cross_root_topics(hierarchy,model,max_characters=limit,
                                  cache_identity='digest-two',checkpoint=saved[-1])
        self.assertEqual(json.dumps(resumed[0],ensure_ascii=False,sort_keys=True),first)

    def test_cross_root_topics_can_connect_distant_roots_without_discarding_others(self):
        hierarchy={'cards':[{'id':f'h{i}','summary':f'장면 {i}','uncertainty':'불확실'} for i in range(3)],
                   'root_ids':['h0','h1','h2']}
        def model(instruction,data,**kwargs):
            return {'topics':[{'root_ids':['h2','h0'],'summary':'같은 제작 과정',
                               'reason':'이후와 준비를 연결','uncertainty':'연결 검토 필요'}],
                    'unassigned':[{'root_id':'h1','reason':'주제 연결 미확인'}]}
        result=propose_cross_root_topics(hierarchy,model)
        self.assertEqual(result['topics'][0]['root_ids'],['h2','h0'])
        self.assertEqual(result['unassigned'][0]['root_id'],'h1')

    def test_cross_root_topics_retry_when_a_root_is_missing(self):
        hierarchy={'cards':[{'id':'a','summary':'첫 사건','uncertainty':'없음'},
                            {'id':'b','summary':'다음 사건','uncertainty':'없음'}], 'root_ids':['a','b']}
        calls=[]
        def model(instruction,data,**kwargs):
            calls.append(data)
            return {'topics':[],'unassigned':[{'root_id':'a','reason':'미배정'}]}
        with self.assertRaisesRegex(ValueError,'누락'):
            propose_cross_root_topics(hierarchy,model)
        self.assertEqual(len(calls),3)
        self.assertIn('누락',calls[1]['correction'])

    def test_cross_root_retry_identifies_missing_and_conflicting_roots(self):
        hierarchy={'cards':[{'id':'a','summary':'준비','uncertainty':'확인 필요'},
                            {'id':'b','summary':'반응','uncertainty':'확인 필요'}],
                   'root_ids':['a','b']}
        calls=[]
        def model(_instruction,data,**_kwargs):
            calls.append(data)
            topic={'root_ids':['a'],'summary':'준비','reason':'준비 장면','uncertainty':'확인 필요'}
            if len(calls)==1:
                return {'topics':[topic],'unassigned':[{'root_id':'a','reason':'미확인'}]}
            self.assertIn('누락 ID: ["b"]',data['correction'])
            self.assertIn('배정/미배정 중복 ID: ["a"]',data['correction'])
            return {'topics':[topic],'unassigned':[{'root_id':'b','reason':'연결 미확인'}]}
        result=propose_cross_root_topics(hierarchy,model)
        self.assertEqual(result['topics'][0]['root_ids'],['a'])
        self.assertEqual(result['unassigned'][0]['root_id'],'b')
        self.assertEqual(len(calls),2)

    def test_cross_root_resume_uses_only_matching_model_and_valid_result(self):
        hierarchy={'cards':[{'id':'a','summary':'사건','uncertainty':'미확인'}], 'root_ids':['a']}
        saved=[]; calls=[]
        def model(instruction,data,**kwargs):
            calls.append(data)
            return {'topics':[],'unassigned':[{'root_id':'a','reason':'검토 필요'}]}
        propose_cross_root_topics(hierarchy,model,cache_identity='one',save_checkpoint=saved.append)
        propose_cross_root_topics(hierarchy,model,cache_identity='one',checkpoint=saved[0])
        self.assertEqual(len(calls),1)
        propose_cross_root_topics(hierarchy,model,cache_identity='two',checkpoint=saved[0])
        self.assertEqual(len(calls),2)
        saved[0]['result']['unassigned']=[]
        propose_cross_root_topics(hierarchy,model,cache_identity='one',checkpoint=saved[0])
        self.assertEqual(len(calls),3)

    def test_cards_keep_every_quote_and_the_unquoted_fragment(self):
        entry={'id':'e0','packet_index':2,'source_offset':10,'source_is_fragment':True,
               'quote_status':'present','uncertainty':'전체 맥락 미확인','quotes':[
                   {'summary':'철광석 발견 가설','summary_is_hypothesis':True,'quote_start':13,'quote_end':20},
                   {'summary':'제작 목표 가설','summary_is_hypothesis':True,'quote_start':22,'quote_end':27}]}
        unquoted={'id':'e0','packet_index':3,'source_offset':30,'source_is_fragment':True,
                  'quote_status':'not_identified','uncertainty':'뒤 조각 미확인','quotes':[]}
        result=topic_cards_from_evidence({'evidence':[entry,unquoted]})
        self.assertEqual(len(result),3)
        self.assertEqual([card['source_refs'][0]['evidence_id'] for card in result],['e0']*3)
        self.assertEqual(result[1]['source_refs'][0]['quote_start'],22)
        self.assertEqual(result[2]['source_refs'][0]['quote_status'],'not_identified')
        self.assertEqual(result[2]['uncertainty'],'뒤 조각 미확인')

    def test_cards_reject_unverified_or_inconsistent_quotes(self):
        entry={'id':'e0','packet_index':0,'source_offset':0,'source_is_fragment':False,
               'quote_status':'present','uncertainty':'불확실','quotes':[
                   {'summary':'사건','summary_is_hypothesis':False,'quote_start':1,'quote_end':2}]}
        with self.assertRaises(ValueError):topic_cards_from_evidence({'evidence':[entry]})
        entry['quotes']=[]
        with self.assertRaises(ValueError):topic_cards_from_evidence({'evidence':[entry]})

    def test_all_source_refs_and_children_survive_multiple_levels(self):
        initial=cards()
        result=build_topic_hierarchy(initial,grouped,max_characters=420)
        self.assertLess(len(result['root_ids']),len(initial))
        refs=[ref for root in result['root_ids'] for ref in result['nodes'][root]['source_refs']]
        self.assertEqual({ref['evidence_id'] for ref in refs},{f'e{i}' for i in range(len(initial))})
        self.assertEqual(result['source_cards'],initial)
        self.assertTrue(any(result['nodes'][root]['children'] for root in result['root_ids']))
        visited=[]
        def visit(identity):
            node=result['nodes'][identity]
            if not node['children']:visited.append(identity)
            for child in node['children']:visit(child)
        for root in result['root_ids']:visit(root)
        self.assertEqual(sorted(visited),sorted(card['id'] for card in initial))

    def test_missing_or_duplicate_cards_retry_and_never_save_invalid_batch(self):
        calls=[];saved=[]
        def invalid(instruction,data,**kwargs):
            calls.append(data)
            return {'groups':[{'card_ids':[data['cards'][0]['id']],'summary':'주제',
                               'uncertainty':'확인 필요','reason':'가상'}]}
        with self.assertRaisesRegex(ValueError,'누락'):
            build_topic_hierarchy(cards(5),invalid,max_characters=420,save_checkpoint=saved.append)
        self.assertEqual(len(calls),3)
        self.assertIn('누락',calls[1]['correction'])
        self.assertFalse(saved)

    def test_resume_reuses_validated_batches_but_invalidates_changed_source(self):
        initial=cards();saved=[];calls=[]
        def interrupted(instruction,data,**kwargs):
            calls.append(data)
            if len(calls)>1:raise RuntimeError('중단')
            return grouped(instruction,data,**kwargs)
        with self.assertRaises(RuntimeError):
            build_topic_hierarchy(initial,interrupted,max_characters=420,cache_identity='digest',save_checkpoint=saved.append)
        self.assertEqual(len(saved),1)
        first=[item['id'] for item in calls[0]['cards']]
        resumed=[]
        def response(instruction,data,**kwargs):
            resumed.append([item['id'] for item in data['cards']])
            return grouped(instruction,data,**kwargs)
        result=build_topic_hierarchy(initial,response,max_characters=420,cache_identity='digest',checkpoint=saved[-1])
        self.assertNotEqual(resumed[0],first)
        self.assertEqual(result['source_cards'],initial)
        changed=cards();changed[0]['source_refs'][0]['quote_end']=3
        resumed.clear()
        build_topic_hierarchy(changed,response,max_characters=420,cache_identity='digest',checkpoint=saved[-1])
        self.assertEqual(resumed[0],first)

    def test_unrelated_singletons_do_not_get_forced_into_a_video(self):
        def separate(instruction,data,**kwargs):
            return {'groups':[{'card_ids':[card['id']],'summary':card['summary'],
                'uncertainty':card['uncertainty'],'reason':'관계 미확인'} for card in data['cards']]}
        original=cards()
        result=build_topic_hierarchy(original,separate,max_characters=420)
        self.assertEqual(result['root_ids'],[card['id'] for card in original])
        self.assertEqual(result['source_cards'],original)
        self.assertTrue(all(not result['nodes'][root]['children'] for root in result['root_ids']))

    def test_resume_retains_same_level_but_invalidates_dependent_levels(self):
        original=cards(20);saved=[]
        build_topic_hierarchy(original,grouped,max_characters=420,cache_identity='digest',save_checkpoint=saved.append)
        checkpoint=json.loads(json.dumps(saved[-1]))
        level_zero=[key for key in checkpoint['batches'] if key.startswith('0:')]
        self.assertGreater(len(level_zero),1)
        self.assertTrue(any(key.startswith('1:') for key in checkpoint['batches']))

        missing=level_zero[0]; later=level_zero[-1]
        del checkpoint['batches'][missing]
        resumed=[]
        def stop_after_repair(value):
            resumed.append(value)
            raise RuntimeError('중단')
        with self.assertRaisesRegex(RuntimeError,'중단'):
            build_topic_hierarchy(original,grouped,max_characters=420,cache_identity='digest',
                                  checkpoint=checkpoint,save_checkpoint=stop_after_repair)
        self.assertIn(missing,resumed[-1]['batches'])
        self.assertIn(later,resumed[-1]['batches'])
        self.assertFalse(any(key.startswith('1:') for key in resumed[-1]['batches']))
        self.assertTrue(any(key.startswith('1:') for key in checkpoint['batches']))

    def test_unknown_model_identity_disables_hierarchy_checkpoint(self):
        original=cards(9);saved=[];calls=[]
        encoded=json.dumps(['topic-hierarchy-v1',None,420,original],ensure_ascii=False,allow_nan=False)
        signature=hashlib.sha256(encoded.encode()).hexdigest()
        checkpoint={'signature':signature,'batches':{'0:0':{'groups':[]}}}
        def model(instruction,data,**kwargs):
            calls.append(data)
            return grouped(instruction,data,**kwargs)
        build_topic_hierarchy(original,model,max_characters=420,checkpoint=checkpoint,
                              save_checkpoint=saved.append)
        self.assertTrue(calls)
        self.assertEqual(saved,[])
        self.assertNotIn('correction',calls[0])

    def test_cross_root_resume_keeps_later_batches_after_repair(self):
        hierarchy=self._many_distinct_roots();saved=[]
        propose_cross_root_topics(hierarchy,self._root_response,max_characters=5000,
                                  cache_identity='digest',save_checkpoint=saved.append)
        checkpoint=json.loads(json.dumps(saved[-1]))
        missing=next(iter(checkpoint['batches']))
        later=next(key for key in checkpoint['batches'] if key!=missing)
        del checkpoint['batches'][missing]
        resumed=[]
        def stop_after_repair(value):
            resumed.append(value)
            raise RuntimeError('중단')
        with self.assertRaisesRegex(RuntimeError,'중단'):
            propose_cross_root_topics(hierarchy,self._root_response,max_characters=5000,
                                      cache_identity='digest',checkpoint=checkpoint,save_checkpoint=stop_after_repair)
        self.assertIn(missing,resumed[-1]['batches'])
        self.assertIn(later,resumed[-1]['batches'])


if __name__=='__main__':unittest.main()
