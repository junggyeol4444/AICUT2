import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import (ModelEvidenceUncertain, ModelInputTooLarge, produce, refine_story,
                              review_edited_story, _chapter_playback_spans, _plan_replay_occurrences)
from backend.producer import validate_analysis_manifest
from backend.database import Database


class LongformReplayReviewTest(unittest.TestCase):
    def test_replay_occurrences_can_be_selected_separately_and_chapters_follow(self):
        spans=[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]
        rows=[{'start_sec':1,'end_sec':2,'text':'첫 대사'},
              {'start_sec':10,'end_sec':11,'text':'후속 대사'}]
        story={'summary':'주제','context':'맥락','composition_mode':'longform','ranges':spans,
               'chapter_plan':[{'evidence_id':f'e{i}','summary':'장','ranges':[span],
                   'source_ranges':[{'start_sec':rows[span['first']]['start_sec'],
                                     'end_sec':rows[span['last']]['end_sec']}]} for i,span in enumerate(spans)]}
        def model(_name,_instruction,data,**_kwargs):
            if 'proposed_decisions' in data:return {'decision':'APPROVE','reason':'반복 없이도 이해 가능'}
            if 'playback_occurrences' in data:
                self.assertEqual(data['repeated_occurrence_ids'],['0','2'])
                return {'decisions':[{'id':'0','action':'KEEP','reason':'맥락'},
                                     {'id':'2','action':'REMOVE','reason':'반복 생략'}]}
            if 'selected_dialogue' in data:
                return {'decision':'APPROVE','reason':'근거','keep_cut_ids':[0],
                        'anchor_cut_ids':[0],'supported_summary':data['selected_dialogue'][0]['text']}
            return {'decision':'APPROVE','reason':'연결','title':'주제','context':'맥락',
                    'chapters':{name:{'role':'장','connection':'연결'} for name in ('e0','e1')}}
        with patch('backend.local_ai.chat',side_effect=model), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'확인'}):
            result=review_edited_story('model',story,rows)
        self.assertEqual([(item['first'],item['last']) for item in result['kept_ranges']],[(0,0),(1,1)])
        self.assertEqual([item['evidence_id'] for item in result['grounded_chapter_plan']],['e0','e1'])
        self.assertEqual(result['replay_occurrence_review']['decision'],'APPROVE')

    def test_uncertain_or_invalid_replay_selection_never_changes_existing_edit(self):
        spans=[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]
        rows=[{'start_sec':1,'end_sec':2,'text':'처음'},{'start_sec':10,'end_sec':11,'text':'후속'}]
        story={'summary':'주제','ranges':spans,'chapter_plan':[
            {'evidence_id':str(i),'summary':'장','ranges':[span]} for i,span in enumerate(spans)]}
        chapter_spans=_chapter_playback_spans(story['chapter_plan'],spans)
        for response in ({'decisions':[{'id':'0','action':'REMOVE','reason':'불완전'}]},
                         ModelInputTooLarge('입력 한도')):
            with self.subTest(response=response),patch('backend.local_ai.chat',side_effect=response if isinstance(response,Exception) else None,
                                                       return_value=None if isinstance(response,Exception) else response):
                unchanged,review=_plan_replay_occurrences('model',story,rows,chapter_spans)
            self.assertEqual(unchanged,story)
            self.assertEqual(review['decision'],'UNCERTAIN')

    def test_dialogue_edit_preserves_replay_order_with_and_without_model_split(self):
        rows=[{'start_sec':1,'end_sec':2,'text':'처음'},
              {'start_sec':10,'end_sec':11,'text':'후속'}]
        story={'summary':'주제','context':'맥락','reason':'근거','composition_mode':'longform',
               'ranges':[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]}
        for split in (False,True):
            def model(_name,_instruction,data,**_kwargs):
                ids=[row['id'] for row in data['transcript']]
                if split and len(ids)>1:raise ModelInputTooLarge('입력 한도')
                return {'decisions':[{'first':index,'last':index,'action':'KEEP','reason':'맥락'} for index in ids]}
            with self.subTest(split=split),patch('backend.local_ai.chat',side_effect=model):
                result=refine_story('model',story,rows)
                self.assertEqual([(span['first'],span['last']) for span in result['ranges']],
                                 [(0,0),(1,1),(0,0)])
        long_rows=[{**row,'text':row['text']*3100} for row in rows]
        def model(_name,_instruction,data,**_kwargs):
            return {'decisions':[{'first':row['id'],'last':row['id'],'action':'KEEP','reason':'맥락'}
                                 for row in data['transcript']]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=refine_story('model',story,long_rows)
        self.assertEqual([(span['first'],span['last']) for span in result['ranges']],[(0,0),(1,1),(0,0)])

    def test_oversized_dialogue_candidate_is_held_without_stopping_other_video(self):
        rows=[{'start_sec':1,'end_sec':2,'text':'큰 근거'},
              {'start_sec':10,'end_sec':11,'text':'다른 이야기'}]
        stories=[{'summary':name,'context':'맥락','reason':'근거','independence_score':.5,
                  'composition_mode':'longform','ranges':[{'first':index,'last':index,'reason':'대사'}],
                  'chapter_plan':[{'evidence_id':str(index),'summary':'장',
                                   'ranges':[{'first':index,'last':index}]}]}
                 for index,name in enumerate(('입력 초과','정상 롱폼'))]
        def refine(_model,story,_rows,**_kwargs):
            if story['summary']=='입력 초과':raise ModelInputTooLarge('대사와 소리 입력 한도 초과')
            return {**story,'edit_decisions':[]}
        review=lambda _m,s,_r,**_kw:{'decision':'APPROVE','reason':'검토',
                                      'kept_ranges':s['ranges'],'removed_ranges':[]}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':20},'transcript':rows,'observations':[]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':stories}), \
                 patch('backend.local_ai.select_evidence',return_value=stories), \
                 patch('backend.local_ai.retrieve_topic_source_evidence',side_effect=lambda _m,s,*_a,**_k:(s,None)), \
                 patch('backend.local_ai.refine_story',side_effect=refine), \
                 patch('backend.local_ai.review_edited_story',side_effect=review):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
        validate_analysis_manifest(result,20)
        self.assertEqual(result['episodes'][0]['metadata']['title'],'정상 롱폼')
        held=next(item for item in result['candidates'] if item['summary']=='입력 초과')
        self.assertEqual(held['decision'],'HOLD')
        self.assertIn('입력 한도 초과',held['decision_reason'])
        event=next(item for item in result['events'] if item['event_id']==held['event_ids'][0])
        self.assertEqual([(m['start_sec'],m['end_sec']) for m in event['mentions']],[(1,2)])

    def test_replayed_dialogue_is_reviewed_once_per_planned_occurrence(self):
        spans=[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]
        story={'summary':'전체 주제','context':'상황','composition_mode':'longform',
               'ranges':spans,'chapter_plan':[{'evidence_id':f'e{i}','summary':'장',
                   'ranges':[span]} for i,span in enumerate(spans)]}
        rows=[{'text':'처음 말'},{'text':'후속 말'}];reviewed=[]
        def model(_name,_instruction,data,**_kwargs):
            if 'selected_dialogue' in data:
                selected=data['selected_dialogue'];reviewed.append([item['text'] for item in selected])
                return {'decision':'APPROVE','reason':'맥락', 'keep_cut_ids':[0],
                        'anchor_cut_ids':[0], 'supported_summary':selected[0]['text']}
            return {'decision':'APPROVE','reason':'연결','title':'주제','context':'맥락',
                    'chapters':{f'e{i}':{'role':'장','connection':'연결'} for i in range(3)}}
        with patch('backend.local_ai.chat',side_effect=model), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'확인'}):
            result=review_edited_story('model',story,rows)
        self.assertEqual(reviewed,[['처음 말'],['후속 말'],['처음 말']])
        self.assertEqual([(item['first'],item['last']) for item in result['kept_ranges']],[(0,0),(1,1),(0,0)])

    def test_ambiguous_surviving_replay_is_held_without_model_calls(self):
        story={'summary':'주제','composition_mode':'longform','ranges':[{'first':0,'last':0}],
               'chapter_plan':[{'evidence_id':str(i),'summary':'장','ranges':[{'first':0,'last':0}]} for i in range(2)]}
        with patch('backend.local_ai.chat') as model,self.assertRaisesRegex(ModelEvidenceUncertain,'반복된 대사'):
            review_edited_story('model',story,[{'text':'반복'}])
        model.assert_not_called()

    def test_playback_conflicting_with_chapter_order_is_held(self):
        story={'summary':'주제','composition_mode':'longform',
               'ranges':[{'first':1,'last':1},{'first':0,'last':0}],
               'chapter_plan':[{'evidence_id':str(i),'summary':'장','ranges':[{'first':i,'last':i}]} for i in range(2)]}
        with patch('backend.local_ai.chat') as model,self.assertRaisesRegex(ModelEvidenceUncertain,'재생 순서'):
            review_edited_story('model',story,[{'text':'처음'},{'text':'다음'}])
        model.assert_not_called()

    def test_ambiguous_candidate_is_held_while_other_longform_is_created(self):
        rows=[{'start_sec':1,'end_sec':2,'text':'반복'},
              {'start_sec':10,'end_sec':11,'text':'다른 이야기'}]
        bad={'summary':'반복 보류','context':'반복 등장 구분 필요','reason':'근거',
             'independence_score':.5,'composition_mode':'longform',
             'ranges':[{'first':0,'last':0,'reason':'반복 대사'}],
             'chapter_plan':[{'evidence_id':str(i),'summary':'장',
                              'ranges':[{'first':0,'last':0}]} for i in range(2)]}
        good={'summary':'정상 롱폼','context':'맥락','reason':'근거','independence_score':.6,
              'composition_mode':'longform','ranges':[{'first':1,'last':1,'reason':'선택'}],
              'chapter_plan':[{'evidence_id':'good','summary':'장','ranges':[{'first':1,'last':1}]}]}
        def refine(_model,story,_rows,**_kwargs):return {**story,'edit_decisions':[]}
        def review(model,story,items,**kwargs):
            if story['summary']=='반복 보류':return review_edited_story(model,story,items,**kwargs)
            return {'decision':'APPROVE','reason':'검토','kept_ranges':story['ranges'],'removed_ranges':[]}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':20},'transcript':rows,'observations':[]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[bad,good]}), \
                 patch('backend.local_ai.select_evidence',return_value=[bad,good]), \
                 patch('backend.local_ai.retrieve_topic_source_evidence',side_effect=lambda _m,story,*_a,**_k:(story,None)), \
                 patch('backend.local_ai.refine_story',side_effect=refine), \
                 patch('backend.local_ai.review_edited_story',side_effect=review):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
        validate_analysis_manifest(result,20)
        self.assertEqual(len(result['episodes']),1)
        self.assertEqual(result['episodes'][0]['metadata']['title'],'정상 롱폼')
        held=[candidate for candidate in result['candidates'] if candidate['summary']=='반복 보류']
        self.assertEqual(len(held),1)
        self.assertEqual(held[0]['decision'],'HOLD')
        self.assertIn('반복된 대사',held[0]['decision_reason'])
        event=next(item for item in result['events'] if item['event_id']==held[0]['event_ids'][0])
        self.assertEqual([(m['start_sec'],m['end_sec']) for m in event['mentions']],[(1,2)])

    def test_only_ambiguous_candidate_remains_pending_not_no_content(self):
        rows=[{'start_sec':1,'end_sec':2,'text':'반복'}]
        story={'summary':'반복 보류','context':'맥락','reason':'근거','independence_score':.5,
               'composition_mode':'longform','ranges':[{'first':0,'last':0,'reason':'반복'}],
               'chapter_plan':[{'evidence_id':str(i),'summary':'장',
                                'ranges':[{'first':0,'last':0}]} for i in range(2)]}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':20},'transcript':rows,'observations':[]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[story]), \
                 patch('backend.local_ai.retrieve_topic_source_evidence',side_effect=lambda _m,s,*_a,**_k:(s,None)), \
                 patch('backend.local_ai.refine_story',side_effect=lambda _m,s,_r,**_k:{**s,'edit_decisions':[]}):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
            database=Database(root/'project.db');project=database.create_project({'file_path':str(root/'source.mp4')})
            database.set_media_info(project['project_id'],{'duration_sec':20,'width':10,'height':10,'audio_tracks':0})
            database.import_analysis(project['project_id'],result)
            self.assertEqual(database.get_project(project['project_id'])['status'],'EVALUATING')
        self.assertEqual(result['episodes'],[])
        self.assertEqual(result['candidates'][0]['decision'],'HOLD')

    def test_hold_survives_visual_discovery_failure_and_reports_both_reasons(self):
        rows=[{'start_sec':1,'end_sec':2,'text':'반복'}]
        story={'summary':'반복 보류','context':'맥락','reason':'근거','independence_score':.5,
               'composition_mode':'longform','ranges':[{'first':0,'last':0,'reason':'반복'}],
               'chapter_plan':[{'evidence_id':str(i),'summary':'장',
                                'ranges':[{'first':0,'last':0}]} for i in range(2)]}
        frame={'modality':'VISION','payload':{'model':'vision','coverage':'single_frame_only',
            'source_time_sec':1.5,'visible':'화면','uncertain':'미확인'}}
        sound={'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':1,'end_sec':2,
               'track_index':0,'confidence':None,'payload':{'ranked_descriptions':[]}}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.mkv';source.write_bytes(b'source')
            request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':20,'file_path':str(source)},
                'transcript':rows,'observations':[frame,sound]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',
                                 vision_model='vision',ffmpeg='ffmpeg')
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[story]), \
                 patch('backend.local_ai.retrieve_topic_source_evidence',side_effect=lambda _m,s,*_a,**_k:(s,None)), \
                 patch('backend.local_ai.proposal_frame_evidence',return_value=[]), \
                 patch('backend.local_ai.discover_visual_candidates',side_effect=OSError('화면 모델 연결 실패')), \
                 patch('backend.local_ai.discover_audio_candidates',side_effect=OSError('소리 모델 연결 실패')), \
                 patch('backend.local_ai.refine_story',side_effect=lambda _m,s,_r,**_k:{**s,'edit_decisions':[]}):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
        validate_analysis_manifest(result,20)
        self.assertEqual(result['episodes'],[])
        candidate=result['candidates'][0]
        self.assertEqual(candidate['decision'],'HOLD')
        self.assertIn('반복된 대사',candidate['decision_reason'])
        self.assertIn('화면 모델 연결 실패',candidate['decision_reason'])
        self.assertIn('소리 모델 연결 실패',candidate['decision_reason'])
        event=next(e for e in result['events'] if e['event_id']==candidate['event_ids'][0])
        self.assertEqual([(m['start_sec'],m['end_sec']) for m in event['mentions']],[(1,2)])
