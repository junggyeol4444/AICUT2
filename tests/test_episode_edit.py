import unittest
import tempfile
from pathlib import Path
from backend.database import Database
from unittest.mock import patch
from backend.episode_edit_worker import edit_candidate, candidate_context, candidate_chapters, longform_context
from backend.ctc_alignment import acoustically_supported,align_tokens
import numpy as np
class BasicEditTest(unittest.TestCase):
 def test_style_reedit_without_chapter_metadata_preserves_existing_replay(self):
  rows=[{'start_sec':0,'end_sec':1,'text':'처음'},
        {'start_sec':10,'end_sec':11,'text':'결과'}]
  cuts=[{'source_start_sec':0,'source_end_sec':1,'pacing_mode':'KEEP'},
        {'source_start_sec':10,'source_end_sec':11,'pacing_mode':'KEEP'},
        {'source_start_sec':0,'source_end_sec':1,'pacing_mode':'KEEP'}]
  selected,context=longform_context(rows,cuts,{})
  playback=[row['text'] for cut in context for row in selected
            if cut['source_start_sec']<=row['start_sec'] and row['end_sec']<=cut['source_end_sec']]
  self.assertEqual(playback,['처음','결과','처음'])

 def test_style_reedit_keeps_recorded_chapter_replay_without_repeating_neighbors(self):
  rows=[{'start_sec':0,'end_sec':1,'text':'처음'},
        {'start_sec':10,'end_sec':11,'text':'결과'}]
  metadata={'chapter_plan':[
   {'evidence_id':'a','summary':'처음','source_ranges':[{'start_sec':0,'end_sec':1}]},
   {'evidence_id':'b','summary':'결과','source_ranges':[{'start_sec':10,'end_sec':11}]},
   {'evidence_id':'c','summary':'다시 보여줌','source_ranges':[{'start_sec':0,'end_sec':1}]}]}
  previous=[{'source_start_sec':0,'source_end_sec':1,'pacing_mode':'KEEP'},
            {'source_start_sec':10,'source_end_sec':11,'pacing_mode':'KEEP'},
            {'source_start_sec':0,'source_end_sec':1,'pacing_mode':'KEEP'}]
  chosen,context=longform_context(rows,previous,metadata)
  playback=[r['text'] for cut in context for r in chosen
            if cut['source_start_sec']<=r['start_sec'] and r['end_sec']<=cut['source_end_sec']]
  self.assertEqual(playback,['처음','결과','처음'])
  self.assertEqual([ch['ranges'] for ch in candidate_chapters(metadata,rows,chosen)],
                   [[{'first':0,'last':0}],[{'first':1,'last':1}],[{'first':0,'last':0}]])
  # A duplicate-looking chapter alone does not invent a replay absent from the actual edit.
  _,without_replay=longform_context(rows,previous[:2],metadata)
  self.assertEqual(sum(c['source_start_sec']<=0 and c['source_end_sec']>=1 for c in without_replay),1)
  repeated_metadata={'chapter_plan':[ *metadata['chapter_plan'],metadata['chapter_plan'][2] ]}
  _,bounded=longform_context(rows,previous,repeated_metadata)
  self.assertEqual(sum(c['source_start_sec']<=0 and c['source_end_sec']>=1 for c in bounded),2)

 def test_longform_reedit_reconsiders_chapter_evidence_outside_previous_cuts(self):
  rows=[{'start_sec':i*10,'end_sec':i*10+2,'text':str(i)} for i in range(30)]
  metadata={'chapter_plan':[
   {'summary':'준비','source_ranges':[{'start_sec':20,'end_sec':62}]},
   {'summary':'결과','source_ranges':[{'start_sec':200,'end_sec':232}]}]}
  chosen,cuts=longform_context(rows,[{'source_start_sec':60,'source_end_sec':62}],metadata)
  self.assertIn(rows[2],chosen)
  self.assertIn(rows[23],chosen)
  self.assertNotIn(rows[14],chosen)
  chapters=candidate_chapters(metadata,rows,chosen)
  self.assertEqual(len(chapters),2)
  with self.assertRaises(ValueError):candidate_chapters(metadata,rows,rows[:10])

 def test_longform_reedit_preserves_distant_chapters_and_uses_grounded_topic(self):
  rows=[{'start_sec':i*10,'end_sec':i*10+2,'text':str(i)} for i in range(12)]
  metadata={'chapter_plan':[{'evidence_id':'e0','summary':'준비','ranges':[{'first':2,'last':2}]},
                            {'evidence_id':'e1','summary':'결과','ranges':[{'first':9,'last':9}]}]}
  selected=[rows[2],rows[9]]
  chapters=candidate_chapters(metadata,rows,selected)
  self.assertEqual([c['ranges'] for c in chapters],[[{'first':0,'last':0}],[{'first':1,'last':1}]])
  data={'title':'이전 가설','composition_mode':'longform','chapter_plan':chapters,'context':'준비와 결과가 같은 목표로 연결됨',
        'transcript':selected,'timeline':[{'source_start_sec':20,'source_end_sec':22},{'source_start_sec':90,'source_end_sec':92}]}
  def refine(model,story,transcript):
   self.assertEqual(story['composition_mode'],'longform')
   self.assertEqual(story['context'],data['context'])
   self.assertEqual(len(story['editorial_focus']['chapters']),2)
   return {**story,'edit_decisions':[]}
  review={'decision':'APPROVE','reason':'전체 맥락 유지','kept_ranges':[{'first':0,'last':0},{'first':1,'last':1}],
          'grounded_chapter_plan':chapters,'grounded_summary':'검토된 주제','grounded_context':'준비부터 결과까지'}
  with patch('backend.episode_edit_worker.refine_story',side_effect=refine),patch(
       'backend.episode_edit_worker.review_edited_story',return_value=review) as reviewer:
   episode=edit_candidate(data,'model')['episode']
  self.assertEqual(reviewer.call_args.args[1]['composition_mode'],'longform')
  self.assertEqual(episode['metadata']['title'],'검토된 주제')
  self.assertEqual(episode['metadata']['required_context'],'준비부터 결과까지')
  self.assertEqual(episode['metadata']['composition_mode'],'longform')
  saved=episode['metadata']['chapter_plan']
  self.assertEqual(saved[1]['source_ranges'],[{'start_sec':90,'end_sec':92}])
  # Persistent time evidence survives a differently indexed later transcript.
  remapped=candidate_chapters({'chapter_plan':saved},list(reversed(rows)),rows)
  self.assertEqual(remapped[1]['ranges'],[{'first':9,'last':9}])

 def test_nonlinear_overlapping_context_never_repeats_speech_or_reorders_cuts(self):
  rows=[{'start_sec':i*2,'end_sec':i*2+2,'text':str(i)} for i in range(12)]
  chosen,cuts=candidate_context(rows,[{'source_start_sec':12,'source_end_sec':18},
                                    {'source_start_sec':8,'source_end_sec':14}])
  playback=[r['text'] for c in cuts for r in chosen
            if r['start_sec']>=c['source_start_sec'] and r['end_sec']<=c['source_end_sec']]
  self.assertEqual(playback,['5','6','7','8','9','3','4'])
  self.assertEqual(len(playback),len(set(playback)))
 def test_reedit_keeps_overlapping_long_speech_and_nonlinear_chapter_order(self):
  rows=[{'start_sec':0,'end_sec':10,'text':'긴 발화'},
        {'start_sec':2,'end_sec':3,'text':'겹친 발화'},
        {'start_sec':20,'end_sec':22,'text':'이웃'},
        {'start_sec':50,'end_sec':51,'text':'나중 장'}]
  metadata={'chapter_plan':[{'summary':'나중','ranges':[{'first':3,'last':3}]},
                            {'summary':'이전','ranges':[{'first':0,'last':1}]}]}
  chosen,cuts=longform_context(rows,[],metadata)
  self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in cuts],[(20,22),(50,51),(0,10)])
  chapters=candidate_chapters(metadata,rows,chosen)
  self.assertEqual([chapter['ranges'] for chapter in chapters],
                   [[{'first':3,'last':3}],[{'first':0,'last':1}]])
  data={'title':'주제','composition_mode':'longform','chapter_plan':chapters,'transcript':chosen,
        'timeline':cuts,'editing_style':{'name':'학습 편집법','rules':{}}}
  story={'summary':'주제','reason':'구성','context':'맥락','composition_mode':'longform',
         'chapter_plan':chapters,'independence_score':0,
         'ranges':[{'first':3,'last':3},{'first':0,'last':1}],
         'edit_decisions':[{'first':0,'last':1,'action':'REMOVE','reason':'확인'}]}
  review={'decision':'APPROVE','reason':'확인','kept_ranges':story['ranges'],
          'grounded_chapter_plan':chapters,'grounded_summary':'주제','grounded_context':'맥락',
          'removed_ranges':[{'first':0,'last':1}]}
  with patch('backend.episode_edit_worker.refine_story',return_value=story) as refine, \
       patch('backend.episode_edit_worker.review_edited_story',return_value=review):
   episode=edit_candidate(data,'model')['episode']
  self.assertEqual(refine.call_args.args[1]['ranges'],[{'first':2,'last':2},{'first':3,'last':3},{'first':0,'last':1}])
  self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(50,51),(0,10)])
  self.assertEqual(episode['metadata']['chapter_plan'][1]['source_ranges'],[{'start_sec':0,'end_sec':10}])
  self.assertEqual(episode['metadata']['edit_report'][0]['end_sec'],10)
 def test_context_repairs_missing_setup_without_selecting_whole_broadcast(self):
  rows=[{'start_sec':i*2,'end_sec':i*2+2,'text':str(i)} for i in range(100)]
  chosen,cuts=candidate_context(rows,[{'source_start_sec':10,'source_end_sec':14}])
  self.assertEqual([r['text'] for r in chosen],['4','5','6','7'])
  self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in cuts],[(8,16)])
 def test_context_does_not_join_distant_neighbors_without_a_retained_cut(self):
  rows=[{'start_sec':0,'end_sec':1,'text':'이전'},
        {'start_sec':50,'end_sec':51,'text':'사건'},
        {'start_sec':100,'end_sec':101,'text':'이후'}]
  chosen,cuts=candidate_context(rows,[{'source_start_sec':50,'source_end_sec':51}])
  self.assertEqual(chosen,rows)
  self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in cuts],[(0,1),(50,51),(100,101)])
  _,continuous=candidate_context(rows,[{'source_start_sec':0,'source_end_sec':101}])
  self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in continuous],[(0,101)])
 def test_replace_only_selected_plan_and_preserve_old_plan_for_review(self):
  with tempfile.TemporaryDirectory() as directory:
   db=Database(Path(directory)/'test.db')
   project=db.create_project({'file_path':'source.mkv'})
   with db.connect() as c:
    c.execute('UPDATE projects SET duration_sec=20 WHERE project_id=?',(project['project_id'],))
   def episode(e,start,end):
    return {'episode_id':e,'target_type':'LONG','planned_duration_sec':end-start,'timeline':[{'source_start_sec':start,'source_end_sec':end,'pacing_mode':'KEEP','scene_role':'사건'}]}
   db.import_analysis(project['project_id'],{'episodes':[episode('one',0,10),episode('two',10,20)]})
   other=db.get_timeline('two')
   db.replace_episode_edit('one',episode('one',2,5))
   self.assertEqual(db.get_timeline('two'),other)
   self.assertEqual(db.get_timeline('one')[0]['source_start_sec'],2)
   self.assertEqual(db.get_episode('one')['metadata']['previous_timeline'][0]['source_start_sec'],0)
   with self.assertRaises(ValueError):db.replace_episode_edit('one',episode('one',19,30))
   self.assertEqual(db.get_timeline('one')[0]['source_start_sec'],2)
 def test_forced_path_is_not_mistaken_for_acoustic_agreement(self):
  e=np.log([[.9,.1],[.9,.1]])
  self.assertFalse(acoustically_supported(e,[1],align_tokens(e,[1],0)))
 def test_reedit_replans_learned_effects_on_new_cuts_and_preserves_them_in_database(self):
  data={'title':'후보','timeline':[{'source_start_sec':0,'source_end_sec':8}],
        'reviewed_editing_examples':[{'instruction':'반응 다음 음악', 'alignment_scope':'partial_matches'}],
        'visual_evidence':[{'source_time_sec':1,'visible':'준비 장면','uncertain':''},
                           {'source_time_sec':3,'visible':'제외 장면','uncertain':''},
                           {'source_time_sec':7,'visible':'결과 장면','uncertain':'순간 불명'}],
        'transcript':[{'start_sec':i*2,'end_sec':i*2+2,'text':str(i)} for i in range(4)],
        'editing_style':{'name':'선택한 편집법','rules':{'audio':'결말에 음악','framing':'결말 강조'},
                         'render_settings':{'bgm_path':'chosen.wav','bgm_gain_db':-8,
                          'bgm_fade_in_sec':.2,'bgm_fade_out_sec':.3,'transition_sec':.2,'zoom_ratio':1.2}}}
  story={'summary':'사건','reason':'결말','context':'준비에서 반응으로 이어지는 과정','independence_score':0,
         'ranges':[{'first':0,'last':0},{'first':3,'last':3}],
         'edit_decisions':[{'first':1,'last':2,'action':'REMOVE','reason':'반복'}]}
  review={'decision':'APPROVE','reason':'맥락 연결','kept_ranges':story['ranges']}
  decision={'music_ranges':[{'first_cut':1,'last_cut':1,'reason':'결말'}],
            'fade_in_cuts':[1],'fade_out_cuts':[],'zoom_cuts':[1]}
  with patch('backend.episode_edit_worker.refine_story',return_value=story) as refine, patch(
       'backend.episode_edit_worker.review_edited_story',return_value=review), patch(
       'backend.local_ai.chat',return_value=decision) as call:
   edited=edit_candidate(data,'model')['episode']
  self.assertEqual(refine.call_args.args[1]['selected_editing_rules'],data['editing_style']['rules'])
  self.assertEqual([c['dialogue'] for c in call.call_args.args[2]['cuts']],[['0'],['3']])
  self.assertEqual(call.call_args.args[2]['reviewed_editing_examples'],data['reviewed_editing_examples'])
  self.assertEqual([f['visible'] for f in call.call_args.args[2]['sampled_visual_evidence']],['준비 장면','결과 장면'])
  self.assertEqual(edited['metadata']['visual_evidence'],[data['visual_evidence'][0],data['visual_evidence'][2]])
  self.assertEqual(call.call_args.args[2]['episode_context']['required_context'],story['context'])
  with tempfile.TemporaryDirectory() as directory:
   db=Database(Path(directory)/'test.db')
   project=db.create_project({'file_path':'source.mkv'})
   with db.connect() as c:c.execute('UPDATE projects SET duration_sec=8 WHERE project_id=?',(project['project_id'],))
   edited['candidate_ids']=[]
   edited['metadata']['learning_effect_application']=[{'action':'PLANNED','reason':'이전 컷의 적용 판단'}]
   db.import_analysis(project['project_id'],{'episodes':[edited]})
   eid=edited['episode_id']
   db.replace_episode_edit(eid,edited)
   saved=db.get_episode(eid)['metadata']
   cue=saved['style_edit_plan']['music_cues'][0]
   self.assertEqual((cue['start_sec'],cue['end_sec']),(2,4))
   self.assertEqual(saved['style_edit_plan']['transitions'][0]['cut_index'],1)
   self.assertEqual(db.get_timeline(eid)[1]['visual_effect']['ratio'],1.2)
   edited['metadata'].pop('style_edit_plan')
   edited['metadata'].pop('learning_effect_application')
   edited['metadata'].pop('visual_evidence')
   db.replace_episode_edit(eid,edited)
   self.assertNotIn('style_edit_plan',db.get_episode(eid)['metadata'])
   self.assertNotIn('style_name',db.get_episode(eid)['metadata'])
   self.assertNotIn('learning_effect_application',db.get_episode(eid)['metadata'])
   self.assertNotIn('visual_evidence',db.get_episode(eid)['metadata'])
 def test_rejected_candidate_is_normal_no_content(self):
  data={'title':'후보','timeline':[{'source_start_sec':0,'source_end_sec':8}], 'transcript':[{'start_sec':0,'end_sec':2,'text':'반복'}]}
  with patch('backend.episode_edit_worker.refine_story',return_value={'ranges':[]}):
   self.assertEqual(edit_candidate(data,'model')['decision'],'NO_CONTENT')
 def test_actual_removed_dialogue_does_not_enter_timeline(self):
  data={'title':'후보','timeline':[{'source_start_sec':0,'source_end_sec':8}], 'transcript':[{'start_sec':i*2,'end_sec':i*2+2,'text':str(i)} for i in range(4)]}
  story={'summary':'사건','reason':'결말','independence_score':0,'ranges':[{'first':0,'last':0},{'first':3,'last':3}], 'edit_decisions':[{'first':1,'last':2,'action':'REMOVE','reason':'중복 설명'}]}
  review={'decision':'APPROVE','reason':'맥락 연결','kept_ranges':story['ranges']}
  with patch('backend.episode_edit_worker.refine_story',return_value=story),patch('backend.episode_edit_worker.review_edited_story',return_value=review):
   result=edit_candidate(data,'model')
  self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in result['episode']['timeline']],[(0,2),(6,8)])
  self.assertEqual(result['episode']['metadata']['basic_edit_version'],4)
if __name__=='__main__':unittest.main()

