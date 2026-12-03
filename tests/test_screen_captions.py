"""Reaction/explanation captions learned from finished videos and written into new edits (C6)."""
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import reference_learning as rl
from backend import reference_style as rs
from backend.local_ai import apply_editing_style, screen_caption_choices, style_cut_evidence
from backend.subtitles import AssStyle, screen_caption_cues, write_ass_subtitles


def style_with_screen(per_minute=2.0, rules=None, own_subtitle=None):
    other = {'per_minute': per_minute, 'band': 'top', 'center_x': 0.8, 'top': 0.06, 'glyph_height_ratio': 0.05,
             'characters': {'median': 4, 'p90': 6}, 'duration_sec': {'median': 1.2},
             'look': {'kind': 'outline', 'fill_color': '#FFFF00', 'outline_color': '#000000', 'outline_px': 5},
             'entrance': {'kind': 'pop', 'share': 1.0, 'measured': 6, 'duration_sec': 0.2, 'start_scale': 0.5},
             'examples': ['헉!', 'ㅋㅋㅋ', 'K', '당황', '7']}
    style = {'name': '○○님', 'category': '게임', 'rules': rules or {},
             'reference_learning': [{'video': {'height': 1080, 'read_height': 1080},
                                     'parts': {'captions': {'other_captions': other}}}]}
    if own_subtitle:
        style['subtitle_style'] = own_subtitle
    return style


class MeasureTests(unittest.TestCase):
    def test_caption_groups_keep_text_examples(self):
        tracks = [{'start_sec': index, 'end_sec': index + 1.0, 'text': text, 'box': [10, 10, 60, 30], 'look': {}}
                  for index, text in enumerate(['헉!', '헉!', 'ㅋㅋ  ㅋ', '당황'])]
        summary = rs.caption_group_summary(tracks, 60.0, 1920, 1080)
        self.assertEqual(summary['examples'], ['헉!', 'ㅋㅋ ㅋ', '당황'])


class LearnTests(unittest.TestCase):
    def test_learned_screen_captions_use_the_measured_look_and_place(self):
        used = rl.apply(style_with_screen())
        screen = used['learned_from_videos']['screen_captions']
        self.assertEqual((screen['per_minute'], screen['max_characters'], screen['duration_sec']), (2.0, 7, 1.2))
        self.assertEqual(screen['examples'], ['헉!', 'ㅋㅋㅋ', '당황'])
        self.assertEqual(screen['min_gap_sec'], 15.0)       # half the average spacing at 2 a minute
        look = screen['style']
        # Top band, right third: anchored top-right; pop entrance like the measured captions.
        self.assertEqual((look['alignment'], look['primary_color'], look['animation']), (9, '&H0000FFFF', 'pop'))
        self.assertNotIn('max_phrase_characters', look)
        AssStyle.from_dict(look)
        self.assertIn('학습한 화면 자막', used['rules'])
        self.assertIn('헉!', used['rules']['학습한 화면 자막'])
        self.assertTrue(any('화면 자막(리액션·설명 글자): 효과 기획 AI가' in line for line in rl.describe(style_with_screen())))

    def test_rare_or_overridden_screen_captions_are_not_made(self):
        self.assertNotIn('screen_captions', rl.apply(style_with_screen(per_minute=0.1)).get('learned_from_videos', {}))
        own = style_with_screen(rules={'학습한 화면 자막': '화면 자막은 쓰지 않는다.'})
        self.assertNotIn('screen_captions', rl.apply(own)['learned_from_videos'])
        self.assertTrue(any('직접 쓴 규칙이 있어 자동으로 만들지 않습니다' in line for line in rl.describe(own)))


