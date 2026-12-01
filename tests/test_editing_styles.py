import tempfile
import json
import os
import threading
import unittest
from unittest.mock import patch
from pathlib import Path
from backend.database import Database
from backend.editing_styles import export_style_library, save_style, selected_style, list_styles, validate_style, update_style
from backend.subtitles import write_ass_subtitles, SubtitleError


class EditingStylesTest(unittest.TestCase):
    def test_older_example_without_alignment_provenance_does_not_claim_a_complete_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            record={'human_reviewed':True,
                    'discarded_cuts':[{'source_start_sec':3,'source_end_sec':5,'reason':'초안'}]}
            unknown=db.save_source_output_pair('old','output',record)
            partial=db.save_source_output_pair('speech','output',
                {**record,'alignment_basis':'speech_similarity_reviewed'})
            style=save_style(db,{'name':'이전 편집법','category':'방송',
                                  'pair_ids':[unknown['pair_id'],partial['pair_id']]})
            selected={item['pair_id']:item for item in db.reviewed_editing_examples(style)}
            self.assertEqual(selected[unknown['pair_id']]['alignment_scope'],'unknown')
            self.assertEqual(selected[partial['pair_id']]['alignment_scope'],'partial_matches')
            self.assertNotIn('discarded_cuts',selected[unknown['pair_id']])
            self.assertNotIn('discarded_cuts',selected[partial['pair_id']])
            self.assertEqual(next(p for p in db.list_source_output_pairs()
                                  if p['pair_id']==unknown['pair_id'])['selection_analysis'],record)
            raw={'pair_id':'old snapshot','discarded_cuts':record['discarded_cuts']}
            cleaned=db.reviewed_editing_examples({'reviewed_editing_examples':[raw]})[0]
            self.assertEqual(cleaned['alignment_scope'],'unknown')
            self.assertNotIn('discarded_cuts',cleaned)
            self.assertNotIn('alignment_scope',raw)

    def test_reviewed_cut_relationships_reach_editing_without_inventing_partial_deletions(self):
        from backend.learning import analyze_source_output
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            cuts=[{'source_start_sec':1,'source_end_sec':3,'pacing_mode':'KEEP',
                   'scene_role':'준비','visual_effect':{'type':'zoom','ratio':1.1}},
                  {'source_start_sec':2,'source_end_sec':4,'pacing_mode':'KEEP','scene_role':'연결'},
                  {'source_start_sec':5,'source_end_sec':6,'pacing_mode':'CUT',
                   'scene_role':'중복','pacing_reason':'명시적으로 제외'}]
            observed=analyze_source_output(10,cuts)
            full=db.save_source_output_pair('source','output',
                {**observed,'human_reviewed':True,'alignment_scope':'edit_timeline'})
            partial=db.save_source_output_pair('source2','output2',
                {**observed,'human_reviewed':True,'alignment_scope':'partial_matches'})
            style=save_style(db,{'name':'검수한 편집법','category':'방송',
                'pair_ids':[full['pair_id'],partial['pair_id']]})
            project=db.create_project({'file_path':'new.mp4'})['project_id']
            db.run_options(project,{'editing_style_id':style['style_id']})
            examples={item['pair_id']:item for item in db.analysis_input(project)['reviewed_editing_examples']}
            for identity in (full['pair_id'],partial['pair_id']):
                self.assertEqual(examples[identity]['repeated_sources'],observed['repeated_sources'])
                self.assertIn('겹침',examples[identity]['repetition_limitation'])
                self.assertEqual(examples[identity]['emphasized_cuts'],observed['emphasized_cuts'])
            self.assertEqual(examples[full['pair_id']]['discarded_cuts'],observed['discarded_cuts'])
            self.assertNotIn('discarded_cuts',examples[partial['pair_id']])
            snapshot=json.loads((Path(directory)/'editing-styles.json').read_text(encoding='utf-8'))[0]
            imported={item['pair_id']:item for item in db.reviewed_editing_examples(snapshot)}
            self.assertEqual(imported,examples)
            # A prior snapshot may contain unsupported partial CUT records.
            raw={'alignment_scope':'partial_matches','discarded_cuts':observed['discarded_cuts']}
            cleaned=db.reviewed_editing_examples({'reviewed_editing_examples':[raw]})[0]
            self.assertNotIn('discarded_cuts',cleaned)
            self.assertIn('discarded_cuts',raw)

    def test_export_cannot_replace_a_newer_profile_with_an_older_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            style=save_style(db,{'name':'이전 이름','category':'게임'})
            paused=threading.Event(); release=threading.Event(); writer_started=threading.Event()
            writer_done=threading.Event(); failures=[]
            replace=os.replace

            def controlled_replace(source, destination):
                if threading.current_thread().name == 'older-export':
                    paused.set()
                    if not release.wait(5): raise RuntimeError('내보내기 검사 시간 초과')
                replace(source,destination)

            def old_export():
                try: export_style_library(db)
                except Exception as error: failures.append(error)

            def update():
                try:
                    writer_started.set()
                    update_style(db,style['style_id'],{'name':'새 이름'})
                    writer_done.set()
                except Exception as error: failures.append(error)

            with patch('backend.editing_styles.os.replace',side_effect=controlled_replace):
                older=threading.Thread(target=old_export,name='older-export')
                writer=threading.Thread(target=update,name='profile-update')
                older.start()
                try:
                    self.assertTrue(paused.wait(5))
                    writer.start()
                    self.assertTrue(writer_started.wait(5))
                    self.assertFalse(writer_done.wait(.1))
                    self.assertEqual(list_styles(db)[0]['name'],'이전 이름')
                finally:
                    release.set()
                    older.join(5)
                    if writer.ident: writer.join(5)
            self.assertFalse(older.is_alive())
            self.assertFalse(writer.is_alive())
            self.assertEqual(failures,[])
            self.assertTrue(writer_done.is_set())
            exported=json.loads((Path(directory)/'editing-styles.json').read_text(encoding='utf-8'))
            self.assertEqual(exported[0]['name'],'새 이름')
            self.assertEqual(list(Path(directory).glob('.editing-styles.json.*.tmp')),[])

    def test_failed_export_preserves_shared_library_and_removes_its_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            save_style(db,{'name':'편집법','category':'게임'})
            library=Path(directory)/'editing-styles.json'
            previous=library.read_bytes()
            with patch('backend.editing_styles.os.replace',side_effect=OSError('쓰기 실패')):
                with self.assertRaisesRegex(OSError,'쓰기 실패'):
                    export_style_library(db)
            self.assertEqual(library.read_bytes(),previous)
            self.assertEqual(list(Path(directory).glob('.editing-styles.json.*.tmp')),[])

    def test_snapshot_sends_only_selected_provenance_checked_examples_to_next_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'editor.db')
            project=db.create_project({'file_path':'new.mp4'})['project_id']
            match={'source_start_sec':20,'source_end_sec':22,'output_start_sec':0,'output_end_sec':2}
            old={'source_start_sec':70,'source_end_sec':72,'output_start_sec':0,'output_end_sec':2}
            observation={'kind':'framing','description':'화면','source_comparison':{
                'status':'reviewed_match_estimated_time','match':old,'source_time_sec':71}}
            kept={'pair_id':'keep','instruction':'내용 흐름','reviewed_matches':[match],
                  'style_observations':[observation]}
            excluded={'pair_id':'excluded','instruction':'더 이상 사용하지 않음'}
            snapshot={'name':'내 편집법','category':'방송','rules':{'pacing':'흐름 유지'},
                'evidence':{'analysis':'미검토 자료'},'excluded_pair_ids':['excluded'],
                'reviewed_editing_examples':[kept,excluded]}
            db.run_options(project,{'editing_style_snapshot':snapshot})
            for context in (None,(snapshot,db.reviewed_editing_examples(snapshot))):
                result=db.analysis_input(project,editing_context=context)
                self.assertEqual(result['editing_style']['rules'],{'pacing':'흐름 유지'})
                self.assertNotIn('reviewed_editing_examples',result['editing_style'])
                self.assertNotIn('evidence',result['editing_style'])
                self.assertEqual([item['pair_id'] for item in result['reviewed_editing_examples']],['keep'])
                comparison=result['reviewed_editing_examples'][0]['style_observations'][0]['source_comparison']
                self.assertEqual(comparison['status'],'unreviewed_match')
                self.assertNotIn('source_time_sec',comparison)
            self.assertEqual(snapshot['reviewed_editing_examples'][0]['style_observations'][0]
                             ['source_comparison']['source_time_sec'],71)

    def test_new_bgm_must_contain_audio_while_existing_profile_remains_usable(self):
        from backend.media import MediaProbeError
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'test.db');music=root/'music.mp4';music.write_bytes(b'file')
            settings={'bgm_path':str(music),'bgm_gain_db':-8,'bgm_fade_in_sec':0,'bgm_fade_out_sec':0}
            value={'name':'편집법','category':'게임','render_settings':settings}
            with patch('backend.media.probe_sound_effect',side_effect=MediaProbeError('오디오 없음')):
                with self.assertRaisesRegex(ValueError,'BGM의 오디오'):
                    save_style(db,value)
                self.assertEqual(list_styles(db),[])
            with patch('backend.media.probe_sound_effect',return_value={'duration_sec':12}) as probe:
                saved=save_style(db,value)
                probe.assert_called_once_with(str(music))
            with patch('backend.media.probe_sound_effect',side_effect=AssertionError('기존 설정 재검사 금지')):
                updated=update_style(db,saved['style_id'],{'rules':{'pacing':'대화 흐름 유지'},
                                                           'render_settings':settings})
                self.assertEqual(updated['render_settings']['bgm_path'],str(music))
                self.assertEqual(save_style(db,updated)['style_id'],saved['style_id'])
            with patch('backend.media.probe_sound_effect',side_effect=MediaProbeError('오디오 없음')):
                with self.assertRaisesRegex(ValueError,'BGM의 오디오'):
                    update_style(db,saved['style_id'],{'render_settings':{**settings,'bgm_gain_db':-9}})

    def test_correcting_style_excludes_bad_example_without_leaking_it_to_default_editing(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            pairs=[db.save_source_output_pair(str(i),'output',{'human_reviewed':True,'editing_instruction':text})
                   for i,text in enumerate(('유지할 예시','잘못 확인한 예시','다른 편집법 예시'))]
            style=save_style(db,{'name':'내 편집법','category':'게임','rules':{'pacing':'기존 규칙'},
                                'pair_ids':[p['pair_id'] for p in pairs[:2]],'pair_id':pairs[1]['pair_id']})
            other=save_style(db,{'name':'다른 편집법','category':'게임','rules':{},'pair_id':pairs[2]['pair_id']})
            updated=update_style(db,style['style_id'],{'rules':{'pacing':'수정된 규칙'},'pair_ids':[pairs[0]['pair_id']],
                                                    'subtitle_style':None,'render_settings':{}})
            self.assertEqual(updated['rules'],{'pacing':'수정된 규칙'})
            self.assertEqual([e['instruction'] for e in db.reviewed_editing_examples(updated)],['유지할 예시'])
            self.assertEqual(len(db.reviewed_editing_examples(updated,include_excluded=True)),2)
            self.assertEqual(db.reviewed_editing_examples(None),[])
            exported=json.loads((Path(directory)/'editing-styles.json').read_text(encoding='utf-8'))
            exported=next(s for s in exported if s['style_id']==style['style_id'])
            self.assertEqual([e['instruction'] for e in exported['reviewed_editing_examples']],['유지할 예시'])
            with self.assertRaises(ValueError):update_style(db,style['style_id'],{'pair_ids':[pairs[2]['pair_id']]})
            self.assertEqual(next(s for s in list_styles(db) if s['style_id']==style['style_id']),updated)
            restored=update_style(db,style['style_id'],{'pair_ids':[p['pair_id'] for p in pairs[:2]]})
            self.assertEqual(len(db.reviewed_editing_examples(restored)),2)
            self.assertEqual(len(db.reviewed_editing_examples(other)),1)

    def test_learned_caption_resolution_scales_in_generated_subtitle(self):
        from backend.subtitles import default_subtitle_style, scale_subtitle_style
        style={**default_subtitle_style(),'font_size':54,'margin_v':108,'margin_l':480,'margin_r':480,
               'reference_width':1920,'reference_height':1080,'fade_in_ms':120}
        scaled=scale_subtitle_style(style,1280,720)
        self.assertEqual((scaled['font_size'],scaled['margin_v'],scaled['margin_l']),(36,72,320))
        self.assertEqual(scaled['fade_in_ms'],120)
        with tempfile.TemporaryDirectory() as directory:
            path=write_ass_subtitles([{'start_sec':0,'end_sec':1,'text':'확인'}],style,Path(directory)/'out.ass',1,width=1280,height=720)
            content=Path(path).read_text(encoding='utf-8-sig')
            self.assertIn('Malgun Gothic,36,',content)
            self.assertIn('320,320,72,',content)
        with self.assertRaises(ValueError):
            validate_style({'name':'test','category':'test','subtitle_style':{**style,'reference_height':0}})

    def test_portrait_sample_reference_scales_position_for_another_output_size(self):
        from backend.subtitles import default_subtitle_style
        style={**default_subtitle_style(),'font_name':'선택 폰트','font_size':85,'margin_v':170,
               'position_x':480,'position_y':1365,'reference_width':960,'reference_height':1706}
        with tempfile.TemporaryDirectory() as directory:
            path=write_ass_subtitles([{'start_sec':0,'end_sec':1,'text':'확인'}],style,
                                    Path(directory)/'portrait.ass',1,width=1080,height=1920)
            content=Path(path).read_text(encoding='utf-8-sig')
            self.assertIn('선택 폰트,96,',content)
            self.assertIn(r'\pos(540,1536)',content)

    def test_exported_style_carries_its_own_reviewed_examples_into_editor_database(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'desktop.db')
            first=db.save_source_output_pair('source','output',{'human_reviewed':True,'editing_instruction':'준비 뒤 반응'})
            other=db.save_source_output_pair('other','other-output',{'human_reviewed':True,'editing_instruction':'다른 채널'})
            style=save_style(db,{'name':'선택한 편집법','category':'게임','rules':{},'pair_id':first['pair_id']})
            save_style(db,{'name':'다른 편집법','category':'게임','rules':{},'pair_id':other['pair_id']})
            exported=json.loads((Path(directory)/'editing-styles.json').read_text(encoding='utf-8'))
            snapshot=next(s for s in exported if s['style_id']==style['style_id'])
            editor=Database(Path(directory)/'editor.db')
            project=editor.create_project({'file_path':'new.mp4'})['project_id']
            editor.run_options(project,{'editing_style_snapshot':snapshot})
            examples=editor.analysis_input(project)['reviewed_editing_examples']
            self.assertEqual([item['instruction'] for item in examples],['준비 뒤 반응'])
            self.assertEqual(editor.list_source_output_pairs(),[])

    def test_explicit_selection_clears_snapshot_but_other_options_preserve_it(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            style=save_style(db,{'name':'새 편집법','category':'게임','rules':{}})
            project=db.create_project({'file_path':'source.mp4','name':'test'})['project_id']
            snapshot={'name':'이전 편집법','category':'게임','rules':{}}
            db.run_options(project,{'editing_style_snapshot':snapshot})
            db.run_options(project,{'render':True})
            self.assertEqual(selected_style(db,project)['name'],'이전 편집법')
            db.run_options(project,{'editing_style_id':style['style_id']})
            self.assertEqual(selected_style(db,project)['name'],'새 편집법')
            db.run_options(project,{'editing_style_snapshot':snapshot})
            db.run_options(project,{'editing_style_id':None})
            self.assertIsNone(selected_style(db,project))

    def test_category_selection_isolates_rules_and_library_is_shared(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            a=save_style(db,{'name':'A 편집법','category':'게임','rules':{'audio':'반응 다음 음악'}})
            b=save_style(db,{'name':'B 편집법','category':'리뷰','rules':{'subtitle':'위쪽 자막'}})
            project=db.create_project({'file_path':'source.mp4','name':'test'})
            db.run_options(project['project_id'],{'editing_style_id':a['style_id']})
            self.assertEqual(db.analysis_input(project['project_id'])['editing_style']['name'],'A 편집법')
            self.assertNotIn('subtitle',selected_style(db,project['project_id'])['rules'])
            self.assertTrue((Path(directory)/'editing-styles.json').is_file())
            self.assertEqual(len(list_styles(db)),2)
            editor=Database(Path(directory)/'editor.db')
            p=editor.create_project({'file_path':'source.mp4','name':'editor'})
            editor.run_options(p['project_id'],{'editing_style_snapshot':b})
            self.assertEqual(editor.analysis_input(p['project_id'])['editing_style']['category'],'리뷰')

    def test_confirmed_subtitle_position_font_and_size_reach_output(self):
        with tempfile.TemporaryDirectory() as directory:
            style={'font_name':'Malgun Gothic','font_size':42,'margin_v':32,'margin_l':12,'margin_r':16,
                   'primary_color':'&H0000FFFF','outline_color':'&H00000000','alignment':8,
                   'outline':3,'shadow':1,'bold':True}
            path=write_ass_subtitles([{'start_sec':0,'end_sec':1,'text':'테스트'}],style,Path(directory)/'out.ass',1)
            output=Path(path).read_text(encoding='utf-8-sig')
            self.assertIn('Malgun Gothic,42,&H0000FFFF,&H00000000,-1',output)
            self.assertIn(',3.0,1.0,8,12,16,32,1',output)
            with self.assertRaises(SubtitleError):
                validate_style({'name':'bad','category':'test','rules':{},'subtitle_style':{**style,'font_name':'bad\n[Events]'}})

    def test_unknown_selected_style_fails_instead_of_using_other_creators(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'db')
            project=db.create_project({'file_path':'source.mp4','name':'test'})
            db.run_options(project['project_id'],{'editing_style_id':'missing'})
            with self.assertRaises(ValueError): selected_style(db,project['project_id'])
