import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from backend.database import Database
from backend.edit_learning import EditLearningManager
from backend.editing_styles import list_styles
from backend.environment import SettingsStore
from backend.local_ai import apply_editing_style, has_monochrome_examples
from backend.render import RenderPlan, build_filter_graph
from backend.style_worker import analyze, infer_production_principles, sampled_monochrome_observation


def frame_bytes(image):
    data = io.BytesIO()
    image.save(data, format='PNG')
    return data.getvalue()


class SampledColorLearningTest(unittest.TestCase):
    def setUp(self):
        self.gray = Image.new('RGB', (2, 2), (40,40,40))
        self.gray.putpixel((0,0), (180,180,180))
        self.source = Image.new('RGB', (2, 2), (100,50,30))
        self.match = {'source_start_sec':5, 'source_end_sec':6,
                      'output_start_sec':0, 'output_end_sec':1,
                      'source_text':'결과가 나왔다', 'output_text':'결과가 나왔다'}

    def test_flat_already_gray_missing_or_colored_output_is_not_an_example(self):
        for output, source in [(Image.new('RGB',(2,2),'black'),frame_bytes(self.source)),
                               (self.gray,frame_bytes(self.gray)), (self.gray,None),
                               (self.source,frame_bytes(self.source))]:
            with self.subTest(source=bool(source)):
                self.assertIsNone(sampled_monochrome_observation(output,source,{},0))

    def test_sample_to_reviewed_style_to_specific_nonlinear_output_cut(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request, output = root/'request.json', root/'analysis.json'
            request.write_text(json.dumps({'duration_sec':1,'interval_sec':1,'has_audio':False,
                'ffmpeg':'ffmpeg','source':'a','output':'b','vision_model':'vision','matches':[self.match]}),
                encoding='utf-8')
            with patch('backend.style_worker.frame', side_effect=[frame_bytes(self.gray),frame_bytes(self.source)]), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=request,output=output))
            style_analysis=json.loads(output.read_text(encoding='utf-8'))
            observations=style_analysis['observations']
            index=next(i for i,o in enumerate(observations) if o['kind']=='color')
            measured=observations[index]
            self.assertEqual(measured['start_sec'],measured['end_sec'])
            self.assertEqual(measured['source_comparison']['source_time_sec'],5)

            db=Database(root/'db')
            manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            try:
                for job, reviewed in [('reviewed',[0]), ('observation-only',[])]:
                    with db.connect() as connection:
                        connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                            (job,'a','b','REVIEW_PENDING',json.dumps({'source_duration_sec':10,
                             'matches':[self.match],'style_analysis':style_analysis}), ''))
                    manager.approve(job,reviewed,'결과를 강조할 때 참고',{'name':job,'category':'게임'},
                                    observation_indices=[index])
            finally:
                manager.shutdown()
            styles={s['name']:s for s in list_styles(db)}
            unverified=styles['observation-only']
            self.assertFalse(has_monochrome_examples(unverified,db.reviewed_editing_examples(unverified)))
            style=styles['reviewed']
            examples=db.reviewed_editing_examples(style)
            self.assertTrue(has_monochrome_examples(style,examples))
            mismatched={**examples[0]['style_observations'][0],'sample_times_sec':[12]}
            self.assertFalse(has_monochrome_examples(style,[{'style_observations':[mismatched]}]))
            exported=json.loads((root/'editing-styles.json').read_text(encoding='utf-8'))
            imported=next(item for item in exported if item['name']=='reviewed')
            self.assertEqual(db.reviewed_editing_examples(imported),examples)

            timeline=[{'source_start_sec':50,'source_end_sec':51},
                      {'source_start_sec':6,'source_end_sec':7,'pacing_mode':'CUT'},
                      {'source_start_sec':2,'source_end_sec':4}]
            episode={'timeline':timeline,'metadata':{}}
            rows=[{'start_sec':2.2,'end_sec':3,'text':'우리가 해냈어'}]
            response={'monochrome_cuts':[1],'learning_decisions':{'0:0':{'action':'PLANNED',
                'reason':'성공을 돌아보는 발화를 강조', 'effects':[{'kind':'monochrome_cuts','index':0}]}}}
            with patch('backend.local_ai.chat',return_value=response) as chat:
                apply_editing_style('local',{'episodes':[episode]},rows,style,examples)
            self.assertEqual(chat.call_args.args[2]['available_settings']['monochrome_candidate_cuts'],[1])
            plan=episode['metadata']['style_edit_plan']
            graph,_,_=build_filter_graph(RenderPlan('source','out',tuple(timeline),
                monochrome_cuts=tuple(plan['monochrome_cuts'])))
            self.assertEqual(graph.count('hue=s=0'),1)
            self.assertIn('hue=s=0,setsar=1[v1]',graph)
            with patch('backend.local_ai.chat',return_value={**response,'monochrome_cuts':[0]}), \
                 self.assertRaisesRegex(ValueError,'새 컷의 대사'):
                apply_editing_style('local',{'episodes':[episode]},rows,style,examples)

    def test_point_context_does_not_collect_a_later_line_or_preceding_dialogue(self):
        observation={'kind':'color','start_sec':2,'end_sec':2}
        dialogue=[{'start_sec':1,'end_sec':2,'text':'전'}, {'start_sec':2,'end_sec':3,'text':'현재'},
                  {'start_sec':3,'end_sec':5,'text':'다음'}]
        principle={key:'설명' for key in ('title','situation','editing_choice','possible_purpose','when_not_to_apply')}
        with patch('backend.local_ai.chat',return_value={'principles':[
                {**principle,'observation_ids':[0],'limitations':[]}]}) as call:
            result=infer_production_principles('model',[observation],[],dialogue)
        self.assertEqual(call.call_args.args[2]['output_dialogue'],[dialogue[1]])
        self.assertEqual(result[0]['parameters']['output_dialogue'],[dialogue[1]])
