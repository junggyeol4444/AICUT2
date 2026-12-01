import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from backend.local_ai import understand_window, discover_chunk


class LocalUnderstandingTest(unittest.TestCase):
    def test_failed_later_batch_resumes_without_repeating_completed_inference(self):
        timeline=[{'start_sec':i,'end_sec':i+1,'payload':{'text':'상황'*75}} for i in range(2)]
        response={'summary':'상황 설명','records':[{'description':'설명','unresolved':'',
                   'evidence_ids':['0'],'connections':[]}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'memory.json'
            with patch('backend.local_ai.chat',side_effect=[response,RuntimeError('interrupted')]),self.assertRaises(RuntimeError):
                understand_window('model',{'start_sec':0,'end_sec':3},timeline,{},input_characters=400,checkpoint=checkpoint)
            with patch('backend.local_ai.chat',return_value=response) as call:
                result=understand_window('model',{'start_sec':0,'end_sec':3},timeline,{},input_characters=400,checkpoint=checkpoint)
            self.assertEqual(call.call_count,1)
            self.assertEqual(len(result['memory']['records']),2)
            with patch('backend.local_ai.chat',return_value=response) as call:
                understand_window('different-model',{'start_sec':0,'end_sec':3},timeline,{},input_characters=400,checkpoint=checkpoint)
            self.assertEqual(call.call_count,2)

    def test_large_transcript_is_not_truncated_and_does_not_invent_timestamps(self):
        original='가나다라'*400
        row={'start_sec':2,'end_sec':8,'modality':'STT','payload':{'text':original,'words':[{'word':'가','start':2}]}}
        calls=[]
        def respond(model,instruction,data,**kwargs):
            calls.extend(data['evidence'].values())
            return {'summary':'부분 맥락','records':[{'description':'부분 대사','unresolved':'후속 맥락',
                'evidence_ids':list(data['evidence']),'connections':[]}]}
        with patch('backend.local_ai.chat',side_effect=respond):
            result=understand_window('model',{'start_sec':0,'end_sec':10},[row],{},input_characters=500)
        self.assertGreater(len(calls),1)
        self.assertEqual(''.join(item['payload']['text'] for item in calls),original)
        self.assertTrue(all((item['start_sec'],item['end_sec'])==(2,8) for item in calls))
        self.assertTrue(all('words' not in item['payload'] for item in calls))
        self.assertIn('words',row['payload'])
        self.assertGreater(len(result['memory']['records']),1)

    def test_memory_stores_text_evidence_without_copying_word_timings(self):
        self.timeline[0]['payload']['words']=[{'word':'아직','start':12}]
        with patch('backend.local_ai.chat',return_value={'summary':'문제','records':[self.record]}):
            result=understand_window('model',self.window,self.timeline,self.memory)
        added=next(v for k,v in result['memory']['records'].items() if k!='earlier')
        self.assertNotIn('words',added['evidence'][0]['payload'])
        self.assertEqual(added['evidence'][0]['payload']['text'],self.timeline[0]['payload']['text'])
        self.assertIn('words',self.timeline[0]['payload'])

    def setUp(self):
        self.window={'start_sec':10,'end_sec':20}
        self.timeline=[{'start_sec':12,'end_sec':15,'modality':'STT',
                        'payload':{'text':'아까 만든 것이 아직 작동하지 않아요'}}]
        self.memory={'records':{'earlier':{'description':'장치를 만들겠다는 계획','unresolved':'완성 여부',
                                          'evidence':[],'start_sec':0,'end_sec':5}}}
        self.record={'description':'작동하지 않음을 설명','unresolved':'해결 여부','evidence_ids':['0'],
                     'connections':[{'record_id':'earlier','relationship':'이전 계획의 후속 상태'}]}

    def test_keeps_previous_evidence_and_links_distant_event(self):
        with patch('backend.local_ai.chat',return_value={'summary':'장치 작동 문제','records':[self.record]}):
            result=understand_window('chosen',self.window,self.timeline,self.memory)
        records=result['memory']['records']
        self.assertEqual(records['earlier'],self.memory['records']['earlier'])
        added=next(v for k,v in records.items() if k!='earlier')
        self.assertEqual(added['evidence'],self.timeline)
        self.assertEqual(added['connections'][0]['record_id'],'earlier')
        self.assertEqual(added['unresolved'],'해결 여부')
        self.assertEqual(len(self.memory['records']),1)

    def test_refuses_nonexistent_source_or_prior_memory(self):
        for change in ({'evidence_ids':['9']},{'connections':[{'record_id':'invented','relationship':'결과'}]},
                       {'evidence_ids':['0','0']}):
            with patch('backend.local_ai.chat',return_value={'summary':'요약','records':[{**self.record,**change}]}),self.assertRaises(ValueError):
                understand_window('model',self.window,self.timeline,self.memory)

    def test_empty_window_does_not_invent_events_or_call_model(self):
        with patch('backend.local_ai.chat') as call:
            result=understand_window('model',self.window,[],self.memory)
        call.assert_not_called()
        self.assertEqual(result['memory'],self.memory)

    def test_discovery_receives_context_but_cannot_select_old_source_ids(self):
        context=[{'summary':'이전에 만든다고 했던 장치'}]
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as call:
            discover_chunk('model','source events',[{'id':10,'text':'아직 안 돼'}],[],0,context)
        self.assertEqual(call.call_args.args[2]['broadcast_context'],context)
        with patch('backend.local_ai.chat',return_value={'stories':[{'ranges':[{'first':0,'last':0}]}]}),self.assertRaises(ValueError):
            discover_chunk('model','source events',[{'id':10,'text':'아직 안 돼'}],[],0,context)
