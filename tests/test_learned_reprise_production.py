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
from backend.local_ai import produce
from backend.producer import validate_analysis_manifest
from backend.render import RenderPlan, build_render_command
from backend.subtitles import build_output_cues


def line(text, start, end):
    return {'text':text, 'start_sec':start, 'end_sec':end, 'track_index':0, 'speaker_tag':'진행자',
            'confidence':None, 'words':[{'word':text, 'start_sec':start+.25, 'end_sec':end-.25}]}


class LearnedRepriseProductionTest(unittest.TestCase):
    opening = '회선이 끊겼어요'
    outcome = '예비 회선으로 복구했어요'
    example_line = '마지막 문제예요'

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Database(self.root/'production.db')
        learning = EditLearningManager(self.db,SettingsStore(self.root/'settings.json'))
        self.addCleanup(learning.shutdown)
        matches = propose_alignment([line(self.example_line,100,102)],
                                    [line(self.example_line,1,3),line(self.example_line,7,9)])
        with self.db.connect() as connection:
            connection.execute('INSERT INTO edit_learning_jobs VALUES (?,?,?,?,?,?)',
                               ('example','reference.mkv','reference-edit.mp4','REVIEW_PENDING',
                                json.dumps({'source_duration_sec':120,'output_duration_sec':12,'matches':matches}),''))
        learning.approve('example',[0,1],'뒤의 결과와 관련이 있을 때 앞의 발언을 다시 들려 준다',
                         {'name':'앞말 다시 듣기','category':'설명'})
        style, = list_styles(self.db)
        self.project = self.db.create_project({'file_path':'different-broadcast.mkv'})['project_id']
        self.db.run_options(self.project,{'editing_style_id':style['style_id']})
        self.db.replace_transcript(self.project,[line(self.opening,10,12),line(self.outcome,80,83)])

    def produce_edit(self, verdict='APPROVE', *, remove_original=False):
        data = self.db.analysis_input(self.project)
        reviewed, = data['reviewed_editing_examples']
        self.assertEqual(len(reviewed['reviewed_dialogue_reuse']),1)
        pair_id = reviewed['pair_id']
        source, result = self.root/'source.json', self.root/'result.json'
        data['project']['duration_sec'] = 100
        source.write_text(json.dumps(data),encoding='utf-8')
        role = {'role':'회선 상태를 설명한다','connection':'장애와 복구 상태를 비교한다'}
        phases = []
        def answer(model, instruction, payload, *, schema, **kwargs):
            if 'phase' in payload:
                phases.append(payload['phase'])
                if payload['phase'] == 'propose_dialogue_reuse':
                    return {'placements':[{'utterance_id':'u0','quote':self.opening,'after_chapter_id':'e1',
                                           'example_id':pair_id,**role}]}
                self.assertEqual(payload['phase'],'review_dialogue_reuse')
                return {'decision':verdict,'reason':'장애 때의 말과 복구 뒤의 말을 비교했다'}
            if 'stories' in schema['properties']:
                return {'stories':[{'summary':r['text'],'context':r['text'],'reason':'방송 상태',
                                    'independence_score':.7,'ranges':[{'first':r['id'],'last':r['id'],
                                    'reason':r['text']}]} for r in payload['transcript']]}
            if 'proposals' in payload:
                return {'videos':[{'summary':'방송 장애와 복구','context':'장애 이후 예비 회선으로 복구했다',
                                   'reason':'연결 상태를 비교','independence_score':.8,
                                   'chapters':[{'evidence_id':p['evidence_id'],**role} for p in payload['proposals']]}]}
            if 'chapter_claims' in payload:
                checks = {key:{'source_quote':c['source_summary'],'reason':'회선 상태 원문과 일치',
                               'role_grounded':True,'explanation_specific':True,
                               'relevance':'supported','connection':'supported'} for key,c in payload['chapter_claims'].items()}
                return {'chapter_checks':checks,'video_checks':{'0':{'grounded':True,
                        'reason':'상태를 설명하는 대사가 실제로 있다','unsupported_claim':''}}}
            if 'matches' in schema['properties']:
                return {'matches':[]}
            if 'proposed_decisions' in payload:
                return {'decision':'APPROVE','reason':'반복 위치를 검토했다'}
            if 'playback_occurrences' in payload:
                return {'decisions':[{'id':i,'action':'REMOVE' if remove_original and i=='0' else 'KEEP',
                                      'reason':'장애 발언을 비교한다'} for i in payload['repeated_occurrence_ids']]}
            if 'decisions' in schema['properties']:
                return {'decisions':[{'first':r['id'],'last':r['id'],'action':'KEEP','reason':'회선 상태'}
                                     for r in payload['transcript']]}
            if 'selected_dialogue' in payload:
                excerpt, = payload['selected_dialogue']
                return {'decision':'APPROVE','reason':'원본 대사를 유지','keep_cut_ids':[excerpt['cut']],
                        'anchor_cut_ids':[excerpt['cut']],'supported_summary':excerpt['text']}
            if 'retained_chapters' in payload:
                return {'decision':'APPROVE','reason':'회선 상태의 변화를 설명','title':'회선 복구',
                        'context':self.outcome,'chapters':{c['evidence_id']:role for c in payload['retained_chapters']}}
            self.fail(f'Unexpected request fields: {list(payload)}')
        with patch('backend.local_ai.get_local_model_digest',return_value=None), patch('backend.local_ai.chat',side_effect=answer):
            produce(SimpleNamespace(input=str(source),output=str(result),ollama_model='fixture',vision_model=None))
        self.assertEqual(phases,['propose_dialogue_reuse','review_dialogue_reuse'])
        manifest = validate_analysis_manifest(json.loads(result.read_text(encoding='utf-8')),100)
        episode, = manifest['episodes']
        self.db.import_analysis(self.project,manifest)
        review = self.db.get_episode(episode['episode_id'])['metadata']['learned_dialogue_reuse_review']
        self.assertEqual(review['decision'], 'SKIP' if remove_original else verdict)
        if review['decision'] == 'APPROVE':
            applied, = review['placements']
            self.assertEqual((applied['example_id'],applied['quote'],applied['after_chapter_id']),
                             (pair_id,self.opening,'e1'))
        else:
            self.assertFalse(review.get('placements'))
        timeline = self.db.get_timeline(episode['episode_id'])
        cues, duration = build_output_cues(timeline,self.db.analysis_input(self.project)['transcript'])
        command = build_render_command(RenderPlan(data['project']['file_path'], str(self.root/'output.mp4'), tuple(timeline)))
        seek_times = [float(command[i+1]) for i,arg in enumerate(command) if arg == '-ss']
        self.assertEqual(seek_times, [cut['source_start_sec'] for cut in timeline])
        return [(c['source_start_sec'],c['source_end_sec']) for c in timeline], cues, duration

    def test_reviewed_example_repeats_current_utterance_and_subtitle_in_playback_order(self):
        intervals, cues, duration = self.produce_edit()
        self.assertEqual(intervals,[(10,12),(80,83),(10,12)])
        self.assertEqual(duration,7)
        self.assertEqual([(c['text'],c['start_sec'],c['end_sec']) for c in cues],[
            (self.opening,.25,1.75),(self.outcome,2.25,4.75),(self.opening,5.25,6.75)])
        self.assertNotEqual(cues[0]['cut_id'],cues[-1]['cut_id'])

    def test_rejected_learned_placement_preserves_the_original_edit(self):
        intervals, cues, duration = self.produce_edit('REJECT')
        self.assertEqual((intervals,duration),([(10,12),(80,83)],5))
        self.assertEqual([c['text'] for c in cues],[self.opening,self.outcome])

    def test_later_editorial_review_cannot_remove_the_original_to_make_room_for_a_replay(self):
        intervals, cues, duration = self.produce_edit(remove_original=True)
        self.assertEqual((intervals,duration),([(10,12),(80,83)],5))
        self.assertEqual([c['text'] for c in cues],[self.opening,self.outcome])
