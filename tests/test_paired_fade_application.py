import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.database import Database
from backend.edit_learning import EditLearningManager
from backend.editing_styles import list_styles
from backend.environment import SettingsStore
from backend.episode_edit_worker import edit_candidate
from backend.paired_fades import fade_observations
from backend.render import RenderPlan, build_filter_graph


class PairedFadeApplicationTest(unittest.TestCase):
    def setUp(self):
        self.match = {'source_start_sec':5, 'source_end_sec':6, 'source_text':'결과 발표',
                      'output_start_sec':0, 'output_end_sec':1, 'output_text':'결과 발표'}
        texture = np.array([[[180,150,120], [90,60,30]]], dtype=np.uint8)
        frames = [(i/4, (texture*(1-i/3)).round().astype(np.uint8)) for i in range(4)]
        source = [(5+t, texture) for t, _ in frames]
        self.observation, = fade_observations(self.match, 0, 1, frames, source)
        self.cuts = [{'source_start_sec':1, 'source_end_sec':1.5},
                     {'source_start_sec':2, 'source_end_sec':4, 'pacing_mode':'CUT'},
                     {'source_start_sec':0, 'source_end_sec':1}]
        self.rows = [{'start_sec':0, 'end_sec':1, 'text':'결과가 나왔습니다'},
                     {'start_sec':1, 'end_sec':1.5, 'text':'어떤 결과일까요'}]
        self.answer = {'music_ranges':[], 'zoom_cuts':[], 'fade_in_cuts':[], 'fade_out_cuts':[1],
                       'learning_decisions':{'0:0':{'action':'PLANNED', 'reason':'결과 발표를 마무리',
                                                   'effects':[{'kind':'fade_out_cuts', 'index':0}]}}}

    def approved_style(self, root):
        db = Database(root/'learning.db')
        manager = EditLearningManager(db, SettingsStore(root/'settings.json'))
        result = {'source_duration_sec':8, 'matches':[self.match],
                  'style_analysis':{'observations':[self.observation]}}
        try:
            with db.connect() as conn:
                conn.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                             ('pair','original','reference','REVIEW_PENDING',json.dumps(result),''))
            manager.approve('pair',[0],'결과를 알린 다음 장면을 닫는다.',
                            {'name':'에피소드 마무리','category':'방송'},observation_indices=[0])
        finally:
            manager.shutdown()
        style, = list_styles(db)
        project = db.create_project({'file_path':'other-broadcast.mp4'})
        db.run_options(project['project_id'],{'editing_style_id':style['style_id']})
        payload = db.analysis_input(project['project_id'])
        return payload['editing_style'], payload['reviewed_editing_examples']

    def plan(self, style, examples, answer=None, rows=None, rate=10):
        episode = {'metadata':{'editorial_review':{'decision':'APPROVE'}}, 'timeline':self.cuts}
        request = {'effects_only_episode':episode, 'transcript':self.rows if rows is None else rows,
                   'editing_style':style,'reviewed_editing_examples':examples,'frame_rate':rate}
        with patch('backend.local_ai.chat',return_value=answer or self.answer) as model:
            result = edit_candidate(request, 'local')
        self.assertEqual(result['decision'], 'EFFECTS_REPLANNED')
        self.assertEqual(result['episode']['timeline'], self.cuts)
        return result['episode']['metadata'], model

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is needed for pixel readback')
    def test_reviewed_style_drives_visible_fade_on_last_presented_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            style, examples = self.approved_style(Path(directory))
            meta, model = self.plan(style, examples)
        options = model.call_args.args[2]['available_settings']['learned_fades']['0:0']
        self.assertEqual(options, {'transition_type':'fade_out', 'duration_sec':.75, 'candidate_cuts':[1]})
        transitions = meta['style_edit_plan']['transitions']
        self.assertEqual(transitions, [{'cut_index':1, 'type':'fade_out', 'duration_sec':.75,
                                       'timing_basis':'paired_fade_samples'}])
        effect, = meta['learning_effect_application'][0]['effects']
        self.assertEqual((effect['placement'],effect['duration_sec']), (1,.75))
        graph, video, audio = build_filter_graph(RenderPlan('generated','memory',tuple(self.cuts),
            width=16,height=16,source_has_audio=False,frame_rate=10,transitions=tuple(transitions)))
        result = subprocess.run([shutil.which('ffmpeg'), '-v','error','-f','lavfi','-i',
            'color=white:size=16x16:rate=10:duration=1.5','-filter_complex',graph+';'+audio+'anullsink',
            '-map',video,'-pix_fmt','gray','-f','rawvideo','-'],capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr.decode('utf-8','replace'))
        heights = list(result.stdout[::16*16])
        self.assertEqual(len(heights), 15)
        self.assertEqual(heights[:7], [255]*7)
        self.assertEqual(heights[-1], 0)
        self.assertTrue(all(a>b for a,b in zip(heights[6:], heights[7:])), heights)

    def test_manual_setting_overrides_measurement_and_missing_context_disables_placement(self):
        with tempfile.TemporaryDirectory() as directory:
            style, examples = self.approved_style(Path(directory))
        for explicit in (0, None):
            configured = {**style,'render_settings':{'transition_sec':0}} if explicit == 0 else style
            meta, model = self.plan(configured, examples, rows=self.rows if explicit==0 else [])
            model.assert_not_called()
            self.assertEqual(meta['style_edit_plan']['transitions'], [])
        manual = {**style,'render_settings':{'transition_sec':.15}}
        decision = {**self.answer,'learning_decisions':{'0:0':{'action':'SKIP','reason':'직접 지정','effects':[]}}}
        meta, model = self.plan(manual, examples, decision)
        self.assertNotIn('learned_fades', model.call_args.args[2]['available_settings'])
        self.assertEqual(meta['style_edit_plan']['transitions'],
                         [{'cut_index':1,'type':'fade_out','duration_sec':.15}])

    def test_opposing_learned_fades_that_overlap_leave_the_shot_and_its_context_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            style, examples = self.approved_style(Path(directory))
        incoming = copy.deepcopy(examples[0]['style_observations'][0])
        params = incoming['parameters']
        params['transition_type'] = 'fade_in'
        for witness in params['frame_samples']:
            witness['gain'] = 1-witness['gain']
        examples[0]['style_observations'].append(incoming)
        answer = copy.deepcopy(self.answer)
        answer['fade_in_cuts'] = [1]
        answer['learning_decisions']['0:1'] = {'action':'PLANNED','reason':'결과 장면 진입',
                                               'effects':[{'kind':'fade_in_cuts','index':0}]}
        meta, _ = self.plan(style,examples,answer)
        self.assertEqual(meta['style_edit_plan']['transitions'], [])
        for item in meta['learning_effect_application']:
            self.assertEqual((item['action'], item['effects']), ('SKIP', []))
            self.assertIn('2번 컷', item['reason'])
