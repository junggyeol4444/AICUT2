import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.environment import SettingsStore, DEFAULTS, find_tool, stt_options, broadcast_audio_options, probe, merge_run_options, subtitle_alignment_options
from backend.understanding import PreprocessPlan, build_preprocess_commands


class EnvironmentTest(unittest.TestCase):
    def test_broadcast_audio_is_opt_in_and_respects_model_download_choice(self):
        with tempfile.TemporaryDirectory() as directory:
            settings={**DEFAULTS,'model_download_directory':directory,'python_executable':'python-test','chunk_sec':75}
            self.assertEqual(broadcast_audio_options(settings,{}),{})
            options=broadcast_audio_options(settings,{'broadcast_audio_analysis':True,
                'broadcast_audio_window_sec':5,'broadcast_audio_download':False})
            self.assertTrue(options['audio_analysis'])
            self.assertEqual(options['audio_analysis_chunk_sec'],75)
            self.assertIn(directory,options['audio_executable'])
            self.assertNotIn('--allow-download',options['audio_executable'])
            options=broadcast_audio_options(settings,{'broadcast_audio_analysis':True,
                'broadcast_audio_window_sec':5,'broadcast_audio_download':True,
                'broadcast_audio_labels':['비 오는 소리','반응']})
            self.assertIn('--allow-download',options['audio_executable'])
            self.assertEqual(options['audio_executable'].count('--label'),2)
            self.assertIn('비 오는 소리',options['audio_executable'])
            with self.assertRaises(ValueError):
                broadcast_audio_options(settings,{'broadcast_audio_analysis':True,'broadcast_audio_window_sec':5,
                                                  'broadcast_audio_labels':['반응',' 반응 ']})
            for invalid in (0,-1,float('nan'),True,'5'):
                with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                    broadcast_audio_options(settings,{'broadcast_audio_analysis':True,
                        'broadcast_audio_window_sec':invalid})

    def test_broadcast_audio_resume_keeps_checkpoint_worker_identity(self):
        from backend.worker_paths import current_worker_command
        previous=['python','C:/Temp/_MEIold/backend/broadcast_audio_worker.py','--model-directory','E:/models']
        current=['python','C:/Temp/_MEInew/backend/broadcast_audio_worker.py','--model-directory','E:/models']
        merged=merge_run_options({'audio_executable':previous},{'audio_executable':current},{})
        self.assertEqual(merged['audio_executable'],previous)
        self.assertEqual(Path(current_worker_command(previous)[1]).name,'broadcast_audio_worker.py')
        disabled=merge_run_options({'audio_executable':previous,'audio_analysis':True,
            'broadcast_audio_analysis':True},{},{'broadcast_audio_analysis':False})
        self.assertFalse(disabled['audio_analysis'])
        self.assertNotIn('audio_executable',disabled)
        custom=merge_run_options({'audio_executable':['custom'],'audio_analysis':True},{},
                                 {'broadcast_audio_analysis':False})
        self.assertEqual(custom['audio_executable'],['custom'])
        self.assertTrue(custom['audio_analysis'])

    def test_disabling_speech_does_not_disable_selected_visual_models(self):
        options=stt_options({**DEFAULTS,'stt_enabled':False,'python_executable':'python-test',
            'ollama_model':'text','vision_model':'vision','stt_backend':'faster-whisper',
            'local_model_path':'missing-speech-model'},'unused')
        self.assertEqual(options['stt_executable'],[])
        self.assertNotIn('subtitle_alignment',options)
        self.assertIn('vision',options['vision_executable'])
        self.assertIn('text',options['producer_executable'])
        merged=merge_run_options({'stt_executable':['old-stt'],'subtitle_alignment':{'model_path':'old'}},options,{})
        self.assertEqual(merged['stt_executable'],[])
        self.assertNotIn('subtitle_alignment',merged)

    def test_new_library_selection_does_not_inherit_saved_editor_snapshot(self):
        saved={'editing_style_snapshot':{'name':'이전'},'editing_style_id':'old'}
        for selected in ('new',None):
            options=merge_run_options(saved,{}, {'editing_style_id':selected},render_only=True)
            self.assertNotIn('editing_style_snapshot',options)
            self.assertEqual(options['editing_style_id'],selected)
        self.assertEqual(merge_run_options(saved,{}, {},render_only=True)['editing_style_snapshot'],saved['editing_style_snapshot'])

    def test_new_style_replaces_only_stale_global_subtitle_override(self):
        old={'font_name':'old'}; explicit={'font_name':'new'}
        per_episode={'episode-a':{'font_name':'episode-specific'}}
        saved={'editing_style_id':'old','subtitle_style':old,'subtitle_styles':per_episode}
        for request in ({},{'editing_style_id':'old'}):
            merged=merge_run_options(saved,{},request,render_only=True)
            self.assertEqual(merged['subtitle_style'],old)
            self.assertEqual(merged['subtitle_styles'],per_episode)
        changed=merge_run_options(saved,{}, {'editing_style_id':'new'},render_only=True)
        self.assertNotIn('subtitle_style',changed)
        self.assertEqual(changed['subtitle_styles'],per_episode)
        ui_change=merge_run_options(saved,{}, {'editing_style_id':'new','editing_style_snapshot':None},render_only=True)
        self.assertNotIn('subtitle_style',ui_change)
        self.assertIsNone(ui_change['editing_style_snapshot'])
        for selected in ('new',None):
            merged=merge_run_options(saved,{}, {'editing_style_id':selected,'subtitle_style':explicit},render_only=True)
            self.assertEqual(merged['subtitle_style'],explicit)
            self.assertEqual(merged['subtitle_styles'],per_episode)

    def test_changed_style_clears_persisted_override_across_submit_and_run(self):
        from backend.database import Database
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mkv'})['project_id']
            per_episode={'episode-a':{'font_name':'episode-specific'}}
            saved=db.run_options(project,{'editing_style_id':'old',
                'subtitle_style':{'font_name':'old'},'subtitle_styles':per_episode})
            submitted=merge_run_options(saved,{}, {'editing_style_id':'new'},render_only=True)
            after_submit=db.run_options(project,submitted)
            after_run=db.run_options(project,submitted)
            self.assertNotIn('subtitle_style',after_submit)
            self.assertNotIn('subtitle_style',after_run)
            self.assertEqual(after_run['subtitle_styles'],per_episode)
            same=db.run_options(project,{'editing_style_id':'new','subtitle_style':{'font_name':'manual'}})
            resumed=merge_run_options(same,{}, {'editing_style_id':'new'},render_only=True)
            self.assertEqual(resumed['subtitle_style'],{'font_name':'manual'})

    def test_new_style_subtitle_reaches_run_after_old_override_is_removed(self):
        from backend.database import Database
        from backend.pipeline import PipelineManager
        from backend.subtitles import default_subtitle_style
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mkv'})['project_id']
            db.set_media_info(project,{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':1})
            old={'font_name':'old'}
            selected={**default_subtitle_style(),'font_name':'new'}
            specific={**default_subtitle_style(),'font_name':'specific'}
            db.import_analysis(project,{'episodes':[
                {'episode_id':episode,'target_type':'LONG','timeline':[
                    {'source_start_sec':1,'source_end_sec':2,'scene_role':'내용','pacing_mode':'KEEP'}]}
                for episode in ('episode','second')]})
            db.replace_transcript(project,[{'start_sec':1,'end_sec':2,'track_index':0,'speaker_tag':'A',
                'text':'대사','confidence':1,'words':[{'word':'대사','start_sec':1,'end_sec':2}]}])
            saved=db.run_options(project,{'editing_style_id':'old','subtitle_style':old,
                'subtitle_styles':{'episode':specific}})
            options=merge_run_options(saved,{}, {'editing_style_id':'new',
                'analysis_workspace_directory':directory,'render_output_directory':directory},render_only=True)
            db.run_options(project,options)  # accepted submission
            files={}
            def read_subtitles(plan, **kwargs):
                files[Path(plan.output_path).stem]=Path(plan.subtitle_path).read_text(encoding='utf-8-sig')
                return {'output_path':plan.output_path}
            manager=PipelineManager(db,render_episode=read_subtitles)
            try:
                with patch('backend.editing_styles.selected_style',return_value={'subtitle_style':selected}), \
                     patch.object(db,'reviewed_editing_examples',return_value=[]):
                    self.assertFalse(manager.run_sync(project,options=options)['failed'])
                self.assertIn('Style: Default,specific,',files['episode'])
                self.assertIn('Style: Default,new,',files['second'])
            finally:
                manager.shutdown()

    def test_both_speech_backends_forward_selected_track_planning_and_alignment(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'model.bin').write_bytes(b'fixture')
            outputs=[]
            for backend in ('whisperx','faster-whisper'):
                settings={**DEFAULTS,'stt_enabled':True,'python_executable':'python-test',
                    'stt_backend':backend,'local_model_path':directory,'stt_track_index':2,
                    'ollama_model':'chosen','vision_model':'vision','subtitle_alignment_model':'alignment'}
                options=stt_options(settings,directory)
                self.assertEqual(options['stt_track_index'],2)
                self.assertEqual(options['subtitle_alignment']['track_index'],2)
                self.assertIn('chosen',options['producer_executable'])
                self.assertIn('vision',options['producer_executable'])
                self.assertTrue(options['vision_analysis'])
                self.assertIn('vision',options['vision_executable'])
                self.assertIn('understand',options['understanding_executable'])
                self.assertEqual(options['understanding_executable'][-1],'chosen')
                outputs.append(options)
            self.assertEqual(outputs[0]['producer_executable'],outputs[1]['producer_executable'])

    def test_unselecting_vision_model_removes_only_builtin_vision_worker(self):
        saved={'vision_executable':['python','C:/Temp/_MEIold/backend/local_ai.py','vision'],
               'vision_analysis':True}
        result=merge_run_options(saved,{}, {})
        self.assertNotIn('vision_executable',result)
        self.assertFalse(result['vision_analysis'])
        custom={'vision_executable':['custom-vision'],'vision_analysis':True}
        self.assertEqual(merge_run_options(custom,{}, {})['vision_executable'],['custom-vision'])

    def test_single_render_selection_does_not_leak_into_next_request(self):
        saved = {'render_episode_ids': ['old']}
        self.assertNotIn('render_episode_ids', merge_run_options(saved, {}, {}, render_only=True))
        self.assertNotIn('render_episode_ids', merge_run_options(saved, {}, {}))
        self.assertEqual(merge_run_options(saved, {}, {'render_episode_ids': ['new']}, render_only=True)['render_episode_ids'], ['new'])

    def test_latest_settings_apply_while_worker_extraction_path_stays_checkpoint_stable(self):
        old = ['python', 'C:/Temp/_MEIold/backend/local_ai.py', 'produce', '--ollama-model', 'old']
        new = ['python', 'C:/Temp/_MEInew/backend/local_ai.py', 'produce', '--ollama-model', 'new', '--vision-model', 'vision']
        merged = merge_run_options({'producer_executable': old, 'render_output_directory': 'chosen'},
                                   {'producer_executable': new}, {})
        self.assertEqual(merged['producer_executable'][1], old[1])
        self.assertIn('new', merged['producer_executable'])
        self.assertIn('--vision-model', merged['producer_executable'])
        self.assertEqual(merged['render_output_directory'], 'chosen')

    def test_analysis_workspace_survives_render_and_resume_without_changing_output(self):
        saved={'analysis_workspace_directory':'chosen-work','render_output_directory':'chosen-videos'}
        for render_only in (False,True):
            with self.subTest(render_only=render_only):
                result=merge_run_options(saved,{}, {},render_only=render_only)
                self.assertEqual(result['analysis_workspace_directory'],'chosen-work')
                self.assertEqual(result['render_output_directory'],'chosen-videos')

    def test_render_only_applies_or_disables_current_alignment(self):
        old = {'subtitle_alignment': {'model_path': 'old'}, 'stt_executable': ['old-stt']}
        current = {'subtitle_alignment': {'model_path': 'new'}, 'stt_executable': ['new-stt'],
                   'producer_executable':['python','--ollama-model','current-model'],
                   'stt_track_index':2,'language':'ko'}
        result = merge_run_options(old, current, {}, render_only=True)
        self.assertEqual(result['subtitle_alignment']['model_path'], 'new')
        self.assertEqual(result['stt_executable'], ['new-stt'])
        self.assertEqual(result['producer_executable'],current['producer_executable'])
        self.assertEqual(result['stt_track_index'],2)
        self.assertEqual(result['language'],'ko')
        self.assertTrue(result['render'])
        self.assertNotIn('subtitle_alignment', merge_run_options(old, {}, {}, render_only=True))
        alignment = subtitle_alignment_options({**DEFAULTS, 'subtitle_alignment_model': 'selected', 'python_executable': 'python', 'device': 'cuda'})
        self.assertEqual(alignment['device'], 'auto')

    def test_probe_does_not_inherit_sidecar_shutdown_pipe(self):
        with patch('backend.environment.subprocess.run', return_value=subprocess.CompletedProcess(['python'], 0, 'ready\n', '')) as run:
            self.assertEqual(probe(['python']), {'ok': True, 'detail': 'ready'})
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['timeout'], 10)

    def test_settings_are_atomic_and_persistent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '설정.json'
            store = SettingsStore(path)
            self.assertFalse(store.load()['stt_enabled'])
            store.save({**DEFAULTS, 'language': '', 'model': 'base'})
            self.assertEqual(SettingsStore(path).load()['model'], 'base')
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_invalid_settings_do_not_overwrite_saved_values(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            store.save(DEFAULTS)
            for payload in [{'chunk_sec': float('nan')}, {'device': 'remote'}, {'batch_size': True}, {'stt_enabled': 'false'}, {'unknown': 1}]:
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    store.save(payload)
            self.assertEqual(store.load(), DEFAULTS)

    def test_cpu_command_and_audio_only_preprocessing(self):
        value = {**DEFAULTS, 'stt_enabled': True, 'python_executable': 'python-test'}
        options = stt_options(value, '/models')
        command = options['stt_executable']
        self.assertEqual(command[command.index('--compute_type') + 1], 'int8')
        self.assertEqual(command[command.index('--model_cache_only') + 1], 'True')
        self.assertTrue(options['preprocess_audio_only'])
        plan = PreprocessPlan('source.mkv', '/tmp/aicut', 2, None, extract_frames=False)
        commands = build_preprocess_commands(plan)
        self.assertNotIn('frames', commands)
        self.assertEqual(len(commands['audio']), 2)

    def test_configured_missing_tool_does_not_fall_back_to_different_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            store.save({**DEFAULTS, 'ffmpeg_directory': directory})
            with patch('backend.environment.settings_path', return_value=store.path):
                self.assertIsNone(find_tool('ffmpeg'))
