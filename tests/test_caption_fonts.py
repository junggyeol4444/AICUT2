"""Caption fonts: installed fonts ranked against measured captions, confirmed by the user, used in new edits."""
import io
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import reference_learning as rl
from backend.reference_style_jobs import confirmed_fonts

NOTO = [path for path in Path('/usr/share/fonts').rglob('NotoSansCJK-Bold.ttc')] if Path('/usr/share/fonts').is_dir() else []
DEJAVU = [path for path in Path('/usr/share/fonts').rglob('DejaVuSans.ttf')] if Path('/usr/share/fonts').is_dir() else []


def caption_png(font_path, text, size=40):
    """White letters with a black outline on a grey textured picture, as a caption crop."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(font_path), size=size)
    left, top, right, bottom = font.getbbox(text)
    width, height = right - left + 24, bottom - top + 24
    random = np.random.RandomState(1)
    picture = Image.fromarray(random.randint(90, 140, (height, width)).astype('uint8')).convert('RGB')
    ImageDraw.Draw(picture).text((12 - left, 12 - top), text, font=font, fill=(255, 255, 255), stroke_width=3,
                                 stroke_fill=(0, 0, 0))
    buffer = io.BytesIO()
    picture.save(buffer, format='PNG')
    return buffer.getvalue()


@unittest.skipUnless(NOTO and DEJAVU, 'Noto Sans CJK and DejaVu fonts needed')
class RankTests(unittest.TestCase):
    def test_the_font_a_caption_was_drawn_with_ranks_first_among_installed_ones(self):
        from backend import reference_style_worker as worker
        tracks = [{'lines': [{'text': text, 'box': [0, 0, 10, 10]}], 'best_sec': 1.0, 'score': 0.95}
                  for text in ('작업에 들어갔다', '장동련 홍익대 교수가')]
        pictures = {1: caption_png(NOTO[0], '작업에 들어갔다'), 2: caption_png(NOTO[0], '장동련 홍익대 교수가')}
        calls = iter([1, 2])
        with patch.object(worker, '_line_png', side_effect=lambda *args: pictures[next(calls)]):
            found = worker.font_pass({'ffmpeg': 'ffmpeg', 'video': 'v.mp4'}, {'speech_captions': tracks, 'other_captions': []},
                                     (1280, 720), fonts=[NOTO[0], DEJAVU[0]])
        speech = found['speech_captions']
        self.assertEqual(speech['measured'], 2)
        self.assertTrue(speech['candidates'][0]['font_name'].startswith('Noto Sans CJK'), speech)
        self.assertIn('family', speech['candidates'][0])
        self.assertNotIn('other_captions', found)

    def test_short_reads_are_not_compared(self):
        from backend import reference_style_worker as worker
        tracks = [{'lines': [{'text': '헉!', 'box': [0, 0, 10, 10]}], 'best_sec': 1.0, 'score': 0.99}]
        with patch.object(worker, '_line_png', side_effect=AssertionError('not read')):
            self.assertEqual(worker.font_pass({'ffmpeg': 'f', 'video': 'v'}, {'other_captions': tracks}, (1280, 720),
                                              fonts=[NOTO[0]]), {})


class ConfirmTests(unittest.TestCase):
    result = {'captions': {'speech_captions': {'font_candidates': {'measured': 2, 'candidates': [
        {'font_name': 'Noto Sans CJK JP Bold', 'similarity': 0.62}, {'font_name': 'DejaVu Sans Book', 'similarity': 0.2}]}}}}

    def test_only_offered_candidates_can_be_confirmed(self):
        self.assertEqual(confirmed_fonts(self.result, {'speech_captions': 'Noto Sans CJK JP Bold', 'other_captions': ''},
                                         ['captions']),
                         {'speech_captions': {'font_name': 'Noto Sans CJK JP Bold', 'similarity': 0.62}})
        self.assertEqual(confirmed_fonts(self.result, None, ['cuts']), {})
        for fonts, parts in (({'speech_captions': 'Arial'}, ['captions']), ({'other_captions': 'Noto Sans CJK JP Bold'}, ['captions']),
                             ({'speech_captions': 'Noto Sans CJK JP Bold'}, ['cuts'])):
            with self.assertRaises(ValueError):
                confirmed_fonts(self.result, fonts, parts)

    def test_the_learned_look_uses_the_confirmed_font(self):
        style_entry = {'video': {'height': 1080, 'read_height': 1080}, 'parts': {'captions': {'speech_captions': {
            'band': 'bottom', 'bottom_margin': 0.08, 'glyph_height_ratio': 0.04, 'characters': {'median': 12, 'p90': 18},
            'emphasis': {'share': 0},
            'look': {'kind': 'outline', 'fill_color': '#FFFFFF', 'outline_color': '#000000', 'outline_px': 4}}}},
            'confirmed_fonts': {'speech_captions': {'font_name': 'Noto Sans CJK JP Bold', 'similarity': 0.62}}}
        style = {'name': 's', 'category': 'c', 'reference_learning': [style_entry]}
        self.assertEqual(rl.apply(style)['subtitle_style']['font_name'], 'Noto Sans CJK JP Bold')
        self.assertTrue(any('글꼴은 측정 후보에서 확인한 Noto Sans CJK JP Bold' in line for line in rl.describe(style)))
        # Without a confirmed font (or with a name the subtitle file cannot hold) the default stays.
        plain = {**style, 'reference_learning': [{**style_entry, 'confirmed_fonts': {}}]}
        self.assertEqual(rl.apply(plain)['subtitle_style']['font_name'], rl.DEFAULT_FONT)
        broken = {**style, 'reference_learning': [{**style_entry, 'confirmed_fonts': {'speech_captions': {'font_name': 'A,B'}}}]}
        self.assertEqual(rl.apply(broken)['subtitle_style']['font_name'], rl.DEFAULT_FONT)


if __name__ == '__main__':
    unittest.main()
