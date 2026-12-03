"""Rank installed fonts against an observed caption crop.

This compares glyph shapes: the user's caption text is drawn with each
installed font and the binarized drawing is compared with the binarized crop.
The score is a shape similarity between 0 and 1, not a probability and not an
identification of the original font; effects such as outlines, shadows,
gradients or compression change the observed shape. The frame is read into
memory only.
"""
from __future__ import annotations

import io
import math
import os
import subprocess
from pathlib import Path

FONT_SUFFIXES = {'.ttf', '.otf', '.ttc'}


class FontIdentificationError(ValueError):
    pass


def default_font_directories():
    folders = []
    if os.name == 'nt':
        windows = os.environ.get('WINDIR') or 'C:\\Windows'
        folders.append(Path(windows) / 'Fonts')
        local = os.environ.get('LOCALAPPDATA')
        if local:
            folders.append(Path(local) / 'Microsoft' / 'Windows' / 'Fonts')
    else:
        folders.extend([Path('/usr/share/fonts'), Path('/usr/local/share/fonts'), Path.home() / '.fonts',
                        Path('/Library/Fonts'), Path.home() / 'Library' / 'Fonts'])
    return [folder for folder in folders if folder.is_dir()]


def font_files(directories):
    files = []
    for folder in directories:
        root = Path(folder)
        if not root.is_dir():
            raise FontIdentificationError(f'글꼴 폴더를 찾을 수 없습니다: {root}')
        files.extend(path for path in root.rglob('*') if path.suffix.lower() in FONT_SUFFIXES and path.is_file())
    return sorted(set(files))


def _otsu(values):
    import numpy as np
    histogram = np.bincount(values.ravel(), minlength=256).astype(np.float64)
    total = histogram.sum()
    if total == 0:
        raise FontIdentificationError('자막 영역이 비어 있습니다.')
    levels = np.arange(256)
    weight = np.cumsum(histogram)
    mean = np.cumsum(histogram * levels)
    overall = mean[-1]
    between = np.zeros(256)
    valid = (weight > 0) & (weight < total)
    between[valid] = ((overall * weight[valid] / total - mean[valid]) ** 2) / (weight[valid] * (total - weight[valid]))
    return int(np.argmax(between))


def glyph_mask(gray):
    """Binarize with Otsu's threshold; caption glyphs are the minority class."""
    import numpy as np
    threshold = _otsu(gray)
    bright = gray > threshold
    mask = bright if bright.mean() <= 0.5 else ~bright
    rows, columns = np.where(mask)
    if not len(rows):
        raise FontIdentificationError('자막 영역에서 글자 모양을 찾지 못했습니다.')
    return mask[rows.min():rows.max() + 1, columns.min():columns.max() + 1]


def covers(font, text):
    """True when the font draws every visible letter of ``text`` with its own glyph (not the missing-glyph box)."""
    missing = bytes(font.getmask('\U0010fffe'))
    return all(bytes(font.getmask(letter)) != missing for letter in set(text) if not letter.isspace())


def _rendered_mask(font_path, text, height, index=0):
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    size = max(8, int(height * 1.4))
    font = ImageFont.truetype(str(font_path), size=size, index=index)
    if not covers(font, text):
        # Missing letters come out as the font's empty box; comparing those boxes ranks nothing.
        return None, None, None, None
    left, top, right, bottom = font.getbbox(text)
    if right <= left or bottom <= top:
        return None, None, None, None
    canvas = Image.new('L', (right - left + 8, bottom - top + 8), 0)
    ImageDraw.Draw(canvas).text((4 - left, 4 - top), text, fill=255, font=font)
    array = np.asarray(canvas) > 127
    rows, columns = np.where(array)
    if not len(rows):
        return None, None, None, None
    family, style = font.getname()
    return array[rows.min():rows.max() + 1, columns.min():columns.max() + 1], f'{family} {style}'.strip(), family, style


