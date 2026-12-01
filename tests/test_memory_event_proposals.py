import unittest
from unittest.mock import patch
from backend.local_ai import memory_event_proposals, select_evidence


class MemoryEventProposalsTest(unittest.TestCase):
    def setUp(self):
        self.rows=[{'start_sec':0,'end_sec':2,'text':'먼저 준비합니다'},
                   {'start_sec':5,'end_sec':7,'text':'다른 이야기'},
                   {'start_sec':90,'end_sec':92,'text':'이제 해결됐습니다'}]
        self.evidence=[{'modality':'STT','start_sec':r['start_sec'],'end_sec':r['end_sec'],
                        'payload':{'text':r['text']}} for r in (self.rows[0],self.rows[2])]
        self.windows=[{'start_sec':90,'end_sec':100,'memory':{'records':{'event':{
            'description':'준비 후 해결','unresolved':'','evidence':self.evidence}}}}]

    def test_restores_distant_context_without_filling_the_gap(self):
        proposals=memory_event_proposals(self.windows,self.rows,[])
        self.assertEqual([(r['first'],r['last']) for r in proposals[0]['ranges']],[(0,0),(2,2)])
        self.assertEqual(proposals[0]['memory_record_id'],'event')
        self.assertNotIn('independence_score',proposals[0])
        self.assertEqual(memory_event_proposals(self.windows,self.rows,proposals),[])

    def test_partial_or_changed_evidence_does_not_authorize_full_interval(self):
        for field,value in (('text_fragment',{'offset':0}),('end_sec',3),('modality','VISION')):
            original=self.evidence[0].copy()
            self.evidence[0][field]=value
            self.assertEqual(memory_event_proposals(self.windows,self.rows,[]),[])
            self.evidence[0].clear();self.evidence[0].update(original)
        self.evidence[0]['payload']['text']='없는 대사'
        self.assertEqual(memory_event_proposals(self.windows,self.rows,[]),[])

    def test_same_time_on_another_audio_track_is_not_the_same_evidence(self):
        self.evidence[0]['track_index']=1
        self.assertEqual(memory_event_proposals(self.windows,self.rows,[]),[])

    def test_ambiguous_duplicate_rows_do_not_silently_choose_one(self):
        self.assertEqual(memory_event_proposals(self.windows,[*self.rows,self.rows[0]],[]),[])

    def test_adjacent_transcript_ids_do_not_fill_unobserved_silence(self):
        result=memory_event_proposals(self.windows,[self.rows[0],self.rows[2]],[])
        self.assertEqual([(r['first'],r['last']) for r in result[0]['ranges']],[(0,0),(1,1)])

    def test_mixed_memory_preserves_verified_speech_and_separate_current_observations(self):
        visual={'modality':'VISION','kind':'SAMPLED_VISIBLE_STATE','start_sec':1,'end_sec':1.0001,
                'track_index':None,'confidence':None,'payload':{'source_time_sec':1,'model':'vision',
                    'coverage':'single_frame_only','visible':'도구 화면','uncertain':'동작 미확인'}}
        sound={'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':90,'end_sec':92,
               'track_index':0,'confidence':None,'payload':{'rms_dbfs':-12}}
        self.evidence.extend([visual,sound])
        result=memory_event_proposals(self.windows,self.rows,[],[visual,sound],vision_model='vision')
        self.assertEqual([(s['first'],s['last']) for s in result[0]['ranges']],[(0,0),(2,2)])
        self.assertEqual(result[0]['memory_non_speech_evidence'],[visual,sound])
        self.assertEqual(result[0]['context'],'')
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as model:
            select_evidence('model',result,[])
        proposal=model.call_args.args[2]['proposals'][0]
        self.assertEqual(proposal['memory_non_speech_evidence'],[visual,sound])
        self.assertNotIn('text',proposal['memory_non_speech_evidence'][0]['payload'])

    def test_mixed_memory_rejects_missing_changed_or_wrong_model_observations(self):
        visual={'modality':'VISION','kind':'SAMPLED_VISIBLE_STATE','start_sec':1,'end_sec':1.0001,
                'track_index':None,'confidence':None,'payload':{'source_time_sec':1,'model':'vision',
                    'coverage':'single_frame_only','visible':'도구 화면','uncertain':'동작 미확인'}}
        self.evidence.append(visual)
        changed={**visual,'payload':{**visual['payload'],'visible':'다른 영상'}}
        self.assertEqual(memory_event_proposals(self.windows,self.rows,[],[changed],vision_model='vision'),[])
        self.assertEqual(memory_event_proposals(self.windows,self.rows,[],[visual],vision_model='other'),[])
        self.assertEqual(memory_event_proposals(self.windows,self.rows,[],[visual],vision_model=None),[])
        self.assertEqual(memory_event_proposals(self.windows,self.rows,[],[],vision_model='vision'),[])

    def test_mixed_memory_attaches_supplemental_evidence_without_changing_existing_cut(self):
        audio={'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':0,'end_sec':2,
               'track_index':1,'confidence':None,'payload':{'rms_dbfs':-15}}
        self.evidence[:]=[self.evidence[0],audio]
        existing=[{'summary':'기존 후보','ranges':[{'first':0,'last':0}]}]
        self.assertEqual(memory_event_proposals(self.windows,self.rows,existing,[audio]),[])
        self.assertEqual(existing[0]['summary'],'기존 후보')
        self.assertEqual(existing[0]['ranges'],[{'first':0,'last':0}])
        self.assertEqual(existing[0]['memory_non_speech_evidence'],[audio])

    def test_only_known_memory_links_reach_planning_as_hypotheses(self):
        proposed=[{'summary':'준비','ranges':[{'first':0,'last':0}],'memory_record_id':'old'},
                  {'summary':'결과','ranges':[{'first':2,'last':2}],'memory_record_id':'later',
                   'memory_connections':[{'record_id':'old','relationship':'후속 상황'},
                                         {'record_id':'missing','relationship':'확인 안 됨'}]}]
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as call:
            select_evidence('model',proposed,[])
        entries=call.call_args.args[2]['proposals']
        self.assertEqual(entries[1]['prior_context_hypotheses'],[{'evidence_id':'e0','relationship':'후속 상황'}])

    def test_existing_discovered_scene_keeps_its_memory_connections(self):
        records=self.windows[0]['memory']['records']
        records['event']['evidence']=[self.evidence[0]]
        records['later']={'description':'해결','evidence':[self.evidence[1]],
                          'connections':[{'record_id':'event','relationship':'준비한 작업의 후속'}]}
        existing=[{'summary':'이미 발견한 준비','ranges':[{'first':0,'last':0}]}]
        recovered=memory_event_proposals(self.windows,self.rows,existing)
        self.assertEqual(len(recovered),1)
        self.assertEqual(existing[0]['summary'],'이미 발견한 준비')
        self.assertEqual(existing[0]['ranges'],[{'first':0,'last':0}])
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as call:
            select_evidence('model',existing+recovered,[])
        entries=call.call_args.args[2]['proposals']
        self.assertEqual(entries[1]['prior_context_hypotheses'],[
            {'evidence_id':'e0','relationship':'준비한 작업의 후속'}])
