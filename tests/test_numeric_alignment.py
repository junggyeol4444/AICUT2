import unittest
from types import SimpleNamespace

import numpy as np

from backend.alignment_worker import text_tokens, spoken_number_form, align_readings


class NumericAlignmentTest(unittest.TestCase):
    def test_unsupported_liaison_candidate_does_not_discard_valid_spelling(self):
        tokenizer = self.tokenizer()
        tokenizer.vocab = {c: i+2 for i, c in enumerate('찾았다')}
        emissions = np.full((7, 100), -20.)
        for frame, token in enumerate([0, 2, 0, 3, 0, 4, 0]):
            emissions[frame, token] = 0.
        _, groups, _, supported, reading = align_readings(
            [{'text': '찾았다'}], 0, tokenizer, emissions, 0)
        self.assertEqual(groups[0][0], '찾았다')
        self.assertEqual(supported, [True])
        self.assertEqual(reading, 'sino')

    def test_unsupported_number_reading_keeps_supported_alternative(self):
        tokenizer = self.tokenizer()
        tokenizer.vocab = {'열': 2, '개': 3}
        emissions = np.full((5, 100), -20.)
        for frame, token in enumerate([0, 2, 0, 3, 0]):
            emissions[frame, token] = 0.
        _, _, _, supported, reading = align_readings(
            [{'text': '10개'}], 0, tokenizer, emissions, 0)
        self.assertEqual(supported, [True])
        self.assertEqual(reading, 'native')

    def test_liaison_is_selected_from_audio_without_changing_caption(self):
        tokenizer = self.tokenizer()
        tokenizer.vocab = {c: i+2 for i, c in enumerate('철이처리')}
        for spoken, expected in [('처리', 'sino+liaison'), ('철이', 'sino')]:
            emissions = np.full((5, 100), -20.)
            for frame, token in enumerate([0, tokenizer.vocab[spoken[0]], 0,
                                           tokenizer.vocab[spoken[1]], 0]):
                emissions[frame, token] = 0.
            _, groups, frames, supported, reading = align_readings(
                [{'text': '철이'}], 0, tokenizer, emissions, 0)
            self.assertEqual(reading, expected)
            self.assertEqual(groups[0][0], '철이')
            self.assertEqual(supported, [True])
            self.assertTrue(frames[0]['onset_confirmed_by_reading'])

    def tokenizer(self):
        class Tokenizer:
            unk_token_id, pad_token_id, word_delimiter_token_id = 99, 0, 1
            vocab = {c: i+2 for i, c in enumerate('십열개서른삼일영점천')}
            def __call__(self, text, **kwargs):
                return SimpleNamespace(input_ids=[self.vocab.get(c, 99) for c in text])
        return Tokenizer()

    def test_written_caption_survives_pronunciation_conversion(self):
        tokenizer = self.tokenizer()
        tokens, groups = text_tokens('10개?', tokenizer, 'native')
        self.assertEqual(groups[0][0], '10개?')
        self.assertEqual(tokens, [tokenizer.vocab[c] for c in '열개'])
        self.assertEqual(spoken_number_form('30개당', 'native'), '서른개당')
        self.assertEqual(spoken_number_form('30개당', 'sino'), '삼십개당')
        self.assertEqual(spoken_number_form('1,000원', 'sino'), '천원')
        self.assertEqual(spoken_number_form('1.5배', 'native'), '일점오배')

    def test_audio_selects_native_or_sino_instead_of_fixed_number_guess(self):
        tokenizer = self.tokenizer()
        for spoken, expected in [('열개', 'native'), ('십개', 'sino')]:
            ids = [tokenizer.vocab[c] for c in spoken]
            emissions = np.full((5, 100), -20.)
            for frame, token in enumerate([0, ids[0], 0, ids[1], 0]):
                emissions[frame, token] = 0.
            _, groups, _, supported, reading = align_readings(
                [{'text': '10개'}], 0, tokenizer, emissions, 0)
            self.assertEqual(reading, expected)
            self.assertEqual(groups[0][0], '10개')
            self.assertEqual(supported, [True])
