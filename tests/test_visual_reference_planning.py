import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.content_intelligence import validate_reference
from backend.database import Database
from backend.local_ai import plan_visual_candidates, produce


def scene(event, start, end):
    return {'event_id':event,'start_frame':start,'end_frame':end,'role':'문 상태 비교','connection':'관찰 시점을 비교'}


class VisualReferencePlanningTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.frames = [{'source_time_sec':t, 'visible':'문 상태 '+str(t), 'uncertain':'원인 미확인'}
                       for t in [2,7,700,705]]
        self.events = [{'event_id':eid,'summary':'문 상태','mentions':[
            {'start_sec':t,'end_sec':t+.01,'role':'표본'} for t in times]}
            for eid,times in [('door',[2,7,700,705]),('other',[700,705])]]
        self.manifest = {'events':self.events,'candidates':[{'candidate_id':'c','event_ids':['door'],
            'summary':'문 상태 변화','independence_score':.6,'decision':'HOLD'}], 'episodes':[]}
        self.reference = {'pattern_id':'p','kind':'FRAMING','title':'상태 대비','description':'화면에 나타난 차이를 비교',
                          'confidence':.6,'evidence':[{'at_sec':80,'event_id':'door','observation':'공개 영상 표본'}]}
        self.draft = {'title':'상태 비교','reason':'관찰 근거','context':'원인은 알 수 없음',
                      'cuts':[scene('door','2','3'),scene('door','0','1')],
                      'pattern_decisions':{'p':{'action':'APPLY','reason':'이번 문 상태의 차이를 비교',
                                                 'source_evidence_ids':['door']}}}

    def test_produce_then_import_preserves_both_sources_after_event_id_collision(self):
        db = Database(self.root/'aicut.db')
        project = db.create_project({'file_path':'test.mkv'})['project_id']
        db.save_youtube_reference(validate_reference({'video_id':'abcdefghijk','patterns':[
            self.reference, {**self.reference,'pattern_id':'skipped','title':'비교할 수 없는 배치'}]}))
        db.import_analysis(project, {'events':[self.events[0]]})
        data = db.analysis_input(project)
        self.draft['pattern_decisions']['skipped'] = {'action':'SKIP','reason':'장면 관계가 다름','source_evidence_ids':[]}
        source, output = self.root/'source.json', self.root/'output.json'
        source.write_text(json.dumps(data),encoding='utf-8')
        def choose(model, instruction, payload, **kwargs):
            if 'production_patterns' in payload:
                self.assertEqual({p['pattern_id'] for p in payload['production_patterns']},{'p','skipped'})
                return {'videos':[self.draft]}
            return {'decision':'APPROVE','reason':'앞뒤 시점 차이를 확인'}
        with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                patch('backend.local_ai.sampled_visual_context',return_value=self.frames), \
                patch('backend.local_ai.discover_visual_candidates',return_value=self.manifest), \
                patch('backend.local_ai.chat',side_effect=choose):
            produce(SimpleNamespace(input=str(source),output=str(output),ollama_model='text',vision_model='vision'))
        manifest = json.loads(output.read_text(encoding='utf-8'))
        db.import_analysis(project,manifest,append=True,remap_composed_conflicts=True)
        metadata = db.get_episode(manifest['episodes'][0]['episode_id'])['metadata']
        decisions = {r['pattern']['pattern_id']:r for r in metadata['production_knowledge']}
        current_id, = decisions['p']['source_evidence_ids']
        self.assertNotEqual(current_id,'door')
        self.assertEqual(decisions['p']['source_events'],[{'event_id':current_id,'summary':'문 상태','source_ranges':[
            {'start_sec':700,'end_sec':705},{'start_sec':2,'end_sec':7}]}])
        self.assertEqual(decisions['p']['pattern']['evidence'],self.reference['evidence'])
        self.assertEqual((decisions['skipped']['action'],decisions['skipped']['source_events']),('SKIP',[]))

    def test_assembly_decides_from_selected_scenes_and_reuses_retrieval_on_resume(self):
        frames = [dict(frame,visible='관찰된 장면 '*20) for frame in self.frames]
        self.manifest['events'][0]['mentions'] = self.events[0]['mentions'][:2]
        self.manifest['candidates'][0]['event_ids'].append('other')
        checkpoint = self.root/'plan.json'
        limit = len(json.dumps({str(i):frames[i] for i in [0,1]},ensure_ascii=False))+4
        calls = []
        def choose(model,instruction,payload,**kwargs):
            if 'source_spans' in payload:
                self.assertNotIn('production_patterns',payload)
                self.assertNotIn('pattern_decisions',kwargs['schema']['properties']['videos']['items']['properties'])
                calls.append('packet')
                return {'videos':[{**self.draft,'cuts':[{'span_id':'0','role':'상태','connection':'비교'}]}]}
            self.assertEqual(payload['production_patterns'],[self.reference])
            calls.append('whole')
            return {'videos':[{**self.draft,'cuts':[{'proposal_id':'0','role':'상태','connection':'비교'}]}]}
        kwargs = {'production_patterns':[self.reference], 'input_characters':limit, 'checkpoint':checkpoint}
        with patch('backend.local_ai.chat',side_effect=choose), \
                patch('backend.local_ai.review_visual_draft',return_value={'decision':'APPROVE','reason':'근거 확인'}):
            result = plan_visual_candidates('text',frames,self.manifest,**kwargs)
        self.assertEqual(calls,['packet','packet','whole'])
        source, = result['episodes'][0]['metadata']['production_knowledge'][0]['source_events']
        self.assertEqual(source['source_ranges'],[{'start_sec':2,'end_sec':7}])
        with patch('backend.local_ai.chat',side_effect=AssertionError('이미 검토함')), \
                patch('backend.local_ai.retrieve_production_patterns',side_effect=AssertionError('이미 검색함')):
            again = plan_visual_candidates('text',frames,self.manifest,**kwargs)
        self.assertEqual(again['episodes'][0]['metadata'],result['episodes'][0]['metadata'])
        self.draft['pattern_decisions']['p']['source_evidence_ids'] = ['other']
        with patch('backend.local_ai.chat',side_effect=choose), self.assertRaisesRegex(ValueError,'콘텐츠를 벗어났'):
            plan_visual_candidates('text',frames,self.manifest,**{**kwargs,'checkpoint':None})