class ChoiceTests(unittest.TestCase):
    cuts = [{'source_start_sec': 0.0, 'source_end_sec': 4.0}, {'source_start_sec': 10.0, 'source_end_sec': 14.0}]
    rows = [{'start_sec': 1.0, 'end_sec': 2.5, 'text': '다람쥐가 갑자기 나타났어요'},
            {'start_sec': 11.0, 'end_sec': 12.0, 'text': '레벨 3 클리어했어요'}]
    setting = {'max_characters': 8}

    def evidence(self):
        return style_cut_evidence(self.cuts, [4.0, 4.0], self.rows, {})

    def choose(self, *items):
        chosen, refused = screen_caption_choices(list(items), self.evidence(), self.setting)
        return chosen, refused

    def test_grounded_reactions_and_explanations_are_kept(self):
        chosen, refused = self.choose(
            {'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!', 'reason': '다람쥐가 나타나 놀람'},
            {'cut_index': 1, 'anchor_index': 0, 'kind': 'explanation', 'text': '레벨 3 클리어', 'reason': "'레벨 3 클리어했어요'를 짧게 정리"})
        self.assertEqual([(item['text'], item['kind'], item['source_start_sec']) for item in chosen],
                         [('헉!', 'reaction', 1.0), ('레벨 3 클리어', 'explanation', 11.0)])
        self.assertEqual(refused, [])
        # A word with a particle in the speech ('다람쥐가') still grounds '다람쥐 등장'.
        self.assertEqual(self.choose({'cut_index': 0, 'anchor_index': 0, 'kind': 'explanation', 'text': '다람쥐 등장',
                                      'reason': '다람쥐가 나타남'})[0][0]['text'], '다람쥐 등장')

    def test_made_up_or_badly_placed_captions_are_refused(self):
        bad = [({'cut_index': 1, 'anchor_index': 0, 'kind': 'explanation', 'text': '레벨 30', 'reason': '이유'},
                '그 컷의 대사·화면 설명에 없는 숫자·영어 낱말'),   # '3' was said, not '30'
               ({'cut_index': 0, 'anchor_index': 0, 'kind': 'explanation', 'text': '고양이 등장', 'reason': '이유'},
                '그 컷의 대사·화면 설명에 있는 말이 없는 설명'),
               ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': 'OMG', 'reason': '이유'},
                '한국어 글자가 아님'),            # the learned examples have no Latin-only caption
               ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': 'GG 헉', 'reason': '이유'},
                '그 컷의 대사·화면 설명에 없는 숫자·영어 낱말'),
               ({'cut_index': 1, 'anchor_index': 0, 'kind': 'reaction', 'text': '레벨 3', 'reason': '이유'}, '리액션에 숫자'),
               ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '너무너무너무놀랐다', 'reason': '이유'}, '8자보다 김'),
               ({'cut_index': 0, 'anchor_index': 5, 'kind': 'reaction', 'text': '헉', 'reason': '이유'}, '그 컷에 없는 기준 번호'),
               ({'cut_index': 7, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉', 'reason': '이유'}, '없는 컷 번호'),
               ({'cut_index': 0, 'anchor_index': 0, 'kind': 'title', 'text': '헉', 'reason': '이유'}, '종류·글자·이유 중 빠진 것이 있음'),
               ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉', 'reason': ' '}, '종류·글자·이유 중 빠진 것이 있음'),
               ('헉', '컷·기준 번호가 없음')]
        for item, why in bad:
            # A refused caption is listed with why; it does not fail the edit.
            self.assertEqual(self.choose(item), ([], [{'text': item['text'] if isinstance(item, dict) else '', 'why': why}]),
                             msg=item)
        # Several in one cut are fine when they are apart; too close, the later one is left out.
        rows = [{'start_sec': 1.0, 'end_sec': 2.0, 'text': '다람쥐'}, {'start_sec': 3.0, 'end_sec': 4.0, 'text': '고양이'},
                {'start_sec': 9.0, 'end_sec': 10.0, 'text': '토끼'}]
        long_cut = style_cut_evidence([{'source_start_sec': 0.0, 'source_end_sec': 12.0}], [12.0], rows, {})
        chosen, refused = screen_caption_choices(
            [{'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉', 'reason': '다람쥐에 놀람'},
             {'cut_index': 0, 'anchor_index': 1, 'kind': 'reaction', 'text': '오', 'reason': '고양이에 감탄'},
             {'cut_index': 0, 'anchor_index': 2, 'kind': 'reaction', 'text': '와', 'reason': '토끼에 감탄'}],
            long_cut, {'max_characters': 8, 'min_gap_sec': 5.0})
        self.assertEqual(([item['text'] for item in chosen], refused),
                         (['헉', '와'], [{'text': '오', 'why': '다른 화면 자막과 5초 안으로 붙음'}]))
        # With Latin-only captions among the learned examples, a Latin reaction is fine if it was said.
        said = style_cut_evidence(self.cuts, [4.0, 4.0], [{'start_sec': 1.0, 'end_sec': 2.0, 'text': 'OMG 진짜'}], {})
        self.assertEqual(screen_caption_choices([{'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': 'OMG',
                                                  'reason': 'OMG 진짜에 놀람'}], said, {'max_characters': 8, 'examples': ['LOL']})[0][0]['text'],
                         'OMG')
        # Korean only otherwise: a small model wrote its reason in Chinese.
        for item, why in (({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '哇', 'reason': '놀람'}, '한국어 글자가 아님'),
                          ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!', 'reason': '反应'}, '이유가 한국어가 아님'),
                          ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': 'wow', 'reason': '놀람'}, '한국어 글자가 아님'),
                          # A reason that fits any moment: a small model copied the examples onto the first lines.
                          ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!', 'reason': '반응을 표현'},
                           '이유가 그 순간의 대사·화면과 맞지 않음'),
                          # Only a filler word in common, or another line quoted (the second cut's).
                          ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!', 'reason': '이런 반응을 표현'},
                           '이유가 그 순간의 대사·화면과 맞지 않음'),
                          ({'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!',
                            'reason': "'레벨 3 클리어했어요'에 나타났어요 하고 놀람"}, '이유가 그 순간의 대사·화면과 맞지 않음')):
            self.assertEqual(self.choose(item)[1], [{'text': item['text'], 'why': why}])
        with self.assertRaises(ValueError):
            screen_caption_choices('헉', self.evidence(), self.setting)

    def test_people_named_with_a_title_must_be_named_in_the_episode(self):
        rows = [{'start_sec': 1.0, 'end_sec': 2.5, 'text': '민수야 다람쥐가 나타났어'},
                {'start_sec': 11.0, 'end_sec': 12.0, 'text': '레벨 3 클리어했어요 선생님'}]
        evidence = style_cut_evidence(self.cuts, [4.0, 4.0], rows, {})
        setting = {'max_characters': 12}

        def why(cut, text, reason):
            return screen_caption_choices([{'cut_index': cut, 'anchor_index': 0, 'kind': 'explanation', 'text': text,
                                            'reason': reason}], evidence, setting)[1]
        # An invented name used to pass because '다람쥐' was said in the same cut.
        self.assertEqual(why(0, '지훈님 다람쥐 발견', '다람쥐가 나타남'),
                         [{'text': '지훈님 다람쥐 발견', 'why': '이 영상의 대사·화면 설명에 없는 사람 이름·호칭(“지훈님”)'}])
        self.assertEqual(why(0, '지훈 형의 다람쥐', '다람쥐가 나타남')[0]['why'],
                         '이 영상의 대사·화면 설명에 없는 사람 이름·호칭(“지훈 형의”)')
        # A name said anywhere in the episode is fine, also in another cut; titles alone are not names.
        self.assertEqual(why(0, '민수씨 다람쥐 발견', '다람쥐가 나타남'), [])
        self.assertEqual(why(1, '민수형 레벨 3 클리어', "'레벨 3 클리어했어요'를 정리"), [])
        self.assertEqual(why(1, '선생님 레벨 3 클리어', "'레벨 3 클리어했어요'를 정리"), [])
        self.assertEqual(why(0, '우리 형 다람쥐 발견', '다람쥐가 나타남'), [])
        # Reactions are checked too, and a name in a picture description counts.
        self.assertEqual(screen_caption_choices([{'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction',
                                                  'text': '지훈언니 최고', 'reason': '다람쥐가 나타나 감탄'}],
                                                evidence, setting)[1][0]['why'],
                         '이 영상의 대사·화면 설명에 없는 사람 이름·호칭(“지훈언니”)')
        seen = style_cut_evidence(self.cuts, [4.0, 4.0], rows, {'visual_evidence': [
            {'source_time_sec': 1.5, 'visible': '지훈 이름표를 단 사람이 다람쥐를 봄'}]})
        self.assertEqual(screen_caption_choices([{'cut_index': 0, 'anchor_index': 0, 'kind': 'explanation',
                                                  'text': '지훈님 다람쥐 발견', 'reason': '다람쥐가 나타남'}],
                                                seen, setting)[1], [])

    def test_effect_planner_offers_and_stores_screen_captions(self):
        style = rl.apply(style_with_screen(per_minute=6.0))
        manifest = {'episodes': [{'metadata': {}, 'timeline': [dict(cut) for cut in self.cuts]}]}
        seen = {}

        def chat(model, instruction, payload, schema=None, **_):
            seen.update(payload=payload, schema=schema, instruction=instruction)
            return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                    'screen_captions': [{'cut_index': 0, 'anchor_index': 0, 'kind': 'reaction', 'text': '헉!',
                                         'reason': '다람쥐가 갑자기 나타남'},
                                        {'cut_index': 1, 'anchor_index': 0, 'kind': 'explanation', 'text': '레벨 9',
                                         'reason': '결과'}]}
        with patch('backend.local_ai.chat', side_effect=chat):
            apply_editing_style('model', manifest, self.rows, style, [], 30.0, 20.0)
        offered = seen['payload']['available_settings']['screen_captions']
        self.assertEqual((offered['examples'], offered['min_gap_sec']), (['헉!', 'ㅋㅋㅋ', '당황'], 5.0))
        self.assertNotIn('style', offered)
        # Two cuts of 4 s = 8 s of output: 6 per minute allows at most one.
        self.assertEqual(seen['schema']['properties']['screen_captions']['maxItems'], 1)
        self.assertIn('never invent names, numbers', seen['instruction'])
        plan = manifest['episodes'][0]['metadata']['style_edit_plan']
        self.assertEqual(plan['screen_captions'], [{'text': '헉!', 'kind': 'reaction', 'reason': '다람쥐가 갑자기 나타남',
                                                    'source_start_sec': 1.0}])
        # The made-up number is left out and recorded; the rest of the plan stands.
        self.assertEqual(plan['screen_captions_refused'],
                         [{'text': '레벨 9', 'why': '그 컷의 대사·화면 설명에 없는 숫자·영어 낱말'}])


