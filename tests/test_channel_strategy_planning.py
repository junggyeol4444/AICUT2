import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.local_ai import channel_strategy_patterns, produce, refine_story, select_evidence
from backend.strategy import aggregate_edit_strategies, channel_strategy_draft
from backend.analytics import AnalyticsCollectionManager


class ChannelStrategyPlanningTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.db = Database(self.root/'db')
        self.project = self.db.create_project({'file_path':'source.mkv','channel_ref':'채널 A'})['project_id']
        self.snapshots = [{'episode_id':str(i),'metrics':{'cut_attribution':{'status':'READY',
            'observations':[{'scene_role':'장애 원인 설명','pacing_mode':'KEEP','retention_change':x}]}}}
            for i,x in enumerate([.20,.19,.21])]
        self.profile = {'min_snapshots':3,'min_observations':3,'confidence_z':1,'minimum_effect':.05}
        self.version = self.db.save_strategy_version('채널 A',aggregate_edit_strategies(self.snapshots,self.profile))

    def test_only_active_matching_channel_supplies_measured_suggestions(self):
        self.assertFalse(channel_strategy_patterns(self.db.analysis_input(self.project)))
        self.db.activate_strategy_version(self.version['strategy_version_id'])
        data = self.db.analysis_input(self.project)
        hints = channel_strategy_patterns(data)
        self.assertEqual(len(hints),1)
        self.assertEqual(hints[0]['version_id'], self.version['strategy_version_id'])
        self.assertFalse(channel_strategy_patterns({**data,'project':{'channel_ref':'다른 채널'}}))
        self.db.deactivate_strategy_version(self.version['strategy_version_id'])
        self.assertFalse(channel_strategy_patterns(self.db.analysis_input(self.project)))
        repeated = [dict(record,episode_id='같은 영상') for record in self.snapshots]
        held = aggregate_edit_strategies(repeated,self.profile)['proposals'][0]
        self.assertEqual((held['decision'],held['snapshot_count']),('HOLD',1))
        data['production_strategy']['strategy']['proposals']=[held]
        self.assertFalse(channel_strategy_patterns(data))

    def test_optional_knowledge_is_available_when_choosing_actual_dialogue_cuts(self):
        self.db.activate_strategy_version(self.version['strategy_version_id'])
        patterns=channel_strategy_patterns(self.db.analysis_input(self.project))
        source={'summary':'방송 끊김의 원인과 복구','context':'원인을 찾은 뒤 연결을 복구했다',
                'independence_score':.8,'reason':'복구 과정','ranges':[{'first':0,'last':1}]}
        rows=[{'start_sec':1,'end_sec':2,'text':'연결이 끊겼어'}, {'start_sec':20,'end_sec':23,'text':'다시 연결됐어'}]
        for action, refs in [('APPLY',['e0']),('SKIP',[])]:
            decision={'action':action,'reason':'이번 방송의 흐름과 비교','source_evidence_ids':refs}
            outline={**source,'evidence_ids':['e0'],'pattern_decisions':{patterns[0]['pattern_id']:decision}}
            with patch('backend.local_ai.chat',return_value={'stories':[outline]}) as chat:
                story=select_evidence('local',[source],[],production_patterns=patterns)[0]
                self.assertEqual(chat.call_args.args[2]['production_patterns'],patterns)
            with patch('backend.local_ai.chat',return_value={'decisions':[{'first':0,'last':1,'action':'KEEP','reason':'원인과 결과 유지'}]}) as chat:
                edited=refine_story('local',story,rows)
                self.assertEqual(chat.call_args.args[2]['production_knowledge'][0]['action'],action)
            self.assertEqual(edited['production_knowledge'][0]['source_evidence_ids'],refs)

    def test_feedback_uses_the_uploaded_cut_clock_after_the_episode_is_reedited(self):
        self.db.import_analysis(self.project,{'episodes':[{'episode_id':'e','target_type':'LONG','timeline':[
            {'source_start_sec':100,'source_end_sec':105,'scene_role':'계기','pacing_mode':'KEEP'},
            {'source_start_sec':5,'source_end_sec':10,'scene_role':'재시도','pacing_mode':'KEEP'}]}]})
        from backend.render import RenderPlan, verify_rendered_media
        ranges = self.db.get_timeline('e')
        output=self.root/'render.mp4'
        output.write_bytes(b'test output')
        stat=output.stat()
        # Only the media probe is substituted. Use the same frame clock and
        # source-order export as the normal verified render result.
        media={'format':{'duration':'10'},'streams':[
            {'codec_type':'video','nb_frames':'300','time_base':'1/30','duration_ts':300},
            {'codec_type':'audio'}]}
        answers=iter([media,{'packets':[]}])
        def probe(*args,**kwargs):
            return SimpleNamespace(returncode=0,stdout=json.dumps(next(answers)))
        with patch('backend.render.find_tool',return_value='probe'), patch('backend.render.verify_audio_clock',return_value={}):
            clock=verify_rendered_media(RenderPlan('source',str(output),tuple(ranges),frame_rate=30),probe)['edit_clock']
        clock['file_identity']={'size_bytes':stat.st_size,'modified_ns':stat.st_mtime_ns}
        self.db.complete_episode_render('e',str(output),{},edit_clock=clock)
        self.db.review_episode('e',True)
        job=self.db.queue_upload('e')
        self.db.set_upload_status(job['upload_id'],'UPLOADING')
        self.db.set_upload_status(job['upload_id'],'COMPLETE',youtube_video_id='mine')
        self.db.complete_episode_render('e','replacement.mp4',{})
        origin=datetime(2026,1,1,tzinfo=timezone.utc)
        self.db.schedule_analytics_snapshots('e','mine',origin)
        durations=[]
        class OwnedChannel:
            def collect_video_metrics(self,video_id,start,end,duration):
                durations.append(duration)
                return {'source':'YOUTUBE_ANALYTICS_API','video_id':video_id,'views':100,
                        'retention':[{'second':t,'ratio':v} for t,v in [(2,.2),(4,.4),(6,.7),(8,.9),(9,1)]]}
        collector=AnalyticsCollectionManager(self.db,OwnedChannel())
        self.assertEqual(collector.run_due(origin+timedelta(days=8))['completed'],2)
        self.assertEqual(durations,[10,10])
        measured=channel_strategy_draft(self.db,'채널 A',{**self.profile,'min_snapshots':1,'min_observations':2},
                                      {'min_views':1,'min_retention_points':2,'meaningful_change_ratio':0})
        decisions={row['scene_role']:row for row in measured['proposals']}
        self.assertEqual(decisions['재시도']['snapshot_count'],1)
        # The 4→6s change straddles two scenes; only 6→8s and 8→9s are counted.
        self.assertEqual(decisions['재시도']['observation_count'],2)
        self.assertEqual(decisions['재시도']['decision'],'HOLD')
        self.assertIsNone(decisions['재시도']['interval']['lower'])
        self.assertEqual(decisions['계기']['decision'],'HOLD')
        self.assertEqual(measured['coverage'],{'total_records':2,'matched_clock':2,'adequate_sample':2,'with_observations':2})
        self.db.save_performance('e', {'source':'MANUAL','cut_attribution':self.snapshots[0]['metrics']['cut_attribution']})
        stricter = channel_strategy_draft(self.db,'채널 A',self.profile,
                               {'min_views':101,'min_retention_points':2,'meaningful_change_ratio':0})
        self.assertEqual(stricter['proposals'],[])
        self.assertEqual(stricter['coverage'], {'total_records':3,'matched_clock':2,'adequate_sample':0,'with_observations':0})

    def test_visual_only_producer_applies_approved_strategy_only_to_supplied_events(self):
        self.db.activate_strategy_version(self.version['strategy_version_id'])
        data=self.db.analysis_input(self.project)
        source,output=self.root/'input.json',self.root/'output.json'
        source.write_text(json.dumps(data),encoding='utf-8')
        frames=[{'source_time_sec':i,'visible':f'문 상태 {i}','uncertain':'과정 미확인'} for i in (2,7)]
        draft={'title':'문 상태 변화','context':'앞뒤 화면 비교','reason':'관찰된 차이',
               'cuts':[{'start_frame':'0','end_frame':'1','role':'변화','connection':'두 상태 비교','event_id':'door'}]}
        manifest={'events':[{'event_id':'door','summary':'문 상태 변화','mentions':[{'start_sec':i} for i in (2,7)]}],
                  'candidates':[{'candidate_id':'c','event_ids':['door'],'decision':'HOLD'}], 'episodes':[]}
        decision={'action':'SKIP','reason':'대사로 원인을 설명하는 장면이 없음','source_evidence_ids':[]}
        def choose(model,instruction,payload,**kwargs):
            if 'production_patterns' in payload:
                record,=payload['production_patterns']
                self.assertEqual(record['version_id'],self.version['strategy_version_id'])
                return {'videos':[{**draft,'pattern_decisions':{record['pattern_id']:decision}}]}
            return {'decision':'APPROVE','reason':'두 관찰 시점의 변화가 보임'}
        with patch('backend.local_ai.get_local_model_digest',return_value=None), \
             patch('backend.local_ai.sampled_visual_context',return_value=frames), \
             patch('backend.local_ai.discover_visual_candidates',return_value=manifest), \
             patch('backend.local_ai.chat',side_effect=choose):
            produce(SimpleNamespace(input=str(source),output=str(output),ollama_model='test',vision_model='vision'))
        episode,=json.loads(output.read_text(encoding='utf-8'))['episodes']
        self.assertEqual(episode['metadata']['production_knowledge'][0]['action'],'SKIP')
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(2,7)])
