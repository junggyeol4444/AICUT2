import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge, _chapter_playback_spans, _plan_replay_occurrences


class ReplayBatchSelectionTest(unittest.TestCase):
    def setUp(self):
        self.rows=[{'start_sec':1,'end_sec':2,'text':'반복 대사'},
                   {'start_sec':3,'end_sec':4,'text':'같은 장의 맥락'},
                   {'start_sec':10,'end_sec':11,'text':'다음 장'}]
        spans=[{'first':0,'last':1},{'first':2,'last':2},{'first':0,'last':0}]
        self.story={'summary':'주제','context':'상황','ranges':spans,'chapter_plan':[
            {'evidence_id':str(i),'summary':f'장 {i}','ranges':[span]} for i,span in enumerate(spans)]}
        self.chapters=_chapter_playback_spans(self.story['chapter_plan'],spans)

    def test_split_retains_each_chapters_complete_context_and_original_occurrence_times(self):
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_decisions' in data:return {'decision':'APPROVE','reason':'검토'}
            ids=data['repeated_occurrence_ids']
            if len(ids)>1:raise ModelInputTooLarge('한도 초과')
            seen.append((ids,[item['id'] for item in data['playback_occurrences']],
                         [item['start_sec'] for item in data['playback_occurrences']]))
            return {'decisions':[{'id':ids[0],'action':'KEEP' if ids[0]=='0' else 'REMOVE','reason':'판단'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            story,review=_plan_replay_occurrences('model',self.story,self.rows,self.chapters)
        self.assertEqual(seen,[(['0'],['0','1'],[1,3]),(['3'],['3'],[1])])
        self.assertEqual([(s['first'],s['last']) for s in story['ranges']],[(0,1),(2,2)])
        self.assertEqual([c['evidence_id'] for c in story['chapter_plan']],['0','1'])
        self.assertEqual(review['scope'],'partial_model_limit')
        self.assertEqual([d['playback_position'] for d in review['decisions']],[1,4])

    def test_split_due_to_review_response_limit_also_reviews_each_batch(self):
        targets=[]
        def model(_model,_instruction,data,**_kwargs):
            ids=data['repeated_occurrence_ids']
            if 'proposed_decisions' in data:
                if len(ids)>1:raise ValueError('모델 응답이 길이 한도에서 잘렸습니다.')
                targets.append(ids[0]);return {'decision':'APPROVE','reason':'검토'}
            return {'decisions':[{'id':key,'action':'KEEP','reason':'맥락'} for key in ids]}
        with patch('backend.local_ai.chat',side_effect=model):
            story,review=_plan_replay_occurrences('model',self.story,self.rows,self.chapters)
        self.assertEqual(targets,['0','3'])
        self.assertEqual(story['ranges'],self.story['ranges'])
        self.assertEqual(review['scope'],'partial_model_limit')

    def test_rejected_or_oversized_single_batch_preserves_the_entire_original_story(self):
        for mode in ('reject','too_large'):
            def model(_model,_instruction,data,**_kwargs):
                ids=data['repeated_occurrence_ids']
                if len(ids)>1:raise ModelInputTooLarge('한도')
                if mode=='too_large':raise ModelInputTooLarge('한 등장도 초과')
                if 'proposed_decisions' in data:return {'decision':'REJECT','reason':'맥락 부족'}
                return {'decisions':[{'id':ids[0],'action':'REMOVE','reason':'제안'}]}
            with self.subTest(mode=mode),patch('backend.local_ai.chat',side_effect=model):
                story,review=_plan_replay_occurrences('model',self.story,self.rows,self.chapters)
            self.assertEqual(story,self.story)
            self.assertIn(review['decision'],('REJECT','UNCERTAIN'))
            self.assertEqual(review['scope'],'partial_model_limit')

    def test_reviewed_batch_reused_after_other_batch_fails(self):
        calls=[];fail=[True]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_decisions' in data:return {'decision':'APPROVE','reason':'검토'}
            ids=data['repeated_occurrence_ids']
            if len(ids)>1:raise ModelInputTooLarge('한도')
            identity=ids[0];calls.append(identity)
            if identity=='3' and fail[0]:fail[0]=False;raise OSError('연결 실패')
            return {'decisions':[{'id':identity,'action':'KEEP','reason':'맥락'}]}
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model):
            checkpoint=Path(directory)/'replay.json'
            first,held=_plan_replay_occurrences('model',self.story,self.rows,self.chapters,checkpoint=checkpoint)
            second,review=_plan_replay_occurrences('model',self.story,self.rows,self.chapters,checkpoint=checkpoint)
        self.assertEqual(first,self.story)
        self.assertEqual(held['decision'],'UNCERTAIN')
        self.assertEqual(second['ranges'],self.story['ranges'])
        self.assertEqual(review['decision'],'APPROVE')
        self.assertEqual(calls,['0','3','3'])


if __name__=='__main__':unittest.main()
