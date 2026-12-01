import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge, produce, retrieve_topic_source_evidence


class SourceSceneSearchTest(unittest.TestCase):
    def setUp(self):
        self.rows=[{'start_sec':1,'end_sec':2,'text':'도입'},
                   {'start_sec':40,'end_sec':42,'text':'무관한 대사'},
                   {'start_sec':90,'end_sec':92,'text':'결과를 확인했다'}]
        self.story={'summary':'작업 과정','context':'도입과 결과','reason':'실제 대사',
                    'independence_score':.7,'composition_mode':'longform',
                    'ranges':[{'first':0,'last':0,'reason':'도입'}],
                    'chapter_plan':[{'evidence_id':'e0','summary':'도입','role':'설명',
                                     'connection':'시작','ranges':[{'first':0,'last':0,'reason':'도입'}]}]}
        self.frames=[{'source_time_sec':80,'visible':'완성된 화면','uncertain':'진행 과정 미확인'}]

    def test_reviewed_speech_is_added_and_visual_remains_a_hypothesis(self):
        original=copy.deepcopy(self.story)
        answer={'matches':[{'source_id':'s:2','quote':'결과를 확인했다','reason':'결과 대사',
                            'role':'결과','connection':'작업 뒤 확인','before_chapter':1},
                           {'source_id':'v:0','quote':'완성된 화면','reason':'관련 가능성',
                            'role':'화면','connection':'화면 상태','before_chapter':1}]}
        review={'decision':'APPROVE','reason':'원문에 결과가 있음','quote':'결과를 확인했다'}
        with patch('backend.local_ai.chat',side_effect=[answer,review]):
            updated,search=retrieve_topic_source_evidence('model',self.story,self.rows,self.frames)
        self.assertEqual([(s['first'],s['last']) for s in updated['ranges']],[(0,0),(2,2)])
        self.assertEqual(updated['chapter_plan'][1]['evidence_id'],'retrieved-speech-2')
        self.assertEqual(search['visual'][0]['source']['source_time_sec'],80)
        self.assertNotIn('timeline',search['visual'][0])
        self.assertEqual(self.story,original)

    def test_invalid_source_quote_is_not_accepted(self):
        bad={'matches':[{'source_id':'s:2','quote':'없는 문장','reason':'결과',
                         'role':'결과','connection':'연결','before_chapter':1}]}
        with patch('backend.local_ai.chat',return_value=bad),self.assertRaises(ValueError):
            retrieve_topic_source_evidence('model',self.story,self.rows,self.frames)

    def test_search_can_attach_a_distant_scene_to_an_existing_chapter(self):
        answer={'matches':[{'source_id':'s:2','quote':'결과를 확인했다','reason':'결과 대사',
                            'role':'결과','connection':'작업 뒤 확인','before_chapter':0,
                            'target_chapter':0,'before_range':1}]}
        review={'decision':'APPROVE','reason':'원문 확인','quote':'결과를 확인했다'}
        with patch('backend.local_ai.chat',side_effect=[answer,review]) as model:
            updated,_=retrieve_topic_source_evidence('model',self.story,self.rows,self.frames)
        self.assertEqual(len(updated['chapter_plan']),1)
        self.assertEqual([(s['first'],s['last']) for s in updated['chapter_plan'][0]['ranges']],[(0,0),(2,2)])
        self.assertEqual(model.call_args_list[0].args[2]['topic_plan']['chapters'][0]['ranges'],
                         [{'first_source_id':'s:0','last_source_id':'s:0'}])

    def test_model_limit_splits_source_and_marks_partial_comparison(self):
        seen=[]
        def model(_name,_instruction,data,**_kwargs):
            if 'sources' in data:
                if len(data['sources'])>1:raise ModelInputTooLarge('입력 한도')
                seen.append(data['sources'][0]['source_id'])
                return {'matches':[]}
            raise AssertionError('unexpected review')
        with patch('backend.local_ai.chat',side_effect=model):
            updated,search=retrieve_topic_source_evidence('model',self.story,self.rows,self.frames)
        self.assertEqual(set(seen),{'s:0','s:1','s:2','v:0'})
        self.assertEqual(search['scope'],'partial')
        self.assertEqual(updated['ranges'],self.story['ranges'])

    def test_producer_passes_reviewed_retrieved_dialogue_into_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{},'transcript':self.rows,'observations':[]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            found={'matches':[{'source_id':'s:2','quote':'결과를 확인했다','reason':'결과',
                               'role':'결과','connection':'작업 후 확인','before_chapter':1}]}
            review={'decision':'APPROVE','reason':'원문 확인','quote':'결과를 확인했다'}
            def refine(_model,story,_rows,**_kwargs):
                self.assertEqual([(s['first'],s['last']) for s in story['ranges']],[(0,0),(2,2)])
                return {**story,'edit_decisions':[]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[self.story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[self.story]), \
                 patch('backend.local_ai.refine_story',side_effect=refine), \
                 patch('backend.local_ai.review_edited_story',side_effect=lambda _m,story,_r,**_k:{
                     'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[]}), \
                 patch('backend.local_ai.chat',side_effect=[found,review]):
                produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
            cuts=result['episodes'][0]['timeline']
            self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in cuts],[(1,2),(90,92)])
            self.assertEqual(result['episodes'][0]['metadata']['source_retrieval']['speech'][0]['decision'],'APPROVE')


if __name__=='__main__':unittest.main()
