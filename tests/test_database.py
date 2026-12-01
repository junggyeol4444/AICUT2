import json
import tempfile
import unittest
from pathlib import Path

from backend.database import Database


class DatabaseTest(unittest.TestCase):
    def test_resuming_clears_previous_failure_but_keeps_log_history(self):
        project = self.db.create_project({'file_path': '/media/live.mkv'})
        pid = project['project_id']
        self.db.fail_project(pid, 'previous failure')
        self.db.save_pipeline_step(pid, 'AI_PRODUCER', 'FAILED', 88, error_message='previous failure')
        self.db.update_status(pid, 'PLANNING', 88, 'retry')
        step = self.db.save_pipeline_step(pid, 'AI_PRODUCER', 'RUNNING', 88)
        self.assertIsNone(step['error_message'])
        self.assertIsNone(self.db.get_project(pid)['error_message'])
        self.assertTrue(any(log['stage'] == 'FAILED' for log in self.db.logs(pid)))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "test.db")

    def tearDown(self):
        self.temp.cleanup()

    def test_project_creation_and_status_log_are_atomic(self):
        project = self.db.create_project({"file_path": "/media/live.mkv", "channel_ref": "JUNE"})
        self.assertEqual(project["status"], "QUEUED")
        self.assertEqual(project["name"], "live")
        self.db.update_status(project["project_id"], "PARSING", 12, "트랙 분석 중")
        updated = self.db.get_project(project["project_id"])
        self.assertEqual((updated["status"], updated["progress"]), ("PARSING", 12))
        self.assertEqual([log["stage"] for log in self.db.logs(project["project_id"])], ["PARSING", "QUEUED"])

    def test_connections_use_wal_and_wait_for_short_write_contention(self):
        with self.db.connect() as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(
                connection.execute("PRAGMA busy_timeout").fetchone()[0],
                self.db.connection_timeout_sec * 1000,
            )

    def test_candidate_review_and_non_linear_timeline(self):
        project = self.db.create_project({"file_path": "/media/live.mkv"})
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO content_candidates VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("candidate-1", project["project_id"], "사건", "[]", "맥락", .91, "HOLD", "판단 근거", None, None),
            )
            connection.execute(
                "INSERT INTO episodes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("episode-1", project["project_id"], '["candidate-1"]', '{}', "LONG", 300, None, None, "PENDING", "PENDING", '{}'),
            )
            for order, start in enumerate((300.0, 20.0, 180.0), 1):
                connection.execute(
                    """INSERT INTO edit_timeline
                    (episode_id,sequence_order,source_start_sec,source_end_sec,speaker_tag,scene_role,pacing_mode,visual_effect_json)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    ("episode-1", order, start, start + 10, "JUNE", "핵심", "KEEP", json.dumps({"type": "zoom"})),
                )
        reviewed = self.db.review_candidate("candidate-1", "MAKE", "동의")
        self.assertEqual(reviewed["decision"], "MAKE")
        timeline = self.db.get_timeline("episode-1")
        self.assertEqual([cut["source_start_sec"] for cut in timeline], [300, 20, 180])
        self.assertEqual(timeline[0]["visual_effect"], {"type": "zoom"})

    def test_constraints_reject_invalid_pacing(self):
        project = self.db.create_project({"file_path": "/media/live.mkv"})
        with self.db.connect() as connection:
            connection.execute(
                "INSERT INTO episodes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("episode-1", project["project_id"], '[]', '{}', "LONG", 300, None, None, "PENDING", "PENDING", '{}'),
            )
            with self.assertRaises(Exception):
                connection.execute(
                    """INSERT INTO edit_timeline
                    (episode_id,sequence_order,source_start_sec,source_end_sec,scene_role,pacing_mode)
                    VALUES(?,?,?,?,?,?)""",
                    ("episode-1", 1, 10, 20, "핵심", "INVALID"),
                )

    def test_analysis_manifest_is_imported_atomically(self):
        project = self.db.create_project({"file_path": "/media/live.mkv"})
        manifest = json.loads((Path(__file__).parent / "fixtures" / "analysis-manifest.json").read_text())
        counts = self.db.import_analysis(project["project_id"], manifest)
        self.assertEqual(counts, {"events": 1, "candidates": 1, "episodes": 1, "cuts": 3})
        self.assertEqual(self.db.get_project(project["project_id"])["status"], "PLANNING")
        self.assertEqual([cut["source_start_sec"] for cut in self.db.get_timeline("episode-operation")], [2581, 1022, 3827])

    def test_producer_application_reuse_preserves_review_and_output(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        first=self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True)
        self.assertEqual(first['mode'],'initial')
        self.db.review_candidate('candidate-operation','REJECT','사용자 검토')
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        self.db.review_episode('episode-operation',True)
        again=self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True,legacy_reuse=True)
        self.assertEqual(again['mode'],'already_applied')
        self.assertEqual(again['episode_ids'],['episode-operation'])
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
        self.assertEqual(self.db.get_episode('episode-operation')['review_status'],'APPROVED')
        self.assertEqual(self.db.list_candidates(pid)[0]['decision'],'REJECT')

    def test_damaged_application_marker_preserves_existing_data_without_claiming_reuse(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True)
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        with self.db.connect() as connection:
            connection.execute('UPDATE analysis_applications SET details_json=? WHERE project_id=?',('[]',pid))
        result=self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True,legacy_reuse=True)
        self.assertEqual(result['mode'],'legacy_uncertain')
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')

    def test_new_producer_result_is_added_with_conflicts_remapped(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True)
        self.db.review_candidate('candidate-operation','REJECT','사용자 검토')
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        self.db.review_episode('episode-operation',True)
        result=self.db.import_analysis(pid,manifest,application_id='b'*64,preserve_existing=True)
        self.assertEqual(result['mode'],'appended')
        self.assertEqual(len(result['episode_ids']),1)
        self.assertNotEqual(result['episode_ids'][0],'episode-operation')
        original=self.db.get_episode('episode-operation');new=self.db.get_episode(result['episode_ids'][0])
        self.assertEqual(original['output_mp4_path'],'/output/old.mp4')
        self.assertEqual(original['review_status'],'APPROVED')
        self.assertNotEqual(new['candidate_ids'][0],'candidate-operation')
        candidates={item['candidate_id']:item for item in self.db.list_candidates(pid)}
        self.assertEqual(candidates['candidate-operation']['decision'],'REJECT')
        self.assertNotEqual(candidates[new['candidate_ids'][0]]['related_event_ids'][0],'event-operation')
        self.assertEqual(self.db.import_analysis(pid,manifest,application_id='b'*64,
            preserve_existing=True)['mode'],'already_applied')
        self.assertEqual(len(self.db.list_episodes(pid)),2)

    def test_planning_versions_track_remapped_episode_ids_without_misattributing_older_video(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        first=self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True,
                                      record_planning_version=True)
        second=self.db.import_analysis(pid,manifest,application_id='b'*64,preserve_existing=True,
                                       record_planning_version=True)
        original=first['episode_ids'][0];new=second['episode_ids'][0]
        self.assertNotEqual(original,new)
        self.assertEqual(self.db.latest_planning_version_for_episode(original)['version_number'],1)
        self.assertEqual(self.db.latest_planning_version_for_episode(new)['version_number'],2)
        self.db.import_analysis(pid,manifest,application_id='b'*64,preserve_existing=True,
                                record_planning_version=True)
        self.assertEqual(len(self.db.analysis_input(pid)['planning_versions']),2)

    def test_reedited_episode_does_not_attribute_performance_to_old_plan(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        result=self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True,
                                      record_planning_version=True)
        episode_id=result['episode_ids'][0]
        self.assertEqual(self.db.latest_planning_version_for_episode(episode_id)['version_number'],1)
        self.db.review_episode(episode_id,True)
        self.assertEqual(self.db.latest_planning_version_for_episode(episode_id)['version_number'],1)
        edit=json.loads(json.dumps(manifest['episodes'][0]))
        edit['timeline'][0]['source_start_sec']+=1
        self.db.replace_episode_edit(episode_id,edit)
        self.assertIsNone(self.db.latest_planning_version_for_episode(episode_id))
        self.db.set_episode_package(episode_id,{'title':'패키징 제목'})
        packaged=self.db.get_episode(episode_id)['metadata']
        self.assertIn('previous_timeline',packaged)
        self.assertEqual(packaged['title'],'패키징 제목')
        self.assertIsNone(self.db.latest_planning_version_for_episode(episode_id))
        self.db.update_episode_metadata(episode_id,{'title':'변경 제목'})
        self.assertIn('previous_timeline',self.db.get_episode(episode_id)['metadata'])
        self.assertIsNone(self.db.latest_planning_version_for_episode(episode_id))
        self.assertEqual(len(self.db.analysis_input(pid)['planning_versions']),1)

    def test_joint_selection_candidate_ids_remap_without_changing_speech_ids(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        original='candidate-operation'
        manifest['episodes'][0]['metadata']['joint_candidate_selection']={
            'decision':'APPROVE','visual_candidate_ids':[original],
            'visual':[{'id':original,'action':'KEEP'}],
            'speech':[{'id':original,'action':'KEEP'}]}
        self.db.import_analysis(pid,manifest,application_id='a'*64,preserve_existing=True)
        result=self.db.import_analysis(pid,manifest,application_id='b'*64,preserve_existing=True)
        new=self.db.get_episode(result['episode_ids'][0])
        joint=new['metadata']['joint_candidate_selection'];mapped=new['candidate_ids'][0]
        self.assertNotEqual(mapped,original)
        self.assertEqual(joint['visual_candidate_ids'],[mapped])
        self.assertEqual(joint['visual'][0]['id'],mapped)
        self.assertEqual(joint['speech'][0]['id'],original)

    def test_pacing_application_and_cuts_roll_back_together(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        self.db.import_analysis(pid,manifest)
        before=self.db.get_timeline('episode-operation')
        decisions=[{'episode_id':'episode-operation','sequence_order':1,'pacing_mode':'CUT','reason':'변경'},
                   {'episode_id':'episode-operation','sequence_order':999,'pacing_mode':'CUT','reason':'없는 컷'}]
        with self.assertRaises(ValueError):
            self.db.apply_pacing_decisions(pid,decisions,application_hash='d'*64,
                episode_ids=['episode-operation'],pacing_executable=['pacing'])
        self.assertEqual(self.db.get_timeline('episode-operation'),before)
        self.assertIsNone(self.db.pacing_application(pid,'d'*64))

    def test_legacy_cached_result_is_not_assumed_applied_or_overwritten(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        self.db.import_analysis(pid,manifest)
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        result=self.db.import_analysis(pid,manifest,application_id='c'*64,preserve_existing=True,legacy_reuse=True)
        self.assertEqual(result['mode'],'legacy_uncertain')
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
        with self.db.connect() as connection:
            self.assertIsNone(connection.execute('SELECT 1 FROM analysis_applications WHERE project_id=? AND application_id=?',
                                                 (pid,'c'*64)).fetchone())
        episodes = self.db.list_episodes(project["project_id"])
        self.assertEqual(episodes[0]["episode_id"], "episode-operation")
        self.assertEqual(episodes[0]["candidate_ids"], ["candidate-operation"])

    def test_list_events_preserves_each_original_mention_and_project_boundary(self):
        first=self.db.create_project({'file_path':'/media/one.mkv'})
        other=self.db.create_project({'file_path':'/media/two.mkv'})
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        self.db.import_analysis(first['project_id'],manifest)
        events=self.db.list_events(first['project_id'])
        self.assertEqual(len(events),1)
        self.assertEqual([(m['start_sec'],m['end_sec']) for m in events[0]['mentions']],
                         [(1022,1061),(2581,2662),(3827,3878)])
        self.assertEqual(self.db.list_events(other['project_id']),[])

    def test_appending_longform_keeps_existing_episode_and_output(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text())
        self.db.import_analysis(project['project_id'],manifest)
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        second=json.loads(json.dumps(manifest).replace('operation','longform'))
        self.db.import_analysis(project['project_id'],second,append=True)
        self.assertEqual(len(self.db.list_episodes(project['project_id'])),2)
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
        with self.assertRaises(Exception):
            self.db.import_analysis(project['project_id'],second,append=True)
        self.assertEqual(len(self.db.list_episodes(project['project_id'])),2)

    def test_composition_remaps_colliding_evidence_without_changing_existing_review(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        pid=project['project_id']
        original=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text())
        self.db.import_analysis(pid,original)
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        self.db.review_candidate('candidate-operation','REJECT','사용자 제외')
        new=json.loads(json.dumps(original))
        new['episodes'][0]['episode_id']='episode-composed'
        new['episodes'][0]['metadata']={'mixed_visual_insertions':[{'candidate_id':'candidate-operation'}],
            'mixed_visual_boundary_evidence':[{'candidate_id':'candidate-operation'}]}
        self.db.import_analysis(pid,new,append=True,remap_composed_conflicts=True)
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
        candidates={c['candidate_id']:c for c in self.db.list_candidates(pid)}
        self.assertEqual(candidates['candidate-operation']['decision'],'REJECT')
        self.assertEqual(candidates['candidate-operation']['user_feedback'],'사용자 제외')
        episode=self.db.get_episode('episode-composed')
        new_candidate=episode['candidate_ids'][0]
        self.assertNotEqual(new_candidate,'candidate-operation')
        self.assertEqual(episode['metadata']['mixed_visual_insertions'][0]['candidate_id'],new_candidate)
        self.assertEqual(episode['metadata']['mixed_visual_boundary_evidence'][0]['candidate_id'],new_candidate)
        new_events=candidates[new_candidate]['related_event_ids']
        self.assertNotEqual(new_events[0],original['events'][0]['event_id'])
        self.assertEqual(new['candidates'][0]['candidate_id'],'candidate-operation')

    def test_composition_duplicate_episode_still_rolls_back_new_evidence(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text())
        self.db.import_analysis(project['project_id'],manifest)
        with self.assertRaises(Exception):
            self.db.import_analysis(project['project_id'],manifest,append=True,remap_composed_conflicts=True)
        data=self.db.analysis_input(project['project_id'])
        self.assertEqual((len(data['events']),len(data['candidates']),len(data['episodes'])),(1,1,1))

    def test_reedit_keeps_old_source_search_as_history_not_current_evidence(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        old={'scope':'complete','speech':[{'source_id':'s:1','decision':'APPROVE'}],'visual':[]}
        old_joint={'decision':'APPROVE','visual_candidate_ids':['old-candidate']}
        manifest['episodes'][0]['metadata']['source_retrieval']=old
        manifest['episodes'][0]['metadata']['joint_candidate_selection']=old_joint
        self.db.import_analysis(project['project_id'],manifest)
        edited=json.loads(json.dumps(manifest['episodes'][0]));edited['metadata']={}
        self.db.replace_episode_edit(edited['episode_id'],edited)
        metadata=self.db.get_episode(edited['episode_id'])['metadata']
        self.assertNotIn('source_retrieval',metadata)
        self.assertEqual(metadata['previous_source_retrieval'],old)
        self.assertNotIn('joint_candidate_selection',metadata)
        self.assertEqual(metadata['previous_joint_candidate_selection'],old_joint)

    def test_composition_remaps_numeric_producer_identifiers(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        manifest['events'][0]['event_id']=6
        manifest['candidates'][0]['candidate_id']=7
        manifest['candidates'][0]['event_ids']=['6']
        manifest['episodes'][0]['candidate_ids']=['7']
        self.db.import_analysis(project['project_id'],manifest)
        manifest['episodes'][0]['episode_id']='episode-new'
        self.db.import_analysis(project['project_id'],manifest,append=True,remap_composed_conflicts=True)
        candidate_id=self.db.get_episode('episode-new')['candidate_ids'][0]
        self.assertNotEqual(candidate_id,'7')
        candidates={c['candidate_id']:c for c in self.db.list_candidates(project['project_id'])}
        self.assertNotEqual(candidates[candidate_id]['related_event_ids'],['6'])

    def test_reediting_clears_unreviewed_support_from_previous_speech_cut(self):
        project=self.db.create_project({'file_path':'/media/live.mkv'})
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        episode=manifest['episodes'][0]
        episode['metadata']['mixed_visual_support']=[{'candidate_id':'other','start_sec':2582,'end_sec':2583}]
        episode['metadata']['mixed_visual_support_review']={'decision':'APPROVE','reason':'기존 컷 검토'}
        self.db.import_analysis(project['project_id'],manifest)
        edited=json.loads(json.dumps(episode));edited['metadata']={}
        self.db.replace_episode_edit(episode['episode_id'],edited)
        metadata=self.db.get_episode(episode['episode_id'])['metadata']
        self.assertNotIn('mixed_visual_support',metadata)
        self.assertNotIn('mixed_visual_support_review',metadata)

    def test_upload_queue_enforces_render_and_human_review_gates(self):
        project = self.db.create_project({"file_path": "/media/live.mkv"})
        manifest = json.loads((Path(__file__).parent / "fixtures" / "analysis-manifest.json").read_text())
        self.db.import_analysis(project["project_id"], manifest)
        with self.assertRaisesRegex(ValueError, "사람 검수"):
            self.db.queue_upload("episode-operation")
        for invalid in ('false','true',1,0,None,{},[]):
            with self.assertRaises(ValueError):self.db.review_episode('episode-operation',invalid)
            self.assertNotEqual(self.db.get_episode('episode-operation')['review_status'],'APPROVED')
        self.db.review_episode("episode-operation", True)
        with self.assertRaisesRegex(ValueError, "렌더링"):
            self.db.queue_upload("episode-operation")
        self.db.set_render_status("episode-operation", "COMPLETE", "/output/episode.mp4")
        upload = self.db.queue_upload("episode-operation", "PRIVATE")
        self.assertEqual((upload["status"], upload["privacy_status"]), ("QUEUED", "PRIVATE"))
        with self.assertRaises(ValueError):
            self.db.queue_upload("episode-operation", "PUBLIC")


if __name__ == "__main__":
    unittest.main()
