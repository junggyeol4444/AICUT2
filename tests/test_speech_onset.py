import unittest
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
from backend.ctc_alignment import speech_onset, AlignmentError, contextual_onset_support
from backend.alignment_worker import apply_verified_onsets, guard_fallback_onset, liaison_candidate, extend_verified_offsets


class SpeechOnsetTest(unittest.TestCase):
    def test_verified_offset_extends_clipped_syllable_without_overlapping_next_word(self):
        words = [{'word': '대사', 'start_sec': 1, 'end_sec': 1.5},
                 {'word': '다음', 'start_sec': 2, 'end_sec': 3}]
        result = extend_verified_offsets(words, [{'end_sec': 1.8}, {'end_sec': 3.2}], [True, True], 4)
        self.assertEqual([w['end_sec'] for w in result], [1.8, 3.2])
        self.assertEqual(words[0]['end_sec'], 1.5)
        for proposed in (1.3, 2.1):
            unchanged = extend_verified_offsets(words, [{'end_sec': proposed}, {'end_sec': 3}], [True, False], 4)
            self.assertEqual(unchanged, words)

    def test_contextual_timing_needs_two_recognized_neighbors_and_actual_speech(self):
        frames = [{'start_frame': i, 'end_frame': i+1} for i in (1, 3, 5)]
        groups = [('앞', 0, 1), ('말', 1, 2), ('뒤', 2, 3)]
        emissions = np.full((7, 6), -20.)
        emissions[:, 0] = 0
        emissions[1, 2] = 1
        emissions[3, 5] = 1  # Recognizer hears another syllable at this onset.
        emissions[5, 4] = 1
        self.assertEqual(contextual_onset_support(emissions, [2,3,4], frames, groups, 0, 1),
                         [False, True, False])
        for index in (1, 3, 5):
            changed = emissions.copy()
            changed[index] = -20
            changed[index, 0] = 0
            self.assertEqual(contextual_onset_support(changed, [2,3,4], frames, groups, 0, 1),
                             [False, False, False])

    def test_contextual_estimate_does_not_overwrite_known_onset(self):
        words = [{'word': '말', 'start_sec': 1, 'end_sec': 2, 'timing_basis': 'ctc_onset_alignment'}]
        self.assertEqual(apply_verified_onsets(words, [{'start_sec': 1.5}], [True],
                         basis='contextual_speech_onset'), words)

    def test_liaison_candidate_is_general_and_leaves_unsupported_rules_alone(self):
        self.assertEqual(liaison_candidate('철이 있어야'), '처리 이써야')
        self.assertEqual(liaison_candidate('옷을 밥이'), '오슬 바비')
        self.assertEqual(liaison_candidate('좋아 굳이 맑아'), '좋아 굳이 맑아')

    def test_activity_guard_checks_later_fallback_without_moving_verified_word(self):
        row = {'words': [{'word': '확인', 'start_sec': 0, 'end_sec': .32,
                          'timing_basis': 'offline_ctc_alignment'},
                         {'word': '다음', 'start_sec': .32, 'end_sec': .96,
                          'timing_basis': 'asr_fallback'}]}
        model = lambda audio: np.array([.99]*10+[.01]*10+[.99]*10)
        with patch.dict('sys.modules', {'faster_whisper.vad': SimpleNamespace(get_vad_model=lambda: model)}):
            revised = guard_fallback_onset(row, np.zeros(30*512, dtype=np.float32), 0, 16000)
        self.assertEqual(revised['words'][0], row['words'][0])
        self.assertAlmostEqual(revised['words'][1]['start_sec'], .64)
        self.assertEqual(row['words'][1]['start_sec'], .32)

    def test_confirmed_first_syllable_corrects_onset_without_claiming_whole_word(self):
        words = [{'word': '열개', 'start_sec': 1, 'end_sec': 2, 'timing_basis': 'asr_fallback'}]
        result = apply_verified_onsets(words, [{'start_sec': 1.4}], [True])
        self.assertEqual(result[0]['start_sec'], 1.4)
        self.assertEqual(result[0]['end_sec'], 2)
        self.assertEqual(result[0]['timing_basis'], 'ctc_onset_alignment')
        self.assertEqual(words[0]['start_sec'], 1)

    def test_onset_must_not_cross_neighbor_or_erase_word(self):
        words = [{'word': '앞', 'start_sec': 1, 'end_sec': 2},
                 {'word': '뒤', 'start_sec': 2, 'end_sec': 3}]
        for proposed in (1.5, 3):
            self.assertEqual(apply_verified_onsets(words, [{'start_sec': 1}, {'start_sec': proposed}],
                                                  [False, True]), words)

    def test_leading_silence_is_trimmed_using_model_evidence(self):
        self.assertAlmostEqual(speech_onset([.02]*14+[.95]*10, 100, .032, 100, 100.768), 100.448)

    def test_speech_and_silence_without_transition_do_not_shift_cue(self):
        for probabilities in ([.95]*20, [.01]*20, [.5]*20):
            self.assertIsNone(speech_onset(probabilities, 0, .032, 0, .64))

    def test_only_first_word_interval_is_considered(self):
        # Later speech must not drag a word across an entire silent interval.
        self.assertIsNone(speech_onset([.01]*20+[.99]*20, 0, .032, 0, .32))
        # Evidence before the word must not affect its onset.
        self.assertIsNone(speech_onset([.01]*10+[.99]*20, 0, .032, .4, .8))

    def test_estimate_is_always_inside_original_word(self):
        onset = speech_onset([.01]*4+[.99]*6, 10, .032, 10.02, 10.3)
        self.assertGreater(onset, 10.02)
        self.assertLess(onset, 10.3)

    def test_invalid_probabilities_fail_explicitly(self):
        for values in ([float('nan')], [2], [-.1]):
            with self.assertRaises(AlignmentError):
                speech_onset(values, 0, .032, 0, 1)
