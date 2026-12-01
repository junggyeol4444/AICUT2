import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.subtitle_repair import incomplete_words, repair_windows, recheck_subtitle_speech, retain_verified_onsets
from backend.subtitles import align_for_subtitles


def row(start, end, text='말', words=None, track=0):
    return dict(start_sec=start, end_sec=end, text=text, track_index=track,
                words=words if words is not None else [dict(word=text, start_sec=start, end_sec=end)])


class SubtitleRepairTest(unittest.TestCase):
    def test_retry_clears_old_alignment_before_reporting_speech_recheck(self):
        from backend.pipeline import PipelineManager
        from backend.subtitles import default_subtitle_style
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)/'test.ass'
            stale = output.with_suffix('.alignment')/'aligned.progress.json'
            stale.parent.mkdir()
            stale.write_text('{"message":"old 304/304"}', encoding='utf-8')
            def recheck(cuts, transcript, *args, progress=None):
                self.assertFalse(stale.exists())
                progress('자막 대사 재확인 1/2')
                self.assertEqual(json.loads(output.with_suffix('.progress.json').read_text(
                    encoding='utf-8'))['message'], '자막 대사 재확인 1/2')
                return transcript, []
            with patch('backend.subtitle_repair.recheck_subtitle_speech', side_effect=recheck):
                PipelineManager._generate_subtitles(
                    [dict(source_start_sec=0, source_end_sec=1, sequence_order=0)], [row(0, 1)],
                    default_subtitle_style(), output, 1920, 1080, source='source.mkv',
                    recognition={'executable': 'selected'})
            self.assertTrue(output.is_file())

    def test_changed_redecode_cannot_replace_stronger_onset_with_early_guess(self):
        old = [row(10, 13, '검 하나구나', [
            dict(word='검', start_sec=10, end_sec=11),
            dict(word='하나구나', start_sec=12, end_sec=13, timing_basis='ctc_onset_alignment')])]
        revised = [row(10 + 1e-13, 13, '거마라구나')]
        result = retain_verified_onsets(old, revised)
        self.assertEqual(result[0]['text'], '검 하나구나')
        self.assertEqual(result[0]['words'][1]['start_sec'], 12)
        self.assertEqual(result[0]['rejected_recognition_text'], '거마라구나')
        self.assertEqual(revised[0]['text'], '거마라구나')

    def test_changed_redecode_with_stronger_evidence_or_different_interval_is_kept(self):
        old = [row(10, 13, '기존 말', [
            dict(word='기존 말', start_sec=12, end_sec=13, timing_basis='ctc_onset_alignment')])]
        better = [row(10, 13, '새로운 말', [
            dict(word='새로운 말', start_sec=11, end_sec=13, timing_basis='offline_ctc_alignment')])]
        self.assertEqual(retain_verified_onsets(old, better), better)
        shifted = [row(11, 13, '다른 말')]
        self.assertEqual(retain_verified_onsets(old, shifted), shifted)

    def test_one_confirmed_syllable_does_not_outvote_fully_recognized_words(self):
        old = [row(0, 3, '새로운 시작입니다', [dict(word='새로운시작입니다', start_sec=0, end_sec=3,
                    timing_basis='ctc_onset_alignment')])]
        revised = [row(0, 3, '새로운 시작입니다', [dict(word='새로운', start_sec=0, end_sec=1,
                    timing_basis='offline_ctc_alignment'), dict(word='시작입니다', start_sec=1, end_sec=3)])]
        self.assertEqual(retain_verified_onsets(old, revised), revised)

    def test_recovery_does_not_merge_confirmed_words_into_early_caption(self):
        old = [row(10, 13, '지금 시작', [dict(word='지금', start_sec=10, end_sec=11),
            dict(word='시작', start_sec=12, end_sec=13, timing_basis='ctc_onset_alignment')])]
        new = [row(10, 13, '지금시작.')]
        result = retain_verified_onsets(old, new)
        self.assertEqual([w['word'] for w in result[0]['words']], ['지금', '시작'])
        self.assertEqual(result[0]['words'][1]['start_sec'], 12)

    def test_recovery_preserves_acoustic_anchor_but_not_distant_same_word(self):
        previous = [row(10, 12, '응', [dict(word='응', start_sec=11, end_sec=11.2,
                                          timing_basis='offline_ctc_alignment')])]
        revised = [row(10, 12, '응!')]
        result = retain_verified_onsets(previous, revised)
        self.assertEqual(result[0]['words'][0]['start_sec'], 11)
        self.assertEqual(revised[0]['words'][0]['start_sec'], 10)
        distant = [row(50, 52, '응')]
        self.assertEqual(retain_verified_onsets(previous, distant), distant)

    def test_alignment_failure_rechecks_once_with_bounded_context(self):
        target = {**row(100, 102, '다른 발화'), 'alignment_warning': 'unsupported',
                  'alignment_context_sec': [99, 104]}
        cuts = [dict(source_start_sec=100, source_end_sec=103)]
        rows = [row(1, 2), target, row(102, 104), row(900, 902)]
        self.assertEqual(repair_windows(cuts, rows),
                         [dict(track_index=0, start_sec=100, end_sec=104)])
        target['recognition_warning'] = 'already rechecked'
        self.assertEqual(repair_windows(cuts, rows), [])

    def test_pipeline_realigns_recovered_speech_only_once(self):
        from backend.pipeline import PipelineManager
        from backend.subtitles import default_subtitle_style
        original = [row(0, 1, '앞 문맥'), row(2, 3), row(4, 5, '뒤 문맥')]
        failed = [{**original[1], 'alignment_warning': 'unsupported'}]
        recovered = [{**row(2, 3, '새 대사'), 'recognition_warning': 'rechecked'}]
        with tempfile.TemporaryDirectory() as directory, patch(
                'backend.subtitle_repair.recheck_subtitle_speech',
                side_effect=[(original, []), (recovered, [{'status': 'retranscribed'}])]) as recheck, patch(
                'backend.pipeline.align_for_subtitles', side_effect=[failed, recovered]) as align:
            result = PipelineManager._generate_subtitles(
                [dict(source_start_sec=2, source_end_sec=3, sequence_order=0)], original,
                default_subtitle_style(), Path(directory)/'test.ass', 1920, 1080,
                source='source.mkv', alignment={'model_path': 'selected'}, recognition={'executable': 'selected'})
            self.assertEqual(recheck.call_count, 2)
            recovery_input = recheck.call_args.args[1]
            self.assertIn(original[0], recovery_input)
            self.assertIn(original[2], recovery_input)
            self.assertIn(failed[0], recovery_input)
            self.assertEqual(align.call_count, 2)
            self.assertEqual(align.call_args.args[1], recovered)
            self.assertEqual(len(result['recognition_rechecks']), 1)
            saved = json.loads(Path(result['aligned_transcript_path']).read_text(encoding='utf-8'))
            self.assertEqual(saved['segments'], recovered)

    def setUp(self):
        self.rows = [row(0, 1), row(2, 3, '끝도 없이', [dict(word='끝도', start_sec=2, end_sec=3)]),
                     row(4, 5), row(8, 9), row(2, 3, track=1)]
        self.cuts = [dict(source_start_sec=2, source_end_sec=3, sequence_order=0)]
        self.config = dict(ffmpeg='ffmpeg', executable=['python', 'worker'], source_track_index=3)

    def test_only_inconsistent_selected_speech_triggers_neighbor_window(self):
        self.assertFalse(incomplete_words(row(0, 1, '말, 다음!', [dict(word='말 다음')])) )
        self.assertEqual(repair_windows(self.cuts, self.rows), [dict(track_index=0, start_sec=0, end_sec=5)])
        self.assertEqual(repair_windows([dict(source_start_sec=8, source_end_sec=9)], self.rows), [])

    def test_recheck_preserves_original_other_track_and_outside_context(self):
        original = copy.deepcopy(self.rows)
        decoded = [row(2.2, 2.8, '끝도 없이')]
        runner = Mock(return_value=Mock(returncode=0))
        with tempfile.TemporaryDirectory() as directory, patch('backend.subtitle_repair.transcribe_tracks', return_value={'segments': decoded}):
            result, reports = recheck_subtitle_speech(self.cuts, self.rows, 'source.mkv', self.config, directory, runner)
            self.assertEqual(self.rows, original)
            self.assertIn(self.rows[3], result)
            self.assertIn(self.rows[4], result)
            self.assertEqual(reports[0]['status'], 'retranscribed')
            self.assertIn('0:a:3', runner.call_args.args[0])
            self.assertEqual(json.loads((Path(directory)/'review.json').read_text(encoding='utf-8'))[0]['original_segments'], original[:3])

    def test_empty_or_incomplete_result_never_erases_speech(self):
        for decoded in ([], [self.rows[1]]):
            with tempfile.TemporaryDirectory() as directory, patch('backend.subtitle_repair.transcribe_tracks', return_value={'segments': decoded}):
                result, reports = recheck_subtitle_speech(self.cuts, self.rows, 'source', self.config, directory,
                                                        Mock(return_value=Mock(returncode=0)))
                self.assertEqual(len(result), len(self.rows))
                self.assertEqual(reports[0]['status'], 'review_required')
                self.assertTrue(any(r.get('recognition_warning') for r in result))

    def test_cancellation_is_not_hidden_as_review_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                recheck_subtitle_speech(self.cuts, self.rows, 'source', self.config, directory,
                                       Mock(side_effect=RuntimeError('cancelled')))

    def test_resume_reuses_successful_recognition_and_invalidates_changed_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'source.mkv'
            source.write_bytes(b'original')
            cache = Path(directory)/'recognition'
            runner = Mock(return_value=Mock(returncode=0))
            with patch('backend.subtitle_repair.transcribe_tracks',
                       side_effect=lambda *a, **k: {'segments': [row(2.2, 2.8, '끝도 없이')]}) as decode:
                first = recheck_subtitle_speech(self.cuts, self.rows, source, self.config, cache, runner)
                resumed = recheck_subtitle_speech(self.cuts, self.rows, source, self.config, cache, runner)
                self.assertEqual(first, resumed)
                self.assertEqual(decode.call_count, 1)
                self.assertEqual(runner.call_count, 1)
                source.write_bytes(b'changed source bytes')
                recheck_subtitle_speech(self.cuts, self.rows, source, self.config, cache, runner)
                self.assertEqual(decode.call_count, 2)
                recheck_subtitle_speech(self.cuts, self.rows, source,
                    {**self.config, 'language': 'en'}, cache, runner)
                self.assertEqual(decode.call_count, 3)

    def test_failed_and_corrupt_recognition_cache_is_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'source.mkv'
            source.write_bytes(b'original')
            cache = Path(directory)/'recognition'
            runner = Mock(return_value=Mock(returncode=0))
            with patch('backend.subtitle_repair.transcribe_tracks', side_effect=[
                    {'segments': []}, {'segments': [row(2, 3)]}, {'segments': [row(2, 3)]}]) as decode:
                first = recheck_subtitle_speech(self.cuts, self.rows, source, self.config, cache, runner)
                self.assertEqual(first[1][0]['status'], 'review_required')
                recheck_subtitle_speech(self.cuts, self.rows, source, self.config, cache, runner)
                completed = cache/'0'/'completed.json'
                damaged = json.loads(completed.read_text(encoding='utf-8'))
                damaged['report']['revised_segments'] = []
                completed.write_text(json.dumps(damaged), encoding='utf-8')
                recheck_subtitle_speech(self.cuts, self.rows, source, self.config, cache, runner)
                self.assertEqual(decode.call_count, 3)

    def test_interrupted_recheck_resumes_after_completed_window(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'source.mkv'
            source.write_bytes(b'original')
            cache = Path(directory)/'recognition'
            rows = [row(0, 1, '두 단어', []), row(3, 4), row(8, 9), row(11, 12, '다음 말', [])]
            cuts = [dict(source_start_sec=0, source_end_sec=1), dict(source_start_sec=11, source_end_sec=12)]
            runner = Mock(return_value=Mock(returncode=0))
            with patch('backend.subtitle_repair.transcribe_tracks', side_effect=[
                    {'segments': [row(0, 1)]}, RuntimeError('cancelled'), {'segments': [row(3, 4)]}]) as decode:
                with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                    recheck_subtitle_speech(cuts, rows, source, self.config, cache, runner)
                result, reports = recheck_subtitle_speech(cuts, rows, source, self.config, cache, runner)
                self.assertEqual(decode.call_count, 3)
                self.assertEqual([r['status'] for r in reports], ['retranscribed', 'retranscribed'])
                self.assertEqual([r['start_sec'] for r in result], [0, 11])

    def test_nonzero_window_restores_source_time_and_consistent_input_skips_model(self):
        rows = copy.deepcopy(self.rows[:3])
        for item in rows:
            item['start_sec'] += 100
            item['end_sec'] += 100
            for word in item['words']:
                word['start_sec'] += 100
                word['end_sec'] += 100
        with tempfile.TemporaryDirectory() as directory, patch('backend.subtitle_repair.transcribe_tracks', return_value={'segments': [row(2, 3)]}) as transcribe:
            result, _ = recheck_subtitle_speech([dict(source_start_sec=102, source_end_sec=103)], rows,
                'source', self.config, directory, Mock(return_value=Mock(returncode=0)))
            self.assertEqual(result[0]['start_sec'], 102)
            self.assertEqual(result[0]['words'][0]['end_sec'], 103)
            transcribe.reset_mock()
            recheck_subtitle_speech(self.cuts, [row(2, 3)], 'source', self.config, directory)
            transcribe.assert_not_called()

    def test_overlapping_neighbor_rows_are_fully_included(self):
        rows = [row(0, 4), row(2, 3), row(3, 5, '두 단어', [dict(word='두', start_sec=3, end_sec=5)]), row(6, 7)]
        self.assertEqual(repair_windows([dict(source_start_sec=3, source_end_sec=5)], rows),
                         [dict(track_index=0, start_sec=0, end_sec=7)])

    def test_alignment_does_not_pull_distant_speech_into_rechecked_window(self):
        repaired = row(1000, 1002)
        repaired['recognition_context_sec'] = [999, 1005]
        def runner(command, **kwargs):
            request = json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
            self.assertEqual(request['contexts'], [[repaired]])
            Path(command[command.index('--output')+1]).write_text(
                json.dumps({'segments': [{**repaired, 'timing_basis': 'asr_fallback'}]}), encoding='utf-8')
            return Mock(returncode=0)
        with tempfile.TemporaryDirectory() as directory:
            align_for_subtitles([dict(source_start_sec=1000, source_end_sec=1002)],
                [row(1, 2), repaired, row(2000, 2001)], 'source', {'python_executable': 'python'}, directory, runner)
