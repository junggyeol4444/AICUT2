import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageOps
from backend.visual_alignment import sample_source, rank_source
from backend.style_worker import analyze, infer_production_principles
from backend.database import Database
from backend.environment import SettingsStore
from backend.edit_learning import EditLearningManager
from backend.editing_styles import list_styles
from backend.learning_provenance import confirmed_observation_context


def picture(inverted=False):
    image=Image.new('L',(32,18))
    image.putdata([(x*7+y*3)%256 for y in range(18) for x in range(32)])
    if inverted:image=ImageOps.invert(image)
    output=io.BytesIO();image.save(output,format='PNG');return output.getvalue()


class VisualAlignmentTest(unittest.TestCase):
    def test_nonlinear_frame_candidates_are_relative_and_preserve_ties(self):
        source={0:picture(),5:picture(True),10:picture()}
        index=sample_source(15,5,source.get)
        first=rank_source(index,picture(True),1)
        later=rank_source(index,picture(),1)
        self.assertEqual([item['source_time_sec'] for item in first],[5])
        self.assertEqual([item['source_time_sec'] for item in later],[0,10])
        self.assertTrue(all('score' in item for item in later))

    def test_empty_and_unreadable_sources_offer_no_candidates(self):
        index=sample_source(10,5,lambda _time:b'not an image')
        self.assertEqual(index['unusable'],2)
        self.assertEqual(rank_source(index,picture(),1),[])
        uniform=Image.new('L',(32,18),color=30);data=io.BytesIO();uniform.save(data,format='PNG')
        self.assertEqual(rank_source(sample_source(10,5,lambda _:data.getvalue()),picture(),1),[])

    def test_decoder_failure_stops_sampling_and_reports_the_actual_error(self):
        calls=[]
        def failing(time):
            calls.append(time)
            raise RuntimeError('FFmpeg 실행 오류')
        with self.assertRaisesRegex(RuntimeError,'FFmpeg 실행 오류'):
            sample_source(10,1,failing)
        self.assertEqual(calls,[0])

    def test_worker_compares_only_opted_in_and_stores_no_frame_media(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json';calls=[]
            settings={'source':'source','output':'output','source_duration_sec':15,'duration_sec':4,
                'ffmpeg':'ffmpeg','vision_model':'vision','interval_sec':2,'has_audio':False,
                'search_visual_alignment':True,'source_visual_interval_sec':5,'visual_candidates_per_frame':1}
            request.write_text(json.dumps(settings),encoding='utf-8')
            def read(_ffmpeg,path,time):
                calls.append((path,time))
                return ({0:picture(),5:picture(True),10:picture()}[time] if path=='source'
                        else {0:picture(True),2:picture()}[time])
            with patch('backend.style_worker.frame',side_effect=read), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.optional_production_principles',return_value=([],{'status':'completed'},None)):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            text=output.read_text(encoding='utf-8');result=json.loads(text)
            leads=[o for o in result['observations'] if o['kind']=='visual_alignment_candidate']
            self.assertEqual([(o['parameters']['output_time_sec'],o['parameters']['source_time_sec'])
                              for o in leads],[(0,5),(2,0),(2,10)])
            self.assertTrue(all(o['parameters']['status']=='unverified_candidate' and not o['reviewed'] for o in leads))
            self.assertNotIn('data:image',text)
            self.assertEqual(result['coverage']['visual_alignment_search']['sampled_source_frames'],3)
            calls.clear();settings['search_visual_alignment']=False
            request.write_text(json.dumps(settings),encoding='utf-8')
            with patch('backend.style_worker.frame',side_effect=read), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.optional_production_principles',return_value=([],{'status':'completed'},None)):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            self.assertFalse(any(path=='source' for path,_ in calls))

    def test_unverified_visual_lead_is_not_used_to_infer_production_intent(self):
        observation={'kind':'visual_alignment_candidate','start_sec':0,'end_sec':1,
                     'parameters':{'source_time_sec':10,'status':'unverified_candidate'}}
        with patch('backend.local_ai.chat') as model:
            self.assertEqual(infer_production_principles('model',[observation],[],[]),[])
        model.assert_not_called()

    def test_manager_preserves_user_selected_visual_search_options(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.mkv';output=root/'output.mp4'
            source.touch();output.touch()
            settings=SettingsStore(root/'settings.json')
            manager=EditLearningManager(Database(root/'db'),settings)
            options={'vision_model':'vision','interval_sec':1,'audio_interval_sec':1,
                     'search_visual_alignment':True,'source_visual_interval_sec':7.5,
                     'visual_candidates_per_frame':3}
            try:
                with patch.object(settings,'load',return_value={'stt_track_index':0}), \
                     patch('backend.edit_learning.stt_options',return_value={'stt_executable':['python']}), \
                     patch.object(manager.executor,'submit') as submit:
                    manager.start(str(source),str(output),options)
                    worker_options=submit.call_args.args[4]['style_analysis']
                    self.assertEqual(worker_options['source_visual_interval_sec'],7.5)
                    self.assertEqual(worker_options['visual_candidates_per_frame'],3)
                    with self.assertRaises(ValueError):
                        manager.start(str(source),str(output),{**options,'visual_candidates_per_frame':1.5})
            finally:manager.shutdown()

    def test_selected_lead_is_saved_without_promoting_it_to_confirmed_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db')
            manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            leads=[{'kind':'visual_alignment_candidate','start_sec':0,'end_sec':2,
                    'reviewed':False,'parameters':{'status':'unverified_candidate',
                    'output_time_sec':0,'source_time_sec':time,'rank':index+1,'similarity':.5}}
                   for index,time in enumerate((15,5))]
            try:
                with db.connect() as connection:
                    connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('job','source','output','REVIEW_PENDING',json.dumps({
                            'source_duration_sec':20,'matches':[],
                            'style_analysis':{'observations':leads}}),''))
                manager.approve('job',[],'참고',{'name':'내 편집법','category':'게임'},observation_indices=[1])
                example=db.reviewed_editing_examples(list_styles(db)[0])[0]
                self.assertEqual(len(example['style_observations']),1)
                observation=example['style_observations'][0]
                self.assertTrue(observation['reviewed'])
                self.assertEqual(observation['parameters']['source_time_sec'],5)
                self.assertEqual(observation['parameters']['output_time_sec'],0)
                self.assertEqual(observation['parameters']['status'],'unverified_candidate')
                self.assertIn('확인되지 않습니다',observation['parameters']['limitation'])
                altered={**observation,'parameters':{**observation['parameters'],'status':'confirmed'}}
                self.assertEqual(confirmed_observation_context(altered,[])['parameters']['status'],
                                 'unverified_candidate')
            finally:manager.shutdown()


if __name__=='__main__':unittest.main()