class RenderTests(unittest.TestCase):
    def test_screen_captions_follow_the_output_clock_and_get_their_own_style(self):
        cuts = [{'sequence_order': 0, 'source_start_sec': 0.0, 'source_end_sec': 4.0, 'pacing_mode': 'KEEP'},
                {'sequence_order': 1, 'source_start_sec': 4.0, 'source_end_sec': 9.0, 'pacing_mode': 'CUT'},
                {'sequence_order': 2, 'source_start_sec': 10.0, 'source_end_sec': 14.0, 'pacing_mode': 'KEEP'}]
        items = [{'text': '헉!', 'kind': 'reaction', 'source_start_sec': 1.0},
                 {'text': '레벨 3 클리어', 'kind': 'explanation', 'source_start_sec': 13.5},
                 {'text': '버린 컷', 'kind': 'reaction', 'source_start_sec': 6.0}]
        placed = screen_caption_cues(cuts, items, 1.2)
        # 1.0 s stays at 1.0 s; 13.5 s is 3.5 s into the second kept cut (output 7.5 s), cut short at its end (8.0 s).
        self.assertEqual([(cue['text'], cue['start_sec'], cue['end_sec']) for cue in placed],
                         [('헉!', 1.0, 2.2), ('레벨 3 클리어', 7.5, 8.0)])
        speech = {'font_name': 'Malgun Gothic', 'font_size': 60, 'primary_color': '&H00FFFFFF',
                  'outline_color': '&H00000000', 'margin_v': 80, 'reference_width': 1920, 'reference_height': 1080}
        look = rl.apply(style_with_screen())['learned_from_videos']['screen_captions']['style']
        with tempfile.TemporaryDirectory() as folder:
            path = write_ass_subtitles([{'start_sec': 0.5, 'end_sec': 2.0, 'text': '다람쥐가'}], speech,
                                       Path(folder) / 'a.ass', 8.0, 1280, 720,
                                       screen_captions={'style': look, 'cues': placed})
            text = Path(path).read_text(encoding='utf-8-sig')
        self.assertRegex(text, r'Style: Screen,Malgun Gothic,\d+,&H0000FFFF,&H00000000,-1,')
        screen_lines = [line for line in text.splitlines() if line.startswith('Dialogue: 1,')]
        self.assertEqual(len(screen_lines), 2)
        self.assertIn(r'{\fscx50\fscy50\t(0,200,\fscx100\fscy100)}헉!', screen_lines[0])
        self.assertTrue(screen_lines[0].startswith('Dialogue: 1,0:00:01.00,0:00:02.20,Screen,reaction'))
        self.assertTrue(any(line.startswith('Dialogue: 0,') for line in text.splitlines()))

    def test_frame_clock_places_captions_on_whole_frames(self):
        cuts = [{'sequence_order': 0, 'source_start_sec': 0.0, 'source_end_sec': 1.01, 'pacing_mode': 'KEEP'},
                {'sequence_order': 1, 'source_start_sec': 5.0, 'source_end_sec': 8.0, 'pacing_mode': 'KEEP'}]
        placed = screen_caption_cues(cuts, [{'text': '오', 'kind': 'reaction', 'source_start_sec': 5.5}], 1.0,
                                     frame_rate=30)
        # The first cut holds 30 whole frames at 30 fps, so the second starts at 1.0 s, not 1.01 s.
        self.assertEqual((placed[0]['start_sec'], placed[0]['end_sec']), (1.5, 2.5))


