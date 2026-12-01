import unittest
import json
from unittest.mock import patch
from backend.local_ai import link_broadcast_history, _understand_window_batch


class BroadcastHistoryLinksTest(unittest.TestCase):
    def setUp(self):
        self.evidence={'0':{'payload':{'text':'아까 만든 장치가 아직 작동하지 않아요'}}}
        self.current={'new':{'description':'작동 실패','unresolved':'해결 여부','evidence_ids':['0']}}
        self.prior={'old':{'description':'장치 준비'}}
        self.link={'current_id':'new','prior_id':'old','relationship':'준비 후 작동 문제',
                   'evidence_id':'0','source_quote':'아까 만든 장치'}

    def test_rejects_wrong_event_quote_and_duplicate_connection(self):
        for links in ([{**self.link,'prior_id':'invented'}],[{**self.link,'source_quote':'장치가 작동합니다'}],
                      [{**self.link,'evidence_id':'other'}],[self.link,self.link]):
            with patch('backend.local_ai.chat',return_value={'links':links}),self.assertRaises(ValueError):
                link_broadcast_history('model',self.current,self.prior,self.evidence)

    def test_history_batches_keep_all_candidates_without_creating_events(self):
        prior={f'p{i}':{'description':'준비 단계 '+str(i)} for i in range(4)}
        visited=[]
        def respond(model,instruction,data,**kwargs):
            visited.extend(data['prior_records'])
            return {'links':[{**self.link,'prior_id':key} for key in data['prior_records']]}
        with patch('backend.local_ai.chat',side_effect=respond):
            links=link_broadcast_history('model',self.current,prior,self.evidence,batch_characters=65)
        self.assertEqual(visited,list(prior))
        self.assertEqual({l['current_id'] for l in links},{'new'})
        self.assertEqual(len(self.current),1)

    def test_oversized_record_is_lossless_and_repeated_link_is_not_duplicated(self):
        prior={'old':{'description':'준비 "내용"\n'*100,'unresolved':'결과 확인 필요'}}
        fragments=[]
        def respond(model,instruction,data,**kwargs):
            self.assertLessEqual(len(json.dumps(data['prior_records'],ensure_ascii=False)),240)
            fragments.append(data['prior_records']['old']['record_fragment'])
            return {'links':[self.link]}
        with patch('backend.local_ai.chat',side_effect=respond):
            links=link_broadcast_history('model',self.current,prior,self.evidence,batch_characters=240)
        self.assertGreater(len(fragments),1)
        offset=0
        for part in fragments:
            self.assertEqual(part['offset'],offset)
            offset+=len(part['serialized_text'])
            self.assertEqual(part['total_characters'],len(json.dumps(prior['old'],ensure_ascii=False)))
        self.assertEqual(json.loads(''.join(p['serialized_text'] for p in fragments)),prior['old'])
        self.assertEqual(links,[self.link])

    def test_large_relevant_history_is_separated_from_event_extraction(self):
        prior={f'p{i}':{'description':'이전 내용 '*100,'unresolved':'결과 미확인'} for i in range(30)}
        event={'description':'작동 문제','unresolved':'해결 여부','evidence_ids':['0'],'connections':[]}
        def respond(model,instruction,data,**kwargs):
            if 'current_records' in data:
                self.assertLess(len(str(data['prior_records'])),14000)
                return {'links':[]}
            self.assertEqual(data['prior_records'],{})
            return {'summary':'현재 작동 문제','records':[event]}
        catalog=[{'pattern_id':key,**value} for key,value in prior.items()]
        timeline=[{'start_sec':10,'end_sec':11,'payload':self.evidence['0']['payload']}]
        with patch('backend.local_ai.retrieve_production_patterns',return_value=catalog),patch(
                'backend.local_ai.chat',side_effect=respond) as call:
            result=_understand_window_batch('model',{'start_sec':10,'end_sec':12},timeline,{'records':prior})
        self.assertGreater(call.call_count,2)
        self.assertEqual(len(result['memory']['records']),len(prior)+1)
        self.assertEqual(len(prior),30)
