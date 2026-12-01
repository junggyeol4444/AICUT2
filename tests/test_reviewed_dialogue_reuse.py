import copy
import json
from pathlib import Path
import tempfile
import unittest

from backend.database import Database
from backend.edit_learning import EditLearningManager, propose_alignment
from backend.editing_styles import list_styles
from backend.environment import SettingsStore
from backend.learning_provenance import confirmed_example_context


def speech(start, text='문을 열어!'):
    return {'start_sec':start, 'end_sec':start+2, 'text':text,
            'words':[{'word':'문을','start_sec':start,'end_sec':start+0.6},
                     {'word':'열어','start_sec':start+1,'end_sec':start+2}]}


class ReviewedDialogueReuseTest(unittest.TestCase):
    def setUp(self):
        self.matches = propose_alignment([speech(18)], [speech(2), speech(8,'문을 열어')])
        self.example = {'alignment_scope':'partial_matches','reviewed_matches':self.matches}

    def test_human_selection_survives_export_and_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root/'examples.db')
            manager = EditLearningManager(db,SettingsStore(root/'settings.json'))
            self.addCleanup(manager.shutdown)
            alternatives = propose_alignment([speech(18),speech(49)], [speech(2),speech(8),speech(25)])
            with db.connect() as connection:
                connection.execute('INSERT INTO edit_learning_jobs VALUES (?,?,?,?,?,?)',
                    ('job','source.mp4','edit.mp4','REVIEW_PENDING',json.dumps({
                        'source_duration_sec':60,'output_duration_sec':30,'matches':alternatives}),''))
            manager.approve('job',[0,2], '같은 대사가 반복되는 예시', {'name':'설명 편집','category':'해설'})
            style, = list_styles(db)
            project = db.create_project({'file_path':'another.mp4'})
            db.run_options(project['project_id'],{'editing_style_id':style['style_id']})
            example, = db.analysis_input(project['project_id'])['reviewed_editing_examples']
            reuse, = example['reviewed_dialogue_reuse']
            self.assertEqual((reuse['source_start_sec'],reuse['source_end_sec']), (18,20))
            self.assertEqual(reuse['output_occurrences'], [
                {'output_start_sec':2,'output_end_sec':4}, {'output_start_sec':8,'output_end_sec':10}])
            shared, = json.loads((root/'editing-styles.json').read_text(encoding='utf-8'))
            self.assertEqual(shared['reviewed_editing_examples'][0]['reviewed_dialogue_reuse'],[reuse])
            other = copy.deepcopy(shared)
            other['reviewed_editing_examples'][0]['reviewed_matches'].pop()
            self.assertNotIn('reviewed_dialogue_reuse',db.reviewed_editing_examples(other)[0])

    def test_overlaps_and_changed_or_missing_source_word_timing_do_not_prove_reuse(self):
        first, second = self.matches
        changed = copy.deepcopy(second)
        changed['word_alignment'][0]['source_end_sec'] += 0.2
        conflicts = [
            [first,changed],
            [first,dict(second,output_text='다른 말')],
            [first,dict(second,match_basis='speech_similarity')],
            [first,dict(second,word_alignment=[])],
            [first,dict(second,source_start_sec=0)],
            [first,dict(second,reviewed=False)],
            [first,dict(second,alternative_group=first['alternative_group'])],
            [first,second,dict(first)],
            [first,second,{'output_start_sec':3,'output_end_sec':5}],
        ]
        for matches in conflicts:
            with self.subTest(matches=matches):
                example = dict(self.example, reviewed_matches=matches, reviewed_dialogue_reuse=['stale'])
                self.assertNotIn('reviewed_dialogue_reuse',confirmed_example_context(example))
        for change in ({'human_reviewed':False},{'alignment_scope':'unknown'},{'reviewed_matches':None}):
            self.assertNotIn('reviewed_dialogue_reuse',confirmed_example_context({**self.example,**change}))
