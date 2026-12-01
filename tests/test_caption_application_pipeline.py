import copy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.database import Database
from backend.pipeline import PipelineManager
from backend.subtitles import default_subtitle_style
from backend.subtitle_style_model import select_subtitle_observations


class CaptionApplicationPipelineTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = Database(self.root / 'db')
        self.project = self.db.create_project({'file_path': str(self.root / 'source.mkv')})['project_id']
        self.db.set_media_info(self.project, {'duration_sec':120, 'audio_tracks':1, 'frame_rate':30})
        self.db.replace_transcript(self.project, [
            {'start_sec':90.1, 'end_sec':91.3, 'track_index':0, 'speaker_tag':'A', 'text':'결말 먼저',
             'confidence':1, 'words':[{'word':'결말', 'start_sec':90.1, 'end_sec':90.4},
                                     {'word':'먼저', 'start_sec':90.7, 'end_sec':91.3}]},
            {'start_sec':2, 'end_sec':3, 'track_index':0, 'speaker_tag':'A', 'text':'시작',
             'confidence':1, 'words':[{'word':'시작', 'start_sec':2, 'end_sec':3}]}])
        self.db.import_analysis(self.project, {'episodes':[{'episode_id':'e', 'target_type':'LONG',
            'metadata':{'title':'이유를 되짚기', 'context':'결말에서 시작'},
            'timeline':[{'source_start_sec':90, 'source_end_sec':92, 'scene_role':'결말', 'pacing_mode':'KEEP'},
                        {'source_start_sec':2, 'source_end_sec':3, 'scene_role':'회상', 'pacing_mode':'KEEP'}]}]})
        self.references = [{'pair_id':'selected', 'instruction':'결말 강조',
            'style_observations':[{'kind':'subtitle', 'reviewed':True, 'description':'강조', 'parameters':{
                'text':'다른 영상의 자막', 'color':'#ff0000', 'glyph_height_ratio':0.08}},
                {'kind':'subtitle', 'reviewed':False, 'parameters':{'color':'#0000ff'}}]}]
        self.options = {'basic_subtitles':True, 'producer_executable':['worker', '--ollama-model', 'selected-model'],
                        '_run_editing_context':({'name':'선택한 편집법'}, self.references)}
        self.received = []

        def capture(plan, **kwargs):
            self.received.append(Path(plan.subtitle_path).read_text(encoding='utf-8-sig'))
            return {'output_path':str(self.root / 'e.mp4')}

        self.manager = PipelineManager(self.db, render_episode=capture)
        self.addCleanup(self.manager.shutdown)
        self.manager._retry_context.value = {}
        self.manager._hash_context.value = 'source'
        digest = patch('backend.pipeline.get_local_model_digest', return_value='fixed-digest')
        digest.start()
        self.addCleanup(digest.stop)
        # Exercise model selection, ASS writing, render input and database commits.
        # The separate process transport has its own cancellation/launch tests.
        worker = patch('backend.subtitle_style_worker.select_subtitle_observations_supervised',
                       side_effect=lambda runner, command, workspace, *args, **kwargs:
                           select_subtitle_observations(*args, **kwargs))
        worker.start()
        self.addCleanup(worker.stop)

    def run_project(self, options=None, *, resume=False):
        steps = {row['step']:row for row in self.db.pipeline_steps(self.project) if row['status'] == 'COMPLETE'}
        return self.manager._render_project(self.project, self.db.get_project(self.project),
            {'audio_tracks':1, 'frame_rate':30}, self.options if options is None else options,
            self.root, None, threading.Event(), resume, steps)

    def choose(self, model, instruction, payload, **kwargs):
        self.assertEqual(model, 'selected-model')
        self.assertEqual(len(payload['observations']), 1)
        observation = payload['observations'][0]
        self.assertEqual(observation['reference_caption'], '다른 영상의 자막')
        self.assertEqual(observation['reviewer_note'], '결말 강조')
        self.assertEqual([p['text'] for p in payload['phrases']], ['결말 먼저', '시작'])
        self.assertEqual([p['scene_role'] for p in payload['phrases']], ['결말', '회상'])
        self.assertEqual(payload['phrases'][0]['topic'], '이유를 되짚기')
        self.assertEqual(payload['phrases'][0]['source_start_sec'], 90.1)
        return {'choices':[{'phrase_id':p['phrase_id'],
                'observation_id':observation['id'] if p['scene_role'] == '결말' else None,
                'reason':'결말 강조' if p['scene_role'] == '결말' else '일반 대사'}
                for p in payload['phrases']]}

    def application(self):
        return self.db.get_episode('e')['metadata']['subtitle_learning_application']

    def test_selected_profile_styles_the_actual_render_input_and_keeps_word_times(self):
        with patch('backend.subtitle_style_model.chat', side_effect=self.choose) as chat:
            self.run_project()
            self.assertEqual(chat.call_count, 1)
        base = (self.root / 'subtitles' / 'e.ass').read_text(encoding='utf-8-sig')
        def lines(ass):
            return [line.split(',', 9) for line in ass.splitlines() if line.startswith('Dialogue:')]
        plain, styled = lines(base), lines(self.received[-1])
        self.assertEqual([row[3] for row in styled], ['Learned1', 'Learned1', 'Default'])
        self.assertEqual([row[1:3] for row in styled], [row[1:3] for row in plain])
        self.assertEqual([row[-1] for row in styled], [row[-1] for row in plain])
        self.assertNotIn('다른 영상의 자막', self.received[-1])
        application = self.application()
        self.assertEqual((application['status'], application['applied_phrase_count'], application['phrase_count']),
                         ('rendered_with_observations', 1, 2))
        self.assertEqual(application['eligible_observations'], 1)
        review_id = application['review_id']
        page = self.db.caption_review_page('e', review_id, limit=1)
        self.assertEqual((page['total'], page['next_offset']), (2, 1))
        first = page['items'][0]
        self.assertEqual((first['text'], first['reason'], first['applied']), ('결말 먼저', '결말 강조', True))
        self.assertEqual(first['reference_caption'], '다른 영상의 자막')
        self.assertAlmostEqual(first['start_sec'], 0.1)
        next_page = self.db.caption_review_page('e', review_id, offset=page['next_offset'], limit=1)
        self.assertIsNone(next_page['next_offset'])
        self.assertEqual(next_page['items'][0]['text'], '시작')
        self.assertFalse(next_page['items'][0]['applied'])
        self.db.set_render_status('e', 'RENDERING')
        with self.assertRaises(ValueError):
            self.db.caption_review_page('e', review_id)
        self.db.complete_episode_render('e', 'plain.mp4', {'subtitle_source':'none'}, style_plan_applied=False)
        self.assertNotIn('subtitle_learning_application', self.db.get_episode('e')['metadata'])
        with self.assertRaises(ValueError):
            self.db.caption_review_page('e', review_id)

    def test_fallback_retries_model_without_repeating_speech_and_updates_render_input(self):
        with patch.object(self.manager, '_generate_subtitles', wraps=self.manager._generate_subtitles) as generate:
            with patch('backend.subtitle_style_model.chat', side_effect=ConnectionError('로컬 연결 실패')):
                self.run_project()
            self.assertEqual(self.application()['fallback_phrase_count'], 2)
            self.assertIn('로컬 연결 실패', self.application()['selection_error'])
            self.assertNotIn('Style: Learned', self.received[-1])
            with patch('backend.subtitle_style_model.chat', side_effect=self.choose) as chat:
                self.run_project(resume=True)
                self.assertEqual(chat.call_count, 1)
                self.assertIn('Style: Learned', self.received[-1])
                # Same selection + unchanged aligned cues can resume without model work.
                self.run_project(resume=True)
                self.assertEqual(chat.call_count, 1)
                # A reference edited in place must invalidate styling only.
                self.references[0]['style_observations'][0]['parameters']['color'] = '#00ff00'
                self.run_project(resume=True)
                self.assertEqual(chat.call_count, 2)
                self.assertIn('&H0000ff00', self.received[-1])
            self.assertEqual(generate.call_count, 1)

    def test_snapshot_external_and_explicit_options(self):
        episode = self.db.get_episode('e')
        self.db.update_episode_metadata('e', {**episode['metadata'], 'version_origin':{
            'style':{'name':'고정 버전'}, 'examples':copy.deepcopy(self.references)}})
        self.references[0]['style_observations'][0]['parameters']['text'] = '다른 편집법'
        with patch('backend.subtitle_style_model.chat', side_effect=self.choose) as chat:
            self.run_project()
            self.assertEqual(chat.call_count, 1)
            self.assertIn('Style: Learned', self.received[-1])
            self.run_project({**self.options, 'subtitle_styles':{'e':{
                **default_subtitle_style(), 'font_name':'User Font', 'font_size':42}}})
            self.assertIn('Style: Default,User Font', self.received[-1])
            self.assertNotIn('Style: Learned', self.received[-1])
            external = self.root / 'user.ass'
            external.write_text('사용자 자막', encoding='utf-8')
            self.run_project({**self.options, 'subtitle_paths':{'e':str(external)}})
            self.assertEqual(self.received[-1], '사용자 자막')
            self.assertEqual(self.application()['status'], 'external_subtitles')
            self.assertEqual(chat.call_count, 1)


if __name__ == '__main__':
    unittest.main()
