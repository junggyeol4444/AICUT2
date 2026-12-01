import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge, apply_editing_style, plan_mixed_sequence
from backend.subtitles import build_output_cues


def example():
    cuts=[{'source_start_sec':40,'source_end_sec':42,'pacing_mode':'KEEP','scene_role':'이전 결과'},
          {'source_start_sec':10,'source_end_sec':12,'pacing_mode':'KEEP','scene_role':'이전 화면'},
          {'source_start_sec':2,'source_end_sec':4,'pacing_mode':'KEEP','scene_role':'이전 준비'}]
    frames=[{'source_time_sec':10,'model':'vision','visible':'시작 화면','uncertain':'움직임 미확인'},
            {'source_time_sec':11,'model':'vision','visible':'중간 화면','uncertain':'움직임 미확인'},
            {'source_time_sec':12,'model':'vision','visible':'끝점 화면','uncertain':'출력 포함 여부 미확인'}]
    metadata={'title':'주제','required_context':'준비와 결과',
        'chapter_plan':[{'summary':'결과','source_ranges':[{'start_sec':40,'end_sec':42}]},
                        {'summary':'준비','source_ranges':[{'start_sec':2,'end_sec':4}]}],
        'mixed_timeline':[{'kind':kind,'source_start_sec':cut['source_start_sec'],
                           'source_end_sec':cut['source_end_sec'],'role':cut['scene_role']}
                          for kind,cut in zip(('speech','visual','speech'),cuts)],
        'mixed_visual_insertions':[{'candidate_id':'v','start_sec':10,'end_sec':12,
                                    'before_cut':1,'role':'이전 화면','connection':'이전 연결'}],
        'mixed_visual_boundary_evidence':[{'candidate_id':'v','start':frames[0],'end':frames[2]}],
        'mixed_visual_review':{'decision':'APPROVE','reason':'기존 검토'},
        'visual_evidence':frames[:2],
        'edit_report':[{'action':'REMOVE','reason':'무관','start_sec':20,'end_sec':22},
                       *[{'action':'KEEP','reason':cut['scene_role'],'start_sec':cut['source_start_sec'],
                          'end_sec':cut['source_end_sec']} for cut in cuts]]}
    transcript=[{'start_sec':2,'end_sec':4,'track_index':0,'text':'준비','words':[]},
                {'start_sec':40,'end_sec':42,'track_index':0,'text':'결과','words':[]}]
    return {'episodes':[{'episode_id':'video','timeline':cuts,'planned_duration_sec':6,
                         'metadata':metadata}]},transcript


def answer():
    return {'order':[{'cut_id':'2','role':'준비 대사','connection':'배경을 먼저 설명'},
                     {'cut_id':'1','role':'화면 전개','connection':'준비 후 화면 관찰'},
                     {'cut_id':'0','role':'결과 대사','connection':'결과를 설명'}]}


