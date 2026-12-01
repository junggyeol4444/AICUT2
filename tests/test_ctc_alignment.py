import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from backend.ctc_alignment import AlignmentError, NoAlignmentPathError, align_tokens, frame_intervals_to_seconds
from backend.subtitles import align_for_subtitles, SubtitleError
from backend.alignment_worker import text_tokens, supported_context, UnsupportedTextError, retain_asr_timing


class CtcAlignmentTest(unittest.TestCase):
    def test_local_evidence_scan_matches_full_matrix_including_ties_and_empty_ranges(self):
        import numpy as np
        from backend.ctc_alignment import acoustically_supported
        rng = np.random.default_rng(4)
        for emissions in (rng.normal(size=(90, 17)), np.zeros((90, 17))):
            winners = emissions.argmax(axis=-1)
            for first, last in ((0, 1), (2, 50), (50, 90), (17, 17)):
                for token in range(17):
                    frame = {'start_frame': first, 'end_frame': last}
                    expected = bool(np.any(winners[first:last] == token))
                    self.assertEqual(acoustically_supported(emissions, [token], [frame]), expected)

    def test_impossible_alignment_is_distinct_from_corrupt_model_output(self):
        import numpy as np
        with self.assertRaises(NoAlignmentPathError):
            align_tokens(np.log([[.5, .5], [.5, .5]]), [1, 1], 0)
        with self.assertRaises(AlignmentError) as caught:
            align_tokens([[float('nan'), 0]], [1], 0)
        self.assertNotIsInstance(caught.exception, NoAlignmentPathError)
        original = {'start_sec': 1, 'end_sec': 2, 'text': '대사', 'words': [{'word': '대사', 'start_sec': 1.2, 'end_sec': 1.7}]}
        preserved = retain_asr_timing(original, NoAlignmentPathError('정렬 불가'))
        self.assertEqual(preserved['words'], original['words'])
        self.assertNotIn('timing_basis', original)
        self.assertEqual(preserved['timing_basis'], 'asr_fallback')
        self.assertIn('검수 필요', preserved['alignment_warning'])

    def test_unsupported_spelling_is_reported_not_changed_to_guessed_pronunciation(self):
        class Tokenizer:
            unk_token_id, pad_token_id, word_delimiter_token_id = 9, 0, 3
            def __call__(self, text, **kwargs):
                return SimpleNamespace(input_ids=[1 if c == '가' else 9 for c in text])
        tokenizer = Tokenizer()
        rows = [{'text': '123'}, {'text': '가'}]
        with self.assertRaises(UnsupportedTextError):
            text_tokens('123', tokenizer)
        self.assertEqual(supported_context(rows, tokenizer), rows[1:])
        self.assertEqual(rows[0]['text'], '123')

    def test_alignment_checkpoint_resumes_only_the_same_source_and_request(self):
        from backend.alignment_worker import AlignmentCheckpoint
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/'source.wav'
            source.write_bytes(b'original')
            request={'source':str(source),'model_path':str(root/'model'),
                     'segments':[{'text':'대사'},{'text':'다음'}]}
            path=root/'aligned.checkpoints.json'
            checkpoint=AlignmentCheckpoint(request,path)
            checkpoint.append({'text':'대사','timing_basis':'asr_fallback'})
            self.assertEqual(len(AlignmentCheckpoint(request,path).results),1)
            self.assertEqual(json.loads((root/'aligned.progress.json').read_text(encoding='utf-8'))['completed'],1)
            source.write_bytes(b'changed source')
            self.assertEqual(AlignmentCheckpoint(request,path).results,[])
            path.write_text('{broken',encoding='utf-8')
            self.assertEqual(AlignmentCheckpoint(request,path).results,[])

    def test_partial_alignment_does_not_discard_a_verified_later_onset(self):
        from backend.alignment_worker import merge_verified_words
        segment={'words':[{'word':'그냥','start_sec':0,'end_sec':1},
                          {'word':'시','start_sec':1,'end_sec':1.5},
                          {'word':'간','start_sec':1.5,'end_sec':2}]}
        words, accepted=merge_verified_words(segment,[
            {'word':'그냥','start_sec':0.2,'end_sec':0.4},
            {'word':'시간','start_sec':1.8,'end_sec':2}], [False,True])
        self.assertEqual(accepted,[False,True])
        self.assertEqual(words[0]['start_sec'],0)
        self.assertEqual(words[1]['start_sec'],1.8)
        self.assertEqual(words[0]['timing_basis'],'asr_fallback')

    def test_partial_alignment_rejects_crossed_word_boundaries_and_changed_text(self):
        from backend.alignment_worker import merge_verified_words
        segment={'words':[{'word':'앞','start_sec':0,'end_sec':1},
                          {'word':'뒤','start_sec':1,'end_sec':2}]}
        candidates=[{'word':'앞','start_sec':0,'end_sec':1.5},
                    {'word':'뒤','start_sec':1,'end_sec':2}]
        words, accepted=merge_verified_words(segment,candidates,[True,False])
        self.assertEqual(accepted,[True,False])
        self.assertEqual(words[0]['end_sec'],1.5)
        self.assertEqual(words[1]['start_sec'],1.5)
        self.assertEqual(words[1]['timing_basis'],'asr_bounded_by_alignment')
        words, accepted=merge_verified_words(segment,candidates,[True,True])
        self.assertEqual(accepted,[False,False])
        candidates[0]['end_sec']=2.5
        words, accepted=merge_verified_words(segment,candidates,[True,False])
        self.assertEqual(accepted,[False,False])
        candidates[1]['word']='변경'
        self.assertIsNone(merge_verified_words(segment,candidates,[True,False]))

    def test_target_word_cannot_borrow_frames_outside_its_source_segment(self):
        import numpy as np
        emissions = np.log([[.01, .99], [.9, .1], [.1, .9], [.99, .01]])
        result = align_tokens(emissions, [1], 0, [(2, 3)])
        self.assertEqual((result[0]['start_frame'], result[0]['end_frame']), (2, 3))
        with self.assertRaises(AlignmentError):
            align_tokens(emissions, [1], 0, [(3, 2)])

    def test_alignment_matches_exhaustive_ctc_paths_on_short_sequences(self):
        import itertools
        import numpy as np
        emissions = np.log(np.random.default_rng(41).dirichlet([1, 1, 1], size=6))
        for tokens in ([1, 2], [1, 1], [2, 1]):
            scores = []
            for path in itertools.product(range(3), repeat=6):
                collapsed = [token for token, _ in itertools.groupby(path) if token != 0]
                if collapsed == tokens:
                    scores.append(sum(emissions[i, token] for i, token in enumerate(path)))
            result = align_tokens(emissions, tokens, 0)
            selected = [0] * 6
            for token, interval in zip(tokens, result):
                selected[interval['start_frame']:interval['end_frame']] = [token] * (interval['end_frame']-interval['start_frame'])
            self.assertAlmostEqual(sum(emissions[i, token] for i, token in enumerate(selected)), max(scores))

    def test_adapter_only_aligns_selected_speech_and_rejects_changed_dialogue(self):
        rows = [{'start_sec': 1, 'end_sec': 2, 'text': '선택'},
                {'start_sec': 20, 'end_sec': 21, 'text': '다른 구간'}]
        cuts = [{'source_start_sec': 0, 'source_end_sec': 3}]
        for altered in (False, True):
            with self.subTest(altered=altered), tempfile.TemporaryDirectory() as directory:
                def runner(command, **kwargs):
                    request = json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                    self.assertEqual(request['segments'], rows[:1])
                    self.assertEqual(request['contexts'], [rows])
                    segment = {**rows[0], 'words': [{'word': '선택', 'start_sec': 1.4, 'end_sec': 1.9}]}
                    if altered:
                        segment['text'] = '없는 대사'
                    Path(command[command.index('--output')+1]).write_text(
                        json.dumps({'segments': [segment]}), encoding='utf-8')
                    return SimpleNamespace(returncode=0, stderr='')
                if altered:
                    with self.assertRaises(SubtitleError):
                        align_for_subtitles(cuts, rows, 'source', {'python_executable': 'python'}, directory, runner)
                else:
                    result = align_for_subtitles(cuts, rows, 'source', {'python_executable': 'python'}, directory, runner)
                    self.assertEqual(result[0]['words'][0]['start_sec'], 1.4)
                    self.assertNotIn('words', rows[0])

    def test_leading_silence_is_not_assigned_to_the_first_word(self):
        import numpy as np
        probabilities = np.full((8, 3), .01)
        for frame, token in enumerate([0, 0, 1, 1, 0, 2, 2, 0]):
            probabilities[frame, token] = .98
        result = align_tokens(np.log(probabilities), [1, 2], 0)
        self.assertEqual([(r['start_frame'], r['end_frame']) for r in result], [(2, 4), (5, 7)])

    def test_corrected_word_can_precede_rough_asr_bound_within_observed_context(self):
        rows = [{'start_sec': 0, 'end_sec': 2, 'text': '앞'},
                {'start_sec': 2, 'end_sec': 4, 'text': '대사'}]
        def runner(command, **kwargs):
            Path(command[command.index('--output')+1]).write_text(json.dumps({'segments': [{
                **rows[1], 'start_sec': 1.8, 'original_start_sec': 2, 'original_end_sec': 4,
                'timing_basis': 'offline_ctc_alignment',
                'words': [{'word': '대사', 'start_sec': 1.8, 'end_sec': 3.5}]}]}), encoding='utf-8')
            return SimpleNamespace(returncode=0, stderr='')
        with tempfile.TemporaryDirectory() as directory:
            result = align_for_subtitles([{'source_start_sec': 2, 'source_end_sec': 4}],
                rows, 'source', {'python_executable': 'python'}, directory, runner)
        self.assertEqual(result[0]['words'][0]['start_sec'], 1.8)

    def test_repeated_tokens_require_an_intervening_blank(self):
        import numpy as np
        result = align_tokens(np.log([[.01, .99], [.99, .01], [.01, .99]]), [1, 1], 0)
        self.assertEqual([(r['start_frame'], r['end_frame']) for r in result], [(0, 1), (2, 3)])
        with self.assertRaises(AlignmentError):
            align_tokens(np.log([[.01, .99], [.01, .99]]), [1, 1], 0)

    def test_impossible_path_and_invalid_emissions_do_not_get_guessed_times(self):
        for values in ([[0, float('-inf')]], [[0, float('nan')]], [[0, float('inf')]]):
            with self.assertRaises(AlignmentError):
                align_tokens(values, [1], 0)

    def test_frame_time_uses_stride_without_stretching_over_trailing_audio(self):
        result = frame_intervals_to_seconds([{'start_frame': 2, 'end_frame': 4}],
            sample_rate=16000, stride_samples=320, source_start_sec=100, source_end_sec=110)
        self.assertAlmostEqual(result[0]['start_sec'], 100.04)
        self.assertAlmostEqual(result[0]['end_sec'], 100.08)


if __name__ == '__main__':
    unittest.main()
