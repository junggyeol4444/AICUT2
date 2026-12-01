"""Planner-chosen subtitle emphasis: validation, ASS tags and a real libass render."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.subtitles import SubtitleError, default_subtitle_style, validate_emphasis, write_ass_subtitles


def cue(start, end, text, layout, source_start=10.0, source_end=12.0):
    return {'start_sec': start, 'end_sec': end, 'text': text, 'layout_text': layout,
            'source_start_sec': source_start, 'source_end_sec': source_end}


class EmphasisAssTest(unittest.TestCase):
    def test_growing_phrase_keeps_one_layout_and_marks_only_the_chosen_phrase(self):
        emphasis = {'color': '#FFD400', 'scale_percent': 120,
                    'items': [{'text': '대박', 'source_start_sec': 10.0, 'source_end_sec': 12.0}]}
        with tempfile.TemporaryDirectory() as root:
            path = write_ass_subtitles([cue(0, 1, '정말', '정말 대박이다'), cue(1, 2, '정말 대박이다', '정말 대박이다'),
                                        cue(2, 3, '대박 아닌 말', '대박 아닌 말', 30.0, 31.0)],
                                       default_subtitle_style(1080), Path(root) / 'a.ass', 4, emphasis=emphasis)
            lines = [line for line in Path(path).read_text(encoding='utf-8-sig').splitlines()
                     if line.startswith('Dialogue:')]
        # The unspoken rest (from the space on) stays hidden, as without emphasis.
        self.assertIn(r'정말{\alpha&HFF&} {\1c&H00D4FF&\fscx120\fscy120}대박{\1c&HFFFFFF&\fscx100\fscy100}이다', lines[0])
        self.assertIn(r'정말 {\1c&H00D4FF&\fscx120\fscy120}대박{\1c&HFFFFFF&\fscx100\fscy100}이다', lines[1])
        # The same word from a different source moment is not emphasized.
        self.assertNotIn(r'\1c&H00D4FF&', lines[2])

    def test_invalid_settings_are_rejected(self):
        for value in ({'color': 'yellow'}, {'color': '#FFFFFF', 'scale_percent': 300},
                      {'color': '#FFFFFF', 'items': [{'text': '', 'source_start_sec': 1, 'source_end_sec': 2}]}):
            with self.assertRaises(SubtitleError):
                validate_emphasis(value)


class EmphasisPlannerTest(unittest.TestCase):
    def plan(self, decision):
        from backend.local_ai import apply_editing_style
        cuts = [{'cut_id': 'a', 'sequence_order': 1, 'source_start_sec': 10.0, 'source_end_sec': 13.0, 'pacing_mode': 'KEEP'},
                {'cut_id': 'b', 'sequence_order': 2, 'source_start_sec': 20.0, 'source_end_sec': 23.0, 'pacing_mode': 'KEEP'}]
        rows = [{'start_sec': 10.5, 'end_sec': 12.0, 'text': '이건 진짜 대박이다'},
                {'start_sec': 20.5, 'end_sec': 22.0, 'text': '그래서 결국 졌어'}]
        episode = {'timeline': cuts, 'metadata': {}}
        style = {'render_settings': {'subtitle_emphasis': {'color': '#FFD400', 'scale_percent': 120}}}
        with patch('backend.local_ai.chat', return_value=decision):
            apply_editing_style('model', {'episodes': [episode]}, rows, style, frame_rate=30, source_duration=60.0)
        return episode['metadata']['style_edit_plan']

    def test_phrase_must_come_from_the_cited_dialogue(self):
        base = {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': []}
        plan = self.plan({**base, 'subtitle_emphasis': [{'cut_index': 0, 'anchor_index': 0, 'phrase': '대박',
                                                         'reason': '반응의 핵심 단어'}]})
        self.assertEqual(plan['subtitle_emphasis'], [{'text': '대박', 'reason': '반응의 핵심 단어',
                                                     'source_start_sec': 10.5, 'source_end_sec': 12.0}])
        for wrong in ({'cut_index': 0, 'anchor_index': 0, 'phrase': '최고', 'reason': '없는 말'},
                      {'cut_index': 1, 'anchor_index': 3, 'phrase': '졌어', 'reason': '번호 오류'}):
            with self.assertRaises(ValueError):
                self.plan({**base, 'subtitle_emphasis': [wrong]})


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg가 필요합니다.')
class EmphasisRenderTest(unittest.TestCase):
    def test_libass_draws_the_emphasized_word_in_its_colour(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            style = {**default_subtitle_style(360), 'font_size': 60}
            ass = write_ass_subtitles([cue(0, 2, '가나다 라마바', '가나다 라마바')], style, root / 'e.ass', 2,
                                      width=640, height=360, emphasis={'color': '#FFD400', 'scale_percent': 100,
                                      'items': [{'text': '라마바', 'source_start_sec': 10, 'source_end_sec': 12}]})
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=black:s=640x360:d=1',
                            '-vf', f"subtitles='{ass}'", '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                            str(root / 'f.rgb')], check=True)
            frame = np.frombuffer((root / 'f.rgb').read_bytes(), dtype=np.uint8).reshape(360, 640, 3).astype(int)
        yellow = (frame[..., 0] > 200) & (frame[..., 1] > 170) & (frame[..., 2] < 80)
        white = (frame.min(axis=2) > 200)
        self.assertGreater(yellow.sum(), 50)
        self.assertGreater(white.sum(), 50)
        # The emphasized phrase is the second word: yellow pixels sit right of the white ones.
        self.assertGreater(np.nonzero(yellow)[1].mean(), np.nonzero(white)[1].mean())


if __name__ == '__main__':
    unittest.main()