class MixedJointOrderTest(unittest.TestCase):
    def test_learned_reprise_review_follows_approved_speech_order(self):
        placement={'utterance_id':'u1','quote':'결과','after_chapter_id':'e1','example_id':'selected-pair',
                   'evidence_id':'reprise-result','role':'결과를 돌아본다','connection':'준비와 결과를 다시 연결'}
        cases = [
            ('APPROVE', [1,0,2,3], 'APPROVE', False),
            # Cuts 0 and 3 have identical source times and dialogue, but perform different roles.
            ('APPROVE', [3,1,2,0], 'APPROVE', True),
            ('APPROVE', [3,1,2,0], 'REJECT', False),
            ('SKIP', [3,1,2,0], 'APPROVE', False),
        ]
        for assessment, order, verdict, invalidated in cases:
            with self.subTest(assessment=assessment, order=order, verdict=verdict):
                manifest,transcript=example()
                episode=manifest['episodes'][0]
                metadata=episode['metadata']
                reprise={**episode['timeline'][0],'scene_role':placement['role']}
                episode['timeline'].append(reprise)
                episode['planned_duration_sec']+=2
                sequence=metadata['mixed_timeline']
                sequence.append({**sequence[0],'role':placement['role']})
                metadata['chapter_plan'][0]['evidence_id']='e0'
                metadata['chapter_plan'][1]['evidence_id']='e1'
                metadata['chapter_plan'].append({'summary':'결과','evidence_id':placement['evidence_id'],
                    'role':placement['role'],'source_ranges':[{'start_sec':40,'end_sec':42}],
                    'anchor_dialogue':[{'id':1,'text':'결과'}], 'learned_dialogue_reuse':{
                    'example_id':'selected-pair','source_utterance_id':'u1','after_chapter_id':'e1'}})
                prior={'decision':assessment,'reason':'준비 뒤의 결과 대사 검토',
                       'placements':[placement]} if assessment=='APPROVE' else {'decision':assessment,'reason':'중복 생략'}
                metadata['learned_dialogue_reuse_review']=copy.deepcopy(prior)
                original_sequence=copy.deepcopy(sequence)
                original_timeline=copy.deepcopy(episode['timeline'])
                planned=[{'cut_id':str(i),'role':f'원래 컷 {i}의 역할','connection':'주제 연결'} for i in order]
                requests=[]

                def request(_model,_instruction,data,**kwargs):
                    requests.append(data)
                    if 'proposed_order' in data:
                        return {'decision':verdict,'reason':'대사와 화면 순서 검토'}
                    return {'order':planned}

                with patch('backend.local_ai.chat',side_effect=request):
                    plan_mixed_sequence('model',manifest,transcript)
                self.assertEqual(len(requests),2)
                for data in requests:
                    if assessment=='APPROVE':
                        self.assertEqual(data['reviewed_dialogue_reuse_placements'],[placement])
                    else:
                        self.assertNotIn('reviewed_dialogue_reuse_placements',data)
                self.assertEqual(metadata['mixed_sequence_review']['decision'],verdict)
                if verdict=='APPROVE':
                    self.assertEqual([s['role'] for s in metadata['mixed_timeline']],[p['role'] for p in planned])
                    self.assertEqual([s['source_start_sec'] for s in episode['timeline']],
                                     [original_timeline[i]['source_start_sec'] for i in order])
                else:
                    self.assertEqual(metadata['mixed_timeline'],original_sequence)
                    self.assertEqual(episode['timeline'],original_timeline)
                if invalidated:
                    self.assertNotIn('learned_dialogue_reuse_review',metadata)
                    self.assertIs(metadata['mixed_sequence_review']['dialogue_reuse_order_changed'],True)
                elif assessment=='APPROVE':
                    self.assertEqual(metadata['learned_dialogue_reuse_review'],prior)
                    self.assertFalse(metadata['mixed_sequence_review'].get('dialogue_reuse_order_changed'))

    def test_joint_order_drives_cuts_subtitles_effects_and_metadata(self):
        manifest,transcript=example();requests=[]
        style={'name':'내 편집법','rules':{'structure':'맥락 중심'}}
        examples=[{'pair_id':'reviewed','instruction':'사용자 확인'}]
        def request(_model,instruction,data,**_kwargs):
            requests.append((instruction,data))
            self.assertEqual(data['editing_context']['editing_style'],style)
            self.assertEqual(data['editing_context']['reviewed_editing_examples'],examples)
            self.assertEqual([cut['kind'] for cut in data['retained_source_cuts']],['speech','visual','speech'])
            self.assertEqual(data['original_chapters'][0]['summary'],'결과')
            frames=data['retained_source_cuts'][1]['sampled_frames']
            self.assertEqual([frame['source_time_sec'] for frame in frames],[10,11,12])
            self.assertTrue(frames[-1]['boundary_only'])
            return {'decision':'APPROVE','reason':'전후 맥락 확인'} if 'proposed_order' in data else answer()
        with patch('backend.local_ai.chat',side_effect=request):
            plan_mixed_sequence('model',manifest,transcript,
                editing_context={'editing_style':style,'reviewed_editing_examples':examples})
        episode=manifest['episodes'][0]; metadata=episode['metadata']
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],
                         [(2,4),(10,12),(40,42)])
        self.assertEqual([cut['scene_role'] for cut in episode['timeline']],['준비 대사','화면 전개','결과 대사'])
        self.assertEqual([item['kind'] for item in metadata['mixed_timeline']],['speech','visual','speech'])
        self.assertEqual(metadata['mixed_visual_insertions'][0]['before_cut'],1)
        self.assertEqual(metadata['mixed_visual_insertions'][0]['connection'],'준비 후 화면 관찰')
        self.assertEqual([(r['action'],r['reason']) for r in metadata['edit_report']],
                         [('REMOVE','무관'),('KEEP','준비 대사'),('KEEP','화면 전개'),('KEEP','결과 대사')])
        self.assertEqual(metadata['mixed_sequence_review']['scope'],'retained_cuts_only')
        self.assertEqual(len(requests),2)
        numbered=[{**cut,'sequence_order':i+1} for i,cut in enumerate(episode['timeline'])]
        cues,_=build_output_cues(numbered,transcript)
        self.assertEqual([(c['text'],c['start_sec'],c['end_sec']) for c in cues],
                         [('준비',0,2),('결과',4,6)])
        effect={'music_ranges':[{'first_cut':1,'last_cut':1,'reason':'화면에 음악'}],
                'fade_in_cuts':[],'fade_out_cuts':[],'zoom_cuts':[]}
        with patch('backend.local_ai.chat',return_value=effect):
            apply_editing_style('model',manifest,transcript,{'render_settings':{
                'bgm_path':'chosen.wav','bgm_gain_db':-10,'bgm_fade_in_sec':0,'bgm_fade_out_sec':0}})
        music=metadata['style_edit_plan']['music_cues'][0]
        self.assertEqual((music['start_sec'],music['end_sec']),(2,4))

    def test_rejected_or_invalid_order_keeps_the_previous_cut_sequence(self):
        for result in ({'decision':'REJECT','reason':'연결 근거 없음'},
                       {'decision':'UNCERTAIN','reason':'샘플 한계'}):
            manifest,transcript=example();previous=copy.deepcopy(manifest['episodes'][0]['timeline'])
            with patch('backend.local_ai.chat',side_effect=[answer(),result]):
                plan_mixed_sequence('model',manifest,transcript)
            self.assertEqual(manifest['episodes'][0]['timeline'],previous)
            self.assertEqual(manifest['episodes'][0]['metadata']['mixed_sequence_review']['decision'],result['decision'])
        manifest,transcript=example();previous=copy.deepcopy(manifest['episodes'][0]['timeline'])
        bad={'order':[{'cut_id':'0','role':'반복','connection':'없음'}]*3}
        with patch('backend.local_ai.chat',return_value=bad) as model:
            plan_mixed_sequence('model',manifest,transcript)
        self.assertEqual(model.call_count,2)
        self.assertEqual(manifest['episodes'][0]['timeline'],previous)
        self.assertEqual(manifest['episodes'][0]['metadata']['mixed_sequence_review']['decision'],'UNCERTAIN')

    def test_missing_evidence_or_model_limit_never_changes_the_approved_timeline(self):
        manifest,transcript=example();previous=copy.deepcopy(manifest['episodes'][0]['timeline'])
        manifest['episodes'][0]['metadata']['mixed_visual_boundary_evidence']=[]
        with patch('backend.local_ai.chat') as model:
            plan_mixed_sequence('model',manifest,transcript)
        model.assert_not_called()
        self.assertEqual(manifest['episodes'][0]['timeline'],previous)
        self.assertEqual(manifest['episodes'][0]['metadata']['mixed_sequence_review']['decision'],'UNCERTAIN')
        manifest,transcript=example();previous=copy.deepcopy(manifest['episodes'][0]['timeline'])
        with patch('backend.local_ai.chat',side_effect=ModelInputTooLarge('입력 한도')):
            plan_mixed_sequence('model',manifest,transcript)
        self.assertEqual(manifest['episodes'][0]['timeline'],previous)
        self.assertIn('입력 한도',manifest['episodes'][0]['metadata']['mixed_sequence_review']['reason'])

    def test_resume_reuses_only_matching_reviewed_source_and_style(self):
        manifest,transcript=example();fresh=copy.deepcopy(manifest)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'order.json'; context={'editing_style':{'name':'스타일','rules':{}}}
            with patch('backend.local_ai.chat',side_effect=[answer(),{'decision':'APPROVE','reason':'검토'}]):
                plan_mixed_sequence('model',manifest,transcript,checkpoint=path,editing_context=context)
            with patch('backend.local_ai.chat',side_effect=AssertionError('동일한 검토는 재사용')):
                plan_mixed_sequence('model',fresh,transcript,checkpoint=path,editing_context=context)
            self.assertEqual(fresh['episodes'][0]['timeline'],manifest['episodes'][0]['timeline'])
            changed,_=example(); changed['episodes'][0]['metadata']['visual_evidence'][0]['visible']='다른 화면'
            with patch('backend.local_ai.chat',side_effect=[answer(),{'decision':'APPROVE','reason':'재검토'}]) as model:
                plan_mixed_sequence('model',changed,transcript,checkpoint=path,editing_context=context)
            self.assertEqual(model.call_count,2)


if __name__=='__main__':
    unittest.main()