class PendingRenderTests(unittest.TestCase):
    def test_a_saved_video_without_the_plan_is_marked_as_missing_screen_captions(self):
        from backend.database import Database
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root / 'db')
            project = db.create_project({'file_path': str(root / 'source.mp4')})['project_id']
            db.set_media_info(project, {'duration_sec': 20, 'audio_tracks': 1, 'frame_rate': 30})
            plan = {'screen_captions': [{'text': '헉!', 'kind': 'reaction', 'reason': '놀람', 'source_start_sec': 1.0}]}
            db.import_analysis(project, {'episodes': [{'episode_id': 'e', 'target_type': 'LONG', 'timeline': [
                {'source_start_sec': 1, 'source_end_sec': 3, 'pacing_mode': 'KEEP', 'scene_role': '준비'}],
                'metadata': {'title': '주제', 'style_edit_plan': plan}}]})
            output = root / 'e.mp4'
            output.write_bytes(b'video')
            db.complete_episode_render('e', str(output), {'subtitle_source': 'none'}, style_plan_applied=False)
            self.assertTrue(db.get_episode('e')['metadata']['style_effect_plan_pending_render'])


class OverlapTests(unittest.TestCase):
    speech = AssStyle(font_name='Malgun Gothic', font_size=60, primary_color='&H00FFFFFF', outline_color='&H00000000',
                      margin_v=80, margin_l=60, margin_r=60, outline=4, max_phrase_characters=24)

    def screen(self, **values):
        base = dict(font_name='Malgun Gothic', font_size=48, primary_color='&H0000FFFF', outline_color='&H00000000',
                    margin_v=90, margin_l=60, margin_r=60, outline=4)
        return AssStyle(**{**base, **values})

    def test_a_caption_on_the_speech_line_moves_just_above_it(self):
        from backend.subtitles import clear_of_speech
        moved = clear_of_speech(self.screen(alignment=2), self.speech, 1920, 1080)
        # One speech line (24 × 60 px fits 1800 px): 80 + 72 + 8 outline, then a 12 px gap.
        self.assertEqual(moved.margin_v, 172)
        # Positioned (sliding) captions move by their position instead.
        slid = clear_of_speech(self.screen(alignment=2, position_x=960, position_y=990), self.speech, 1920, 1080)
        self.assertEqual(slid.position_y, 1080 - 172)

    def test_captions_elsewhere_stay_where_they_were_learned(self):
        from backend.subtitles import clear_of_speech
        for screen in (self.screen(alignment=8), self.screen(alignment=3, margin_v=400)):
            self.assertIs(clear_of_speech(screen, self.speech, 1920, 1080), screen)
        left_speech = AssStyle(**{**self.speech.__dict__, 'alignment': 1})
        right = self.screen(alignment=3)
        self.assertIs(clear_of_speech(right, left_speech, 1920, 1080), right)

    def test_long_speech_phrases_count_their_wrapped_lines(self):
        from backend.subtitles import clear_of_speech
        long_speech = AssStyle(**{**self.speech.__dict__, 'max_phrase_characters': 40})
        # 40 × 60 px wraps to two lines in 1800 px.
        self.assertEqual(clear_of_speech(self.screen(alignment=2), long_speech, 1920, 1080).margin_v, 80 + 144 + 8 + 12)


if __name__ == '__main__':
    unittest.main()
