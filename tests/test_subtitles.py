import tempfile
import unittest
from pathlib import Path

from backend.subtitles import SubtitleError, build_output_cues, write_ass_subtitles


class SubtitleTest(unittest.TestCase):
    def test_style_phrase_length_changes_layout_without_changing_speech_onsets(self):
        cuts=[{'sequence_order':0,'source_start_sec':0,'source_end_sec':3}]
        rows=[{'start_sec':0,'end_sec':3,'text':'하나 둘 셋','words':[
            {'start_sec':0,'end_sec':1,'word':'하나'},
            {'start_sec':1,'end_sec':2,'word':'둘'},
            {'start_sec':2,'end_sec':3,'word':'셋'}]}]
        short,_=build_output_cues(cuts,rows,max_phrase_characters=4)
        longer,_=build_output_cues(cuts,rows,max_phrase_characters=8)
        self.assertEqual([c['text'] for c in short],['하나','하나 둘','셋'])
        self.assertEqual([c['text'] for c in longer],['하나','하나 둘','하나 둘 셋'])
        self.assertEqual([c['start_sec'] for c in short],[c['start_sec'] for c in longer])
        for invalid in (0,True,1.5):
            with self.assertRaises(SubtitleError):build_output_cues(cuts,rows,max_phrase_characters=invalid)

    def test_progressive_words_share_one_fade_envelope(self):
        cues=[{'start_sec':0,'end_sec':.1,'text':'앞','layout_text':'앞 뒤 끝','cut_id':1},
              {'start_sec':.1,'end_sec':.4,'text':'앞 뒤','layout_text':'앞 뒤 끝','cut_id':1},
              {'start_sec':.4,'end_sec':.8,'text':'앞 뒤 끝','layout_text':'앞 뒤 끝','cut_id':1}]
        with tempfile.TemporaryDirectory() as directory:
            path=write_ass_subtitles(cues,{**self.style,'fade_in_ms':200,'fade_out_ms':200},Path(directory)/'fade.ass',1)
            text=Path(path).read_text(encoding='utf-8-sig')
            self.assertIn(r'{\fade(255,128,128,0,100,100,100)}',text)
            self.assertIn(r'{\fade(128,0,0,0,100,300,300)}',text)
            self.assertIn(r'{\fade(0,0,255,0,0,200,400)}',text)
            self.assertIn(r'앞{\alpha&HFF&} 뒤 끝',text)
            cues[1]['cut_id']=2
            path=write_ass_subtitles(cues,{**self.style,'fade_in_ms':200,'fade_out_ms':200},Path(directory)/'cut.ass',1)
            text=Path(path).read_text(encoding='utf-8-sig')
            self.assertIn(r'{\fade(255,0,255,0,50,50,100)}',text)
            for timing in ({'start_sec':float('nan'),'end_sec':1},{'start_sec':0,'end_sec':-1}):
                with self.subTest(timing=timing),self.assertRaises(SubtitleError):
                    write_ass_subtitles([{**timing,'text':'오류'}],{**self.style,'fade_in_ms':200},Path(directory)/'bad.ass',1)

    def test_learned_position_scales_without_changing_cue_times(self):
        with tempfile.TemporaryDirectory() as directory:
            style = {**self.style, 'position_x':720, 'position_y':800,
                     'reference_width':1920, 'reference_height':1080}
            path = write_ass_subtitles([{'start_sec':.5,'end_sec':1.5,'text':'위치 확인'}],
                style, Path(directory)/'position.ass', 2, width=960, height=540)
            text = Path(path).read_text(encoding='utf-8-sig')
            self.assertIn(r'{\pos(360,400)}위치 확인',text)
            self.assertIn('0:00:00.50,0:00:01.50',text)
            for values in ({'position_x':10}, {'position_x':True,'position_y':10},
                           {'position_x':float('nan'),'position_y':10},
                           {'position_x':1921,'position_y':10}):
                with self.subTest(values=values), self.assertRaises(SubtitleError):
                    write_ass_subtitles([{'start_sec':0,'end_sec':1,'text':'위치'}],
                        {**self.style,'reference_width':1920,'reference_height':1080,**values},
                        Path(directory)/'invalid.ass',1)

    def test_continuation_does_not_extend_across_cut_or_past_last_speech(self):
        for same_cut in (True, False):
            with self.subTest(same_cut=same_cut), tempfile.TemporaryDirectory() as directory:
                path = write_ass_subtitles([
                    {'start_sec': 0, 'end_sec': .035, 'text': '앞',
                     'layout_text': '앞 뒤', 'cut_id': 1},
                    {'start_sec': .035, 'end_sec': .039, 'text': '앞 뒤',
                     'layout_text': '앞 뒤', 'cut_id': 1 if same_cut else 2},
                ], self.style, Path(directory)/'end.ass', .039)
                content = Path(path).read_text(encoding='utf-8-sig')
                self.assertIn('0:00:00.00,0:00:00.03', content)
                self.assertNotIn('0:00:00.04', content)

    def test_distinct_cuts_do_not_share_rounded_display_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_ass_subtitles([
                {'start_sec': 0, 'end_sec': .035, 'text': '앞', 'layout_text': '앞 뒤', 'cut_id': 1},
                {'start_sec': .035, 'end_sec': .1, 'text': '앞 뒤', 'layout_text': '앞 뒤', 'cut_id': 2},
            ], self.style, Path(directory)/'cuts.ass', .1)
            content = Path(path).read_text(encoding='utf-8-sig')
        self.assertIn('0:00:00.00,0:00:00.03', content)
        self.assertIn('0:00:00.04,0:00:00.10', content)

    def test_frame_clock_matches_renderer_for_non_linear_cuts(self):
        from backend.render import RenderPlan, frame_clock
        cuts = [{'sequence_order': i, 'source_start_sec': start, 'source_end_sec': start+.127}
                for i,start in enumerate((100., 20., 8000.))]
        rows = [{'start_sec': c['source_start_sec'], 'end_sec': c['source_end_sec'], 'text': str(i)}
                for i,c in enumerate(cuts)]
        for fps in (24, 60, 30000/1001):
            with self.subTest(fps=fps):
                rate, counts = frame_clock(RenderPlan('input','output',tuple(cuts),frame_rate=fps))
                cues, duration = build_output_cues(cuts, rows, frame_rate=fps)
                self.assertEqual([c['start_sec'] for c in cues],
                                 [float(sum(counts[:i])/rate) for i in range(3)])
                self.assertEqual(duration, float(sum(counts)/rate))
                for i,cue in enumerate(cues):
                    self.assertLessEqual(cue['end_sec'],float(sum(counts[:i+1])/rate))
                with tempfile.TemporaryDirectory() as directory:
                    write_ass_subtitles(cues,self.style,Path(directory)/'frame-clock.ass',duration)

    def test_progressive_words_reserve_one_stable_line_without_revealing_suffix(self):
        cues, duration = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 3}],
            [{'start_sec': 0, 'end_sec': 3, 'text': '앞 대사 다음', 'words': [
                {'start_sec': 0, 'end_sec': 1, 'word': '앞'},
                {'start_sec': 1, 'end_sec': 2, 'word': '대사'},
                {'start_sec': 2, 'end_sec': 3, 'word': '다음'}]}])
        self.assertEqual([c['text'] for c in cues], ['앞', '앞 대사', '앞 대사 다음'])
        self.assertEqual([c['layout_text'] for c in cues], ['앞 대사 다음']*3)
        with tempfile.TemporaryDirectory() as directory:
            path = write_ass_subtitles(cues, self.style, Path(directory)/'stable.ass', duration)
            content = Path(path).read_text(encoding='utf-8-sig')
        self.assertIn(r'앞{\alpha&HFF&} 대사 다음', content)
        self.assertIn(r'앞 대사{\alpha&HFF&} 다음', content)

    def test_cut_inside_spoken_word_keeps_only_overlapping_speech(self):
        cues, _ = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 10, 'source_end_sec': 12}],
            [{'start_sec': 8, 'end_sec': 12, 'text': '이미 끝난 말 다음', 'words': [
                {'word': '이미', 'start_sec': 8, 'end_sec': 8.5},
                {'word': '끝난', 'start_sec': 8.5, 'end_sec': 9},
                {'word': '말', 'start_sec': 9, 'end_sec': 11},
                {'word': '다음', 'start_sec': 11, 'end_sec': 12}]}])
        self.assertEqual([(c['start_sec'], c['end_sec'], c['text']) for c in cues],
                         [(0, 1, '말'), (1, 2, '말 다음')])

    def test_float_noise_does_not_create_blank_centisecond_between_words(self):
        boundary = 5437.400000000001 - 5435.56
        with tempfile.TemporaryDirectory() as directory:
            path = write_ass_subtitles([
                {'start_sec': 0, 'end_sec': boundary, 'text': '앞'},
                {'start_sec': boundary, 'end_sec': 2, 'text': '앞 뒤'}],
                self.style, Path(directory) / 'continuous.ass', 2)
            content = Path(path).read_text(encoding='utf-8-sig')
        self.assertIn('0:00:00.00,0:00:01.84', content)
        self.assertIn('0:00:01.84,0:00:02.00', content)

    def test_korean_subword_timing_does_not_insert_spaces_inside_words(self):
        cues, _ = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 4}],
            [{'start_sec': 0, 'end_sec': 4, 'text': '안녕하세요 여러분', 'words': [
                {'start_sec': 0, 'end_sec': 1, 'word': '안녕'},
                {'start_sec': 1, 'end_sec': 2, 'word': '하세요'},
                {'start_sec': 2, 'end_sec': 3, 'word': '여러분'},
            ]}])
        self.assertEqual([c['text'] for c in cues], ['안녕', '안녕하세요', '안녕하세요 여러분'])

    def setUp(self):
        self.style = {
            "font_name": "Open Sans", "font_size": 52,
            "primary_color": "&H00FFFFFF", "outline_color": "&H00000000", "margin_v": 80,
        }

    def test_writes_profile_driven_ass_on_output_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_ass_subtitles([
                {"start_sec": 0.25, "end_sec": 2.5, "speaker_tag": "HOST", "text": "첫 줄\n둘째 줄"},
            ], self.style, Path(directory) / "episode.ass", 10)
            content = Path(path).read_text(encoding="utf-8-sig")
        self.assertIn("Style: Default,Open Sans,52", content)
        self.assertIn("Dialogue: 0,0:00:00.25,0:00:02.50,Default,HOST", content)
        self.assertIn(r"첫 줄\N둘째 줄", content)

    def test_maps_transcript_onto_non_linear_active_cuts(self):
        cues, duration = build_output_cues([
            {"cut_id": 1, "sequence_order": 1, "source_start_sec": 50, "source_end_sec": 55,
             "pacing_mode": "KEEP"},
            {"cut_id": 2, "sequence_order": 2, "source_start_sec": 10, "source_end_sec": 20,
             "pacing_mode": "KEEP"},
            {"cut_id": 3, "sequence_order": 3, "source_start_sec": 30, "source_end_sec": 40,
             "pacing_mode": "CUT"},
        ], [
            {"start_sec": 8, "end_sec": 12, "speaker_tag": "HOST", "text": "배경 설명"},
            {"start_sec": 18, "end_sec": 22, "speaker_tag": "HOST", "text": "다음 이야기"},
            {"start_sec": 31, "end_sec": 32, "speaker_tag": "HOST", "text": "삭제된 대사"},
            {"start_sec": 49, "end_sec": 52, "speaker_tag": "GUEST", "text": "결과 장면"},
        ])
        self.assertEqual(duration, 15)
        self.assertEqual([cue["text"] for cue in cues], ["결과 장면", "배경 설명", "다음 이야기"])
        self.assertEqual(
            [(cue["start_sec"], cue["end_sec"]) for cue in cues],
            [(0, 2), (5, 7), (13, 15)],
        )
        self.assertEqual([cue["cut_id"] for cue in cues], [1, 2, 2])

    def test_rejects_hardcoded_or_out_of_range_cues(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SubtitleError):
                write_ass_subtitles([], {}, Path(directory) / "missing-profile.ass", 10)
            with self.assertRaises(SubtitleError):
                write_ass_subtitles([
                    {"start_sec": 9, "end_sec": 11, "text": "outside"},
                ], self.style, Path(directory) / "outside.ass", 10)

    def test_fractional_cut_boundary_does_not_exceed_output_duration(self):
        cuts=[{'sequence_order':i,'source_start_sec':a,'source_end_sec':b} for i,(a,b) in enumerate([(7.94,8.94),(12.34,13.72),(418.62,421.02)])]
        rows=[{'start_sec':c['source_start_sec'],'end_sec':c['source_end_sec'],'text':'대사'} for c in cuts]
        cues,duration=build_output_cues(cuts,rows)
        self.assertLessEqual(cues[-1]['end_sec'],duration)
        with tempfile.TemporaryDirectory() as directory:
            write_ass_subtitles(cues,self.style,Path(directory)/'fractional.ass',duration)

    def test_future_words_are_not_visible_before_their_onsets(self):
        cues,duration=build_output_cues([{'sequence_order':0,'source_start_sec':10,'source_end_sec':15}],
          [{'start_sec':10,'end_sec':15,'text':'아 사랑합니다', 'words':[
              {'start_sec':10.4,'end_sec':11.8,'word':'아'},
              {'start_sec':11.8,'end_sec':13,'word':'사랑합니다'}]}])
        self.assertEqual([c['text'] for c in cues],['아','아 사랑합니다'])
        self.assertAlmostEqual(cues[0]['start_sec'],.4)
        self.assertAlmostEqual(cues[1]['start_sec'],1.8)
        self.assertEqual(cues[0]['end_sec'],cues[1]['start_sec'])
        self.assertEqual(cues[-1]['end_sec'],3)

    def test_verified_final_peak_stays_visible_inside_existing_utterance(self):
        cues, _ = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 2}],
            [{'start_sec': 0, 'end_sec': 3, 'text': '네', 'timing_basis': 'offline_ctc_alignment',
              'words': [{'word': '네', 'start_sec': 1, 'end_sec': 1.02}]}])
        self.assertEqual([(c['start_sec'], c['end_sec'], c['text']) for c in cues], [(1, 2, '네')])

    def test_reordered_cuts_only_show_words_from_that_cut(self):
        rows=[{'start_sec':10,'end_sec':14,'text':'앞 뒤','words':[
            {'start_sec':10,'end_sec':11,'word':'앞'}, {'start_sec':12,'end_sec':13,'word':'뒤'}]}]
        cues,duration=build_output_cues([
            {'sequence_order':0,'source_start_sec':12,'source_end_sec':14},
            {'sequence_order':1,'source_start_sec':10,'source_end_sec':11}],rows)
        self.assertEqual([(c['start_sec'],c['text']) for c in cues],[(0,'뒤'),(2,'앞')])

    def test_bad_word_timing_is_not_silently_replaced_with_sentence_timing(self):
        with self.assertRaises(SubtitleError):
            build_output_cues([{'sequence_order':0,'source_start_sec':0,'source_end_sec':4}],
                [{'start_sec':0,'end_sec':4,'text':'말','words':[{'start_sec':float('nan'),'end_sec':2,'word':'말'}]}])

    def test_spoken_prefix_remains_readable_until_next_word_without_showing_future_words(self):
        cues, _ = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 8}],
            [{'start_sec': 0, 'end_sec': 8, 'text': '앞 대사 다음', 'words': [
                {'start_sec': 1, 'end_sec': 2, 'word': '앞'},
                {'start_sec': 2, 'end_sec': 3, 'word': '대사'},
                {'start_sec': 6, 'end_sec': 7, 'word': '다음'},
            ]}])
        self.assertEqual([(c['start_sec'], c['end_sec'], c['text']) for c in cues],
                         [(1, 2, '앞'), (2, 6, '앞 대사'), (6, 7, '앞 대사 다음')])

    def test_ctc_peaks_do_not_make_subtitles_flash_for_twenty_milliseconds(self):
        cues, _ = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 3}],
            [{'start_sec': 0, 'end_sec': 3, 'text': '아 사랑합니다', 'words': [
                {'word': '아', 'start_sec': 1, 'end_sec': 1.02},
                {'word': '사랑합니다', 'start_sec': 1.7, 'end_sec': 2.4}]}])
        self.assertEqual([(c['start_sec'], c['end_sec'], c['text']) for c in cues],
                         [(1, 1.7, '아'), (1.7, 2.4, '아 사랑합니다')])

    def test_equal_onsets_keep_the_longest_word_end(self):
        cues, _ = build_output_cues(
            [{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 8}],
            [{'start_sec': 0, 'end_sec': 8, 'text': '같은 시작', 'words': [
                {'start_sec': 1, 'end_sec': 4, 'word': '같은'},
                {'start_sec': 1, 'end_sec': 2, 'word': '시작'},
            ]}])
        self.assertEqual([(c['start_sec'], c['end_sec'], c['text']) for c in cues],
                         [(1, 4, '같은 시작')])

    def test_ass_rounding_never_displays_early_or_extends_the_end(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_ass_subtitles([
                {'start_sec': 1.231, 'end_sec': 2.239, 'text': '말'},
                {'start_sec': 2.991, 'end_sec': 2.999, 'text': '표현할 수 없는 길이'},
            ], self.style, Path(directory) / 'rounded.ass', 3)
            content = Path(path).read_text(encoding='utf-8-sig')
        self.assertIn('Dialogue: 0,0:00:01.24,0:00:02.23', content)
        self.assertNotIn('표현할 수 없는 길이', content)

    def test_nonfinite_cut_segment_and_output_times_are_rejected(self):
        for invalid in (float('nan'), float('inf')):
            with self.subTest(invalid=invalid):
                with self.assertRaises(SubtitleError):
                    build_output_cues([{'sequence_order': 0, 'source_start_sec': 0,
                                        'source_end_sec': invalid}], [])
                with self.assertRaises(SubtitleError):
                    build_output_cues([{'sequence_order': 0, 'source_start_sec': 0, 'source_end_sec': 4}],
                                      [{'start_sec': 0, 'end_sec': invalid, 'text': '말'}])
                with tempfile.TemporaryDirectory() as directory:
                    with self.assertRaises(SubtitleError):
                        write_ass_subtitles([{'start_sec': 0, 'end_sec': invalid, 'text': '말'}],
                                            self.style, Path(directory) / 'invalid.ass', 4)
