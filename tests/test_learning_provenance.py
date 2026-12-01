import unittest
import copy
import json
import tempfile
from pathlib import Path

from backend.learning_provenance import confirmed_observation_context, reviewed_fade_measurement


class LearningProvenanceTest(unittest.TestCase):
    def test_paired_fade_requires_reviewed_continuous_correspondence_through_export(self):
        from backend.database import Database
        from backend.edit_learning import EditLearningManager
        from backend.environment import SettingsStore

        match = {'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1,
                 'source_text':'결말', 'output_text':'결말'}
        times = [.25, .375, .5]
        observation = {'kind':'transition','basis':'paired_fade_samples','reviewed':False,
            'start_sec':.25,'end_sec':.5,'sample_times_sec':times,
            'source_comparison':{'status':'draft','match':match,'output_time_sec':.25,
                'source_time_sec':4.5,'source_start_sec':4.5,'source_end_sec':5},
            'parameters':{'transition_type':'fade_out','duration_sec':.25,
                'frame_samples':[{'output_time_sec':t,'mapped_source_time_sec':4+2*t,
                    'source_time_sec':4+2*t-.01,'source_frame_end_sec':4+2*t+.02,
                    'gain':g} for t,g in zip(times, [1,.5,0])]}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root/'db')
            manager = EditLearningManager(db, SettingsStore(root/'settings.json'))
            try:
                result = {'matches':[match],'style_analysis':{'observations':[observation]},
                          'source_duration_sec':10, 'output_duration_sec':2}
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                              ('j','source','output','REVIEW_PENDING',json.dumps(result),''))
                style = {'name':'채널 편집법','category':'방송'}
                with self.assertRaisesRegex(ValueError, '대사 구간도 선택'):
                    manager.approve('j', [], '장면을 마무리할 때', style, [0])
                self.assertEqual(manager.list()[0]['status'], 'REVIEW_PENDING')
                manager.approve('j', [0], '장면을 마무리할 때', style, [0])
            finally:
                manager.shutdown()
            imported, = json.loads((root/'editing-styles.json').read_text(encoding='utf8'))
            example, = db.reviewed_editing_examples(imported)
            accepted, = example['style_observations']
            self.assertEqual(reviewed_fade_measurement(accepted, example['reviewed_matches']),
                             {'transition_type':'fade_out','duration_sec':.25})
            for change in ('changed-match','last-frame-overlap','stale-frame','wrong-direction','rejected'):
                current = copy.deepcopy(imported)
                sample, = current['reviewed_editing_examples']
                obs, = sample['style_observations']
                if change=='changed-match':sample['reviewed_matches'][0]['source_end_sec'] = 8
                elif change=='last-frame-overlap':
                    sample['reviewed_matches'].append({**match, 'output_start_sec':.5, 'source_start_sec':5})
                elif change=='stale-frame':
                    obs['parameters']['frame_samples'][1]['source_time_sec'] = 4.48
                elif change=='wrong-direction':obs['parameters']['transition_type'] = 'fade_in'
                else:obs['reviewed'] = False
                reloaded, = db.reviewed_editing_examples(current)
                self.assertIsNone(reviewed_fade_measurement(reloaded['style_observations'][0],
                                                           reloaded['reviewed_matches']), change)

    def test_selected_visual_correspondence_requires_consistent_unique_timestamp(self):
        match={'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1}
        comparison={'status':'draft','match':match,'output_time_sec':.25,'source_time_sec':4.5}
        observation={'kind':'framing','source_comparison':comparison}
        for update in ({'source_time_sec':5.5},{'output_time_sec':1,'source_time_sec':6},
                       {'output_time_sec':float('nan')}):
            value={**observation,'source_comparison':{**comparison,**update}}
            result=confirmed_observation_context(value,[match])['source_comparison']
            self.assertEqual(result['status'],'unreviewed_match')
            self.assertNotIn('source_time_sec',result)
        overlap={'source_start_sec':20,'source_end_sec':22,'output_start_sec':.2,'output_end_sec':.8}
        self.assertEqual(confirmed_observation_context(observation,[match,overlap])['source_comparison']['status'],
                         'unreviewed_match')
        self.assertEqual(observation['source_comparison'],comparison)

    def test_legacy_unlabelled_source_data_is_also_checked(self):
        match={'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1}
        visual={'kind':'framing','source_comparison':{'match':match,'output_time_sec':.25,'source_time_sec':5}}
        checked=confirmed_observation_context(visual,[match])['source_comparison']
        self.assertEqual(checked['status'],'unreviewed_match')
        self.assertNotIn('source_time_sec',checked)
        audio={'kind':'audio','start_sec':0,'end_sec':1,'parameters':{'source_comparison':{
            'source_start_sec':10,'source_end_sec':12,'source_rms_dbfs':-10}}}
        checked=confirmed_observation_context(audio,[match])['parameters']['source_comparison']
        self.assertEqual(checked['status'],'unreviewed_match')
        self.assertNotIn('source_rms_dbfs',checked)

    def test_selected_audio_comparison_requires_consistent_unambiguous_source_span(self):
        match={'source_start_sec':10,'source_end_sec':14,'output_start_sec':0,'output_end_sec':4}
        source={'status':'draft','match':match,'source_start_sec':11,'source_end_sec':13,'source_rms_dbfs':-20}
        observation={'kind':'audio','start_sec':1,'end_sec':3,'parameters':{'source_comparison':source}}
        invalid={**observation,'parameters':{'source_comparison':{**source,'source_end_sec':14}}}
        result=confirmed_observation_context(invalid,[match])['parameters']['source_comparison']
        self.assertEqual(result['status'],'unreviewed_match')
        self.assertNotIn('source_rms_dbfs',result)
        overlap={'source_start_sec':20,'source_end_sec':21,'output_start_sec':2.5,'output_end_sec':3.5}
        result=confirmed_observation_context(observation,[match,overlap])['parameters']['source_comparison']
        self.assertEqual(result['status'],'unreviewed_match')
        self.assertNotIn('source_start_sec',result)
        self.assertEqual(observation['parameters']['source_comparison'],source)

    def test_only_reviewed_speech_matches_keep_source_time_as_an_estimate(self):
        match={'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1}
        reference={'status':'draft','source_time_sec':4.5,'output_time_sec':.25,'match':match}
        observation={'kind':'framing','source_comparison':reference}
        unreviewed=confirmed_observation_context(observation,[])
        self.assertEqual(unreviewed['source_comparison']['status'],'unreviewed_match')
        self.assertNotIn('source_time_sec',unreviewed['source_comparison'])
        self.assertNotIn('match',unreviewed['source_comparison'])
        reviewed=confirmed_observation_context(observation,[match])
        self.assertEqual(reviewed['source_comparison']['status'],'reviewed_match_estimated_time')
        self.assertEqual(reviewed['source_comparison']['source_time_sec'],4.5)
        self.assertIn('정확한 프레임 대응은 확인되지 않았습니다',reviewed['source_comparison']['limitation'])
        self.assertEqual(observation['source_comparison'],reference)

    def test_previously_reviewed_visual_match_is_checked_again_in_exported_examples(self):
        from backend.learning_provenance import confirmed_example_context
        match={'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1}
        observation={'kind':'framing','source_comparison':{'status':'reviewed_match_estimated_time',
            'source_time_sec':4.5,'output_time_sec':.25,'match':match}}
        sample={'reviewed_matches':[match],'style_observations':[observation]}
        approved=confirmed_example_context(sample)['style_observations'][0]['source_comparison']
        self.assertEqual(approved['status'],'reviewed_match_estimated_time')
        self.assertEqual(approved['source_time_sec'],4.5)
        for matches in ([],None,[{**match,'source_start_sec':8}]):
            with self.subTest(matches=matches):
                result=confirmed_example_context({**sample,'reviewed_matches':matches})
                comparison=result['style_observations'][0]['source_comparison']
                self.assertEqual(comparison['status'],'unreviewed_match')
                self.assertNotIn('source_time_sec',comparison)
                self.assertNotIn('match',comparison)
        self.assertEqual(observation['source_comparison']['source_time_sec'],4.5)

    def test_nested_production_observations_do_not_leak_unreviewed_source_matches(self):
        match={'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1}
        nested={'kind':'framing','source_comparison':{'status':'draft','source_time_sec':4.5,'match':match}}
        principle={'kind':'production_principle','parameters':{'source_output_matches':[match],
                   'supporting_observations':[nested]}}
        result=confirmed_observation_context(principle,[])
        self.assertEqual(result['parameters']['source_output_matches'],[])
        source=result['parameters']['supporting_observations'][0]['source_comparison']
        self.assertEqual(source['status'],'unreviewed_match')
        self.assertNotIn('match',source)
        self.assertTrue(result['parameters']['limitations'])
        self.assertEqual(principle['parameters']['supporting_observations'][0],nested)

    def test_audio_source_comparison_requires_the_reviewed_match(self):
        match={'source_start_sec':10,'source_end_sec':14,'output_start_sec':0,'output_end_sec':4}
        source={'status':'draft','match':match,'alignment':'speech-derived draft, not verified',
                'source_start_sec':11,'source_end_sec':13,'source_rms_dbfs':-20,
                'source_ranked_labels':[{'label':'음악','score':.5}],
                'label_score_deltas':[{'label':'음악','output_minus_source':.2}]}
        observation={'kind':'audio','start_sec':1,'end_sec':3,
                     'parameters':{'ranked_labels':[{'label':'음악','score':.7}],'source_comparison':source}}
        unreviewed=confirmed_observation_context(observation,[])
        self.assertEqual(unreviewed['parameters']['source_comparison']['status'],'unreviewed_match')
        self.assertNotIn('source_start_sec',unreviewed['parameters']['source_comparison'])
        self.assertNotIn('source_ranked_labels',unreviewed['parameters']['source_comparison'])
        self.assertEqual(unreviewed['parameters']['ranked_labels'],observation['parameters']['ranked_labels'])
        reviewed=confirmed_observation_context(observation,[match])
        self.assertEqual(reviewed['parameters']['source_comparison']['status'],'reviewed_match_estimated_time')
        self.assertEqual(reviewed['parameters']['source_comparison']['source_start_sec'],11)
        self.assertIn('확정되지 않았습니다',reviewed['parameters']['source_comparison']['limitation'])
        self.assertEqual(observation['parameters']['source_comparison'],source)
        principle={'kind':'production_principle','parameters':{'supporting_observations':[observation]}}
        nested=confirmed_observation_context(principle,[])
        self.assertNotIn('source_rms_dbfs',nested['parameters']['supporting_observations'][0]['parameters']['source_comparison'])

    def test_legacy_audio_comparison_is_recovered_only_with_unique_matching_review(self):
        match={'source_start_sec':10,'source_end_sec':14,'output_start_sec':0,'output_end_sec':4}
        comparison={'alignment':'speech-derived draft, not verified','source_start_sec':11,
                    'source_end_sec':13,'source_rms_dbfs':-20}
        observation={'kind':'audio','start_sec':1,'end_sec':3,'parameters':{'source_comparison':comparison}}
        reviewed=confirmed_observation_context(observation,[match])['parameters']['source_comparison']
        self.assertEqual(reviewed['status'],'reviewed_match_estimated_time')
        self.assertEqual(reviewed['match'],match)
        self.assertEqual(confirmed_observation_context(observation,[])['parameters']['source_comparison']['status'],
                         'unreviewed_match')
        different={**match,'source_start_sec':20,'source_end_sec':24}
        self.assertEqual(confirmed_observation_context(observation,[different])['parameters']['source_comparison']['status'],
                         'unreviewed_match')
        self.assertEqual(confirmed_observation_context(observation,[match,{**match,'source_text':'다른 대사'}])
                         ['parameters']['source_comparison']['status'],'unreviewed_match')