def _resize(mask, shape):
    import numpy as np
    from PIL import Image
    image = Image.fromarray((mask * 255).astype('uint8')).resize((shape[1], shape[0]), Image.BILINEAR)
    return np.asarray(image) > 127


def shape_similarity(observed, rendered):
    """IoU of the two glyph masks at the observed size, weighted by aspect agreement."""
    resized = _resize(rendered, observed.shape)
    union = (observed | resized).sum()
    if not union:
        return 0.0
    overlap = (observed & resized).sum() / union
    ratio_observed = observed.shape[1] / observed.shape[0]
    ratio_rendered = rendered.shape[1] / rendered.shape[0]
    aspect = min(ratio_observed, ratio_rendered) / max(ratio_observed, ratio_rendered)
    return float(overlap * aspect)


def rank_fonts(crop_bytes, text, fonts, *, limit=10):
    import numpy as np
    from PIL import Image
    text = str(text or '').strip()
    if not text or '\n' in text:
        raise FontIdentificationError('자막 영역에 보이는 한 줄의 글자를 그대로 입력하세요.')
    if type(limit) is not int or limit < 1:
        raise FontIdentificationError('표시할 후보 수는 1 이상의 정수여야 합니다.')
    with Image.open(io.BytesIO(crop_bytes)) as image:
        gray = np.asarray(image.convert('L'))
    observed = glyph_mask(gray)
    if observed.shape[0] < 8:
        raise FontIdentificationError('글자 높이가 너무 작아 모양을 비교할 수 없습니다. 더 큰 화면을 사용하세요.')
    candidates, skipped = [], 0
    for path in fonts:
        try:
            rendered, name, family, style = _rendered_mask(path, text, observed.shape[0])
        except (OSError, ValueError):
            skipped += 1
            continue
        if rendered is None:
            skipped += 1
            continue
        candidates.append({'font_name': name, 'family': family, 'style': style, 'path': str(path),
                           'shape_similarity': round(shape_similarity(observed, rendered), 4)})
    if not candidates:
        raise FontIdentificationError('이 글자를 그릴 수 있는 설치된 글꼴을 찾지 못했습니다.')
    candidates.sort(key=lambda item: (-item['shape_similarity'], item['font_name'], item['path']))
    return {'candidates': candidates[:limit], 'compared_font_count': len(candidates), 'skipped_font_count': skipped,
            'observed_glyph_size': {'width': int(observed.shape[1]), 'height': int(observed.shape[0])},
            'basis': 'binarized_glyph_shape_iou',
            'limitation': '입력한 글자를 설치된 글꼴로 그려 모양을 비교한 순위입니다. 원본 글꼴을 확정하지 않으며 외곽선·그림자·압축에 따라 순위가 달라질 수 있습니다.'}


def read_crop(ffmpeg, video, at_sec, box, *, runner=subprocess.run):
    values = [box.get(key) if isinstance(box, dict) else None for key in ('x', 'y', 'width', 'height')]
    if any(type(value) is not int or value < 0 for value in values) or values[2] < 1 or values[3] < 1:
        raise FontIdentificationError('자막 영역은 0 이상의 정수 픽셀 좌표와 크기로 입력하세요.')
    if type(at_sec) not in (int, float) or not math.isfinite(at_sec) or at_sec < 0:
        raise FontIdentificationError('화면 시각을 0 이상의 초로 입력하세요.')
    path = Path(video)
    if not path.is_file():
        raise FontIdentificationError('영상 파일을 찾을 수 없습니다.')
    x, y, width, height = values
    result = runner([ffmpeg, '-v', 'error', '-ss', f'{at_sec:.6f}', '-i', str(path), '-frames:v', '1',
                     '-vf', f'crop={width}:{height}:{x}:{y}', '-f', 'image2pipe', '-c:v', 'png', 'pipe:1'],
                    capture_output=True, stdin=subprocess.DEVNULL, check=False)
    if result.returncode or not result.stdout:
        raise FontIdentificationError('지정한 시각과 영역의 화면을 읽지 못했습니다. 영역이 화면 안에 있는지 확인하세요.')
    return result.stdout
