import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.database import Database
from backend.edit_learning import EditLearningManager, propose_alignment
from backend.editing_styles import list_styles
from backend.environment import SettingsStore
from backend.learning_provenance import confirmed_observation_context
from backend.style_worker import aligned_audio_range, audio_windows, matched_source_span


def word_pair(a, b, c, d):
    return {'output_start_sec': a, 'output_end_sec': b, 'source_start_sec': c, 'source_end_sec': d}


def utterance(words):
    return {'start_sec': words[0][1], 'end_sec': words[-1][2], 'track_index': 0,
            'speaker_tag': '화자', 'text': ' '.join(w for w,_,_ in words),
            'words': [{'word': w, 'start_sec': a, 'end_sec': b} for w,a,b in words]}


class WordAlignmentApplicationTest(unittest.TestCase):
    def test_repeated_subsequence_and_old_exact_sentence_stay_separate_choices(self):
        source = [utterance([('먼저',1,2),('복구',2,3),('성공',3,4),('다음',4,5)]),
                  {'start_sec':10,'end_sec':12,'text':'복구 성공'},
                  utterance([('복구',20,21),('성공',21,22)])]
        target = utterance([('복구',1,2),('성공',2,3)])
        matches = propose_alignment(source, [target])
        self.assertEqual([m['source_start_sec'] for m in matches], [2,10,20])
        self.assertEqual([m['alternative_count'] for m in matches], [3,3,3])
        self.assertTrue(all(m['source_text'] == '복구 성공' for m in matches))
        self.assertNotIn('word_alignment', matches[1])
        self.assertTrue(all(len(m['word_alignment'])==2 for m in [matches[0],matches[2]]))
        self.assertIsNone(aligned_audio_range(matches,1.5,2.5))

    def test_word_match_never_joins_a_gap_changed_speaker_or_other_track(self):
        first = utterance([('회선',1,2)])
        following = utterance([('복구',2,3)])
        for other in (utterance([('복구',30,31)]), dict(following,speaker_tag='다른 화자'),
                      dict(following,track_index=1), dict(following,text='누락된 단어 복구')):
            matches = propose_alignment([first,other],[utterance([('회선',10,11),('복구',11,12)])])
            self.assertFalse(any('word_alignment' in m for m in matches))

    def test_only_covered_words_supply_picture_and_audio_times(self):
        match = {**word_pair(0, 4, 10, 19), 'word_alignment': [
            word_pair(0, 1, 10, 12), word_pair(3, 4, 16, 19)]}
        self.assertEqual(matched_source_span(match, 3.5, 3.5), (17.5, 17.5))
        self.assertIsNone(matched_source_span(match, 1, 1))
        self.assertIsNone(matched_source_span(match, 4, 4))
        self.assertIsNone(aligned_audio_range([match], .5, 3.5))
        self.assertEqual(aligned_audio_range([match], 3, 3.5), (16, 17.5))
        overlapping = {**word_pair(3.25, 3.4, 40, 41)}
        self.assertIsNone(aligned_audio_range([match,overlapping], 3, 3.5))
        for malformed in ([], [word_pair(0,1,10,12),word_pair(.5,1,13,14)], [word_pair(0,1,9,12)]):
            self.assertIsNone(matched_source_span({**match, 'word_alignment':malformed}, .5, .5))

    def test_model_sound_windows_respect_each_words_timing(self):
        match = {**word_pair(0, 8, 0, 16), 'word_alignment': [
            word_pair(0, 4, 0, 3), word_pair(4, 8, 3, 16)]}
        windows = audio_windows(8, 8, [match], model_window_sec=4)
        self.assertEqual((windows[0][0], windows[-1][1]), (0,8))
        self.assertEqual([end for _,end in windows[:-1]], [start for start,_ in windows[1:]])
        for start, end in windows:
            a,b = aligned_audio_range([match], start, end)
            self.assertLessEqual(max(b-a,end-start), 4)

    def test_approval_counts_only_observed_source_speech_once(self):
        first = dict(utterance([('연결',10,11)]),end_sec=12)
        second = dict(utterance([('복구',13,14)]),start_sec=12)
        outputs = [utterance([('연결',t,t+1),('복구',t+1,t+2)]) for t in (0,5)]
        matches = propose_alignment([first,second],outputs)
        self.assertEqual(len(matches),2)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root/'db')
            manager = EditLearningManager(db,SettingsStore(root/'settings.json'))
            try:
                with db.connect() as connection:
                    connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',(
                        'job','source','edited','REVIEW_PENDING',json.dumps({
                            'matches':matches,'source_duration_sec':20,'output_duration_sec':10}),''))
                result = manager.approve('job',[0,1],'복구 대사를 두 번 사용했다')['selection_analysis']
                self.assertEqual(result['confirmed_source_duration_sec'],2)
                self.assertEqual(result['confirmed_source_coverage_ratio'],.1)
                self.assertEqual(result['selected_segments'],[{'start_sec':10,'end_sec':11},{'start_sec':13,'end_sec':14}])
                self.assertIn({'start_sec':11,'end_sec':13},result['unverified_source_segments'])
                self.assertEqual(result['removed_segments'],[])
            finally:
                manager.shutdown()

    def test_chosen_pair_supplies_word_timed_observation_to_next_project_and_editor(self):
        source = [utterance([('연결',10,11)]), utterance([('복구',11,16)])]
        edited = [utterance([('연결',2,3),('복구',3,4)])]
        match, = propose_alignment(source, edited)
        self.assertEqual(matched_source_span(match, 3.5, 3.5), (13.5,13.5))
        observation = {'kind':'framing','description':'복구 자막이 보이는 화면',
                       'source_comparison':{'status':'draft','match':match,'output_time_sec':3.5,'source_time_sec':13.5}}
        wrong = {**observation,'source_comparison':{**observation['source_comparison'],'source_time_sec':14.5}}
        self.assertEqual(confirmed_observation_context(wrong,[match])['source_comparison']['status'],'unreviewed_match')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root/'project.db')
            manager = EditLearningManager(db, SettingsStore(root/'settings.json'))
            try:
                with db.connect() as connection:
                    connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)', (
                        'job','source.mkv','edited.mp4','REVIEW_PENDING',json.dumps({
                            'source_duration_sec':20,'output_duration_sec':5,'matches':[match],
                            'style_analysis':{'observations':[observation]}}),''))
                project = db.create_project({'file_path':'new-broadcast.mkv'})['project_id']
                self.assertEqual(db.analysis_input(project)['reviewed_editing_examples'], [])
                manager.approve('job',[0],'복구를 설명하는 대사에서 화면을 보여 준다',
                                {'name':'상태 설명','category':'방송'},observation_indices=[0])
                style, = list_styles(db)
                db.run_options(project, {'editing_style_id':style['style_id']})
                example, = db.analysis_input(project)['reviewed_editing_examples']
                self.assertEqual(example['reviewed_matches'],[match])
                comparison = example['style_observations'][0]['source_comparison']
                self.assertEqual((comparison['status'],comparison['source_time_sec']),
                                 ('reviewed_match_estimated_time',13.5))
                shared, = json.loads((root/'editing-styles.json').read_text(encoding='utf-8'))
                self.assertEqual(shared['reviewed_editing_examples'], [example])
            finally:
                manager.shutdown()

    def test_local_and_youtube_jobs_offer_the_same_timed_source_candidates(self):
        source = [utterance([('첫',10,11)]),utterance([('설명',11,12)])]
        edited = [utterance([('첫',0,1),('설명',1,1.5)])]
        for youtube in (False, True):
            with self.subTest(youtube=youtube), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                paths = [root/'source.mkv', root/'edited.mp4']
                for path in paths:
                    path.write_bytes(b'test media identity')
                inputs = ['https://youtu.be/abcdefghijk','https://youtu.be/lmnopqrstuv'] if youtube else list(map(str,paths))
                db = Database(root/'project.db')
                manager = EditLearningManager(db, SettingsStore(root/'settings.json'))
                try:
                    with patch.object(manager.executor,'submit') as launch, \
                            patch('backend.edit_learning.stt_options',return_value={'stt_executable':['test-python']}), \
                            patch('backend.edit_learning.prepare_youtube',return_value=['test-downloader']), \
                            patch('backend.edit_learning.fetch_learning_media',side_effect=list(map(str,paths))) as fetch, \
                            patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=20,audio_tracks=1)), \
                            patch('backend.edit_learning.transcribe_learning_track',side_effect=[source,edited]):
                        manager.start(*inputs)
                        action, *args = launch.call_args.args
                        action(*args)
                    job, = manager.list()
                    self.assertEqual(job['status'],'REVIEW_PENDING',job['error'])
                    match, = job['result']['matches']
                    self.assertEqual(matched_source_span(match,1.25,1.25), (11.5,11.5))
                    self.assertEqual(fetch.call_count, 2 if youtube else 0)
                    self.assertEqual(db.list_source_output_pairs(), [])
                finally:
                    manager.shutdown()
