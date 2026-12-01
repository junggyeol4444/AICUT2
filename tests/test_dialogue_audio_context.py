import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge, dialogue_audio_samples, produce, refine_story


class DialogueAudioContextTest(unittest.TestCase):
    def setUp(self):
        self.rows=[{'start_sec':1,'end_sec':2,'text':'첫 대사'},
                   {'start_sec':5,'end_sec':6,'text':'두 번째 대사'}]
        self.story={'summary':'주제','context':'맥락','reason':'근거','independence_score':.5,
                    'composition_mode':'longform','ranges':[{'first':0,'last':1,'reason':'대사'}]}
        self.audio=[{'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':1,'end_sec':2,
                     'track_index':0,'payload':{'label':'가능한 웃음','score':.2}},
                    {'modality':'AUDIO','kind':'AUDIO_COVERAGE_GAP','start_sec':5,'end_sec':6,
                     'track_index':1,'payload':{'reason':'분석하지 못함'}},
                    {'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':20,'end_sec':21,
                     'track_index':0,'payload':{'rms_dbfs':-20}}]

    def test_only_overlapping_sound_is_context_not_confirmed_event(self):
        self.assertEqual([item['start_sec'] for item in dialogue_audio_samples(self.audio,self.rows,[0,1])],[1,5])
        def model(_name,instruction,data,**_kwargs):
            self.assertIn('not silence',instruction.lower())
            self.assertEqual([item['start_sec'] for item in data['sampled_audio_context']],[1,5])
            self.assertEqual(data['sampled_audio_context'][1]['kind'],'AUDIO_COVERAGE_GAP')
            return {'decisions':[{'first':0,'last':1,'action':'KEEP','reason':'문맥 유지'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=refine_story('model',{**self.story,'dialogue_audio_context':self.audio},self.rows)
        self.assertEqual([(span['first'],span['last']) for span in result['ranges']],[(0,1)])

    def test_sound_is_omitted_when_it_is_not_supplied(self):
        def model(_name,instruction,data,**_kwargs):
            self.assertNotIn('sampled_audio_context',data)
            return {'decisions':[{'first':0,'last':1,'action':'KEEP','reason':'문맥'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            refine_story('model',self.story,self.rows)

    def test_one_utterance_splits_audio_without_losing_observations_and_keeps_conflicts(self):
        audio=[{'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':1,'end_sec':2,
                'track_index':track,'payload':{'label':str(track)}} for track in range(3)]
        story={**self.story,'ranges':[{'first':0,'last':0}],'dialogue_audio_context':audio}
        seen=[]
        def model(_name,_instruction,data,**_kwargs):
            values=data['sampled_audio_context']
            if len(values)>1:raise ModelInputTooLarge('한도 초과')
            track=values[0]['track_index'];seen.append(track)
            return {'decisions':[{'first':0,'last':0,'action':'KEEP' if track==1 else 'REMOVE','reason':'판단'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=refine_story('model',story,self.rows)
        self.assertEqual(seen,[0,1,2])
        self.assertEqual(result['edit_decisions'][0]['action'],'KEEP')
        self.assertEqual(result['dialogue_audio_context_scope'],'partial_model_input_limit')

    def test_split_dialogue_batches_never_receive_other_time_audio(self):
        seen=[]
        def model(_name,_instruction,data,**_kwargs):
            ids=[row['id'] for row in data['transcript']]
            if len(ids)>1:raise ModelInputTooLarge('한도 초과')
            seen.append((ids[0],[item['start_sec'] for item in data.get('sampled_audio_context',[])]))
            return {'decisions':[{'first':ids[0],'last':ids[0],'action':'KEEP','reason':'대사'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=refine_story('model',{**self.story,'dialogue_audio_context':self.audio},self.rows)
        self.assertEqual(seen,[(0,[1]),(1,[5])])
        self.assertEqual(result['dialogue_audio_context_scope'],'partial_model_input_limit')

    def test_audio_change_only_invalidates_overlapping_cached_batch(self):
        rows=[{'start_sec':1,'end_sec':2,'text':'가'*3100},{'start_sec':5,'end_sec':6,'text':'나'*3100}]
        calls=[]
        def model(_name,_instruction,data,**_kwargs):
            identity=data['transcript'][0]['id'];calls.append(identity)
            return {'decisions':[{'first':identity,'last':identity,'action':'KEEP','reason':'대사'}]}
        changed=[{**item,'payload':{'label':'변경'}} if item['start_sec']==1 else item for item in self.audio]
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model):
            checkpoint=Path(directory)/'batches.json'
            refine_story('model',{**self.story,'dialogue_audio_context':self.audio},rows,checkpoint=checkpoint)
            refine_story('model',{**self.story,'dialogue_audio_context':changed},rows,checkpoint=checkpoint)
        self.assertEqual(calls,[0,1,0])

    def test_producer_supplies_audio_to_speech_without_a_visual_model(self):
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'input.json';output=Path(directory)/'output.json'
            request.write_text(json.dumps({'project':{},'transcript':self.rows,'observations':self.audio}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            seen=[]
            def refine(_model,story,_rows,**_kwargs):
                seen.extend(story.get('dialogue_audio_context',[]))
                return {**story,'edit_decisions':[]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_audio_candidates',return_value={'events':[],'candidates':[],'episodes':[]}), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[self.story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[self.story]), \
                 patch('backend.local_ai.refine_story',side_effect=refine), \
                 patch('backend.local_ai.review_edited_story',return_value={
                     'decision':'APPROVE','kept_ranges':self.story['ranges'],'removed_ranges':[]}):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual([item['start_sec'] for item in seen],[1,5])
            self.assertTrue(result['episodes'][0]['metadata']['dialogue_audio_context_used'])

    def test_unverified_saved_audio_is_excluded_and_reason_reaches_video(self):
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'input.json';output=Path(directory)/'output.json'
            request.write_text(json.dumps({'project':{},'transcript':self.rows,'observations':self.audio,
                'audio_discovery_observations':[],
                'audio_discovery_exclusion_reason':'저장된 소리 출처를 확인할 수 없습니다.'}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            def refine(_model,story,_rows,**_kwargs):
                self.assertNotIn('dialogue_audio_context',story)
                return {**story,'edit_decisions':[]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[self.story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[self.story]), \
                 patch('backend.local_ai.refine_story',side_effect=refine), \
                 patch('backend.local_ai.review_edited_story',return_value={
                     'decision':'APPROVE','kept_ranges':self.story['ranges'],'removed_ranges':[]}):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertIn('출처를 확인할 수 없습니다',result['episodes'][0]['metadata']['audio_discovery_error'])


if __name__=='__main__':unittest.main()
