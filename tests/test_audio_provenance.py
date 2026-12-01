import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.audio_provenance import builtin_audio_settings
from backend.database import Database
from backend.media import source_file_identity
from backend.pipeline import PipelineManager, _broadcast_audio_model_identity, _verified_compose_audio


class AudioProvenanceTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'source.mkv';self.source.write_bytes(b'first video')
        model=self.root/'models'/'clap-htsat-unfused';model.mkdir(parents=True)
        (model/'config.json').write_text('{}',encoding='utf-8');(model/'model.safetensors').write_bytes(b'model')
        self.db=Database(self.root/'test.db')
        self.project=self.db.create_project({'file_path':str(self.source)})
        self.pid=self.project['project_id']
        self.db.set_media_info(self.pid,{'duration_sec':10,'width':100,'height':100,'audio_tracks':1})
        self.options={'preprocess':True,'audio_analysis':True,'broadcast_audio_analysis':True,
            'audio_window_sec':2.,'audio_analysis_chunk_sec':10.,
            'audio_executable':['python',str(Path.cwd()/'backend'/'broadcast_audio_worker.py'),
                '--model-directory',str(self.root/'models'),'--device','cpu']}
        self.observation={'kind':'AUDIO_TEXT_SIMILARITY','start_sec':1.,'end_sec':2.,
                          'track_index':0,'confidence':None,'payload':{'score_is_probability':False}}

    def save_verified(self):
        self.db.save_pipeline_step(self.pid,'AUDIO_ANALYSIS','COMPLETE',50,output={'observations':[self.observation]},input_hash='source-and-model')
        settings=builtin_audio_settings(self.options,_broadcast_audio_model_identity(self.options['audio_executable']))
        provenance={'source_identity':source_file_identity(self.source),'settings':settings,
                    'steps':{'AUDIO_ANALYSIS':'source-and-model'}}
        self.db.replace_observations(self.pid,'AUDIO',[self.observation],source_provenance=provenance)

    def selected(self, options=None):
        return _verified_compose_audio(self.db,self.db.get_project(self.pid),options or self.options,
                                       self.db.analysis_input(self.pid)['observations'])

    def test_matching_audio_is_reused_but_precision_audio_is_not(self):
        self.save_verified()
        self.db.replace_precision_observations(self.pid,[{'modality':'AUDIO','kind':'PRECISION_SIGNAL',
            'start_sec':3,'end_sec':4,'track_index':0,'payload':{'value':1}}])
        self.assertEqual([item['kind'] for item in self.selected()],['AUDIO_TEXT_SIMILARITY'])

    def test_changed_source_model_options_or_checkpoint_cannot_reuse_audio(self):
        self.save_verified()
        self.assertEqual(len(self.selected()),1)
        self.assertEqual(self.selected({**self.options,'audio_window_sec':3.}),[])
        self.assertEqual(self.selected({**self.options,'audio_analysis':False}),[])
        self.db.save_pipeline_step(self.pid,'AUDIO_ANALYSIS','FAILED',43,input_hash='source-and-model')
        self.assertEqual(self.selected(),[])
        self.db.save_pipeline_step(self.pid,'AUDIO_ANALYSIS','COMPLETE',50,input_hash='source-and-model')
        (self.root/'models'/'clap-htsat-unfused'/'model.safetensors').write_bytes(b'changed model')
        self.assertEqual(self.selected(),[])
        self.save_verified();self.source.write_bytes(b'changed video')
        self.assertEqual(self.selected(),[])

    def test_replacing_audio_without_provenance_keeps_rows_but_clears_link(self):
        self.save_verified();self.db.replace_observations(self.pid,'AUDIO',[self.observation])
        self.assertIsNone(self.db.audio_source_identity(self.pid))
        self.assertEqual(len(self.db.analysis_input(self.pid)['observations']),1)
        self.assertEqual(self.selected(),[])

    def test_changed_stored_audio_does_not_inherit_old_provenance(self):
        self.save_verified()
        with self.db.connect() as connection:
            connection.execute("UPDATE analysis_observations SET payload_json='{}' WHERE project_id=? AND modality='AUDIO'",
                               (self.pid,))
        self.assertEqual(self.selected(),[])
        self.assertEqual(len(self.db.analysis_input(self.pid)['observations']),1)

    def test_full_analysis_with_audio_disabled_does_not_reuse_old_audio(self):
        self.save_verified()
        manager=PipelineManager(self.db,probe=lambda _path:SimpleNamespace(to_dict=lambda:{
            'duration_sec':10,'width':100,'height':100,'audio_tracks':1}))
        try:
            manager._run(self.pid,{'audio_analysis':False},False,threading.Event())
            self.assertIsNone(self.db.audio_source_identity(self.pid))
            self.assertEqual([item['kind'] for item in self.db.analysis_input(self.pid)['observations']],
                             ['AUDIO_TEXT_SIMILARITY'])
            self.assertEqual(self.selected(),[])
        finally:manager.shutdown()

    def test_render_only_composition_receives_verified_audio(self):
        self.save_verified();captured=[]
        manager=PipelineManager(self.db,render_episode=lambda *_a:None,
            produce=lambda _command,data,*_args:captured.append(data) or {
                'manifest':{'events':[],'candidates':[],'episodes':[]}})
        try:
            options={**self.options,'render_only':True,'compose_longform':True,
                     'producer_executable':['python',str(Path.cwd()/'backend'/'local_ai.py')]}
            manager._run(self.pid,options,False,threading.Event())
            self.assertEqual([x['kind'] for x in captured[0]['audio_discovery_observations']],['AUDIO_TEXT_SIMILARITY'])
        finally:manager.shutdown()

    def test_render_only_composition_explains_when_saved_audio_cannot_be_verified(self):
        self.save_verified();self.source.write_bytes(b'changed source video');captured=[]
        manager=PipelineManager(self.db,render_episode=lambda *_a:None,
            produce=lambda _command,data,*_args:captured.append(data) or {
                'manifest':{'events':[],'candidates':[],'episodes':[]}})
        try:
            options={**self.options,'render_only':True,'compose_longform':True,
                     'producer_executable':['python',str(Path.cwd()/'backend'/'local_ai.py')]}
            manager._run(self.pid,options,False,threading.Event())
            self.assertEqual(captured[0]['audio_discovery_observations'],[])
            self.assertIn('확인할 수 없어',captured[0]['audio_discovery_exclusion_reason'])
            self.assertEqual(len(self.db.analysis_input(self.pid)['observations']),1)
        finally:manager.shutdown()

    def test_source_analysis_records_provenance_for_later_composition(self):
        def preprocess(plan):
            audio=Path(plan.output_directory)/'audio-track-00.wav'
            audio.parent.mkdir(parents=True,exist_ok=True);audio.write_bytes(b'extracted source audio')
            return {'artifacts':[{'kind':'audio','path':str(audio),'command':['ffmpeg']}]}
        manager=PipelineManager(self.db,preprocess=preprocess,
            probe=lambda _path:SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':100,
                                                               'height':100,'audio_tracks':1}))
        try:
            options={**self.options,'preprocess_audio_only':True,'output_directory':str(self.root/'work')}
            with patch.object(manager,'_analyze_audio_chunk',return_value={'observations':[self.observation]}):
                manager._run(self.pid,options,False,threading.Event())
            self.assertIsNotNone(self.db.audio_source_identity(self.pid))
            self.assertEqual(len(self.selected(options)),1)
        finally:manager.shutdown()

    def test_source_change_during_audio_analysis_preserves_old_observations(self):
        old={'kind':'OLD','start_sec':0.,'end_sec':1.,'track_index':0,'payload':{}}
        self.db.replace_observations(self.pid,'AUDIO',[old])
        def preprocess(plan):
            audio=Path(plan.output_directory)/'audio-track-00.wav'
            audio.parent.mkdir(parents=True,exist_ok=True);audio.write_bytes(b'extracted source audio')
            return {'artifacts':[{'kind':'audio','path':str(audio),'command':['ffmpeg']}]}
        def analyze(*_args):
            self.source.write_bytes(b'different source')
            return {'observations':[self.observation]}
        manager=PipelineManager(self.db,preprocess=preprocess,
            probe=lambda _path:SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':100,
                                                               'height':100,'audio_tracks':1}))
        try:
            options={**self.options,'preprocess_audio_only':True,'output_directory':str(self.root/'work')}
            with patch.object(manager,'_analyze_audio_chunk',side_effect=analyze):
                manager._run(self.pid,options,False,threading.Event())
            self.assertEqual(self.db.get_project(self.pid)['status'],'FAILED')
            self.assertEqual([o['kind'] for o in self.db.analysis_input(self.pid)['observations']],['OLD'])
            self.assertIsNone(self.db.audio_source_identity(self.pid))
        finally:manager.shutdown()

    def test_model_change_during_audio_analysis_preserves_old_observations(self):
        old={'kind':'OLD','start_sec':0.,'end_sec':1.,'track_index':0,'payload':{}}
        self.db.replace_observations(self.pid,'AUDIO',[old])
        def preprocess(plan):
            audio=Path(plan.output_directory)/'audio-track-00.wav'
            audio.parent.mkdir(parents=True,exist_ok=True);audio.write_bytes(b'extracted source audio')
            return {'artifacts':[{'kind':'audio','path':str(audio),'command':['ffmpeg']}]}
        def analyze(*_args):
            (self.root/'models'/'clap-htsat-unfused'/'model.safetensors').write_bytes(b'model changed')
            return {'observations':[self.observation]}
        manager=PipelineManager(self.db,preprocess=preprocess,
            probe=lambda _path:SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':100,
                                                               'height':100,'audio_tracks':1}))
        try:
            options={**self.options,'preprocess_audio_only':True,'output_directory':str(self.root/'work')}
            with patch.object(manager,'_analyze_audio_chunk',side_effect=analyze):
                manager._run(self.pid,options,False,threading.Event())
            self.assertEqual(self.db.get_project(self.pid)['status'],'FAILED')
            self.assertEqual([o['kind'] for o in self.db.analysis_input(self.pid)['observations']],['OLD'])
        finally:manager.shutdown()
