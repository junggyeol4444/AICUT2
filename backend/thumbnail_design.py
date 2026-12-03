"""Thumbnail drafts for a finished video: frame candidates plus a text layout.

Frames are chosen from the rendered MP4 by picture quality only (edge
sharpness, contrast, exposure, measured on small grey samples). The score is a
fixed preset, not a judgement of what happens in the scene, so the user picks
the draft. Text is the user's own words; nothing is generated. Each draft is a
1280x720 JPEG: the frame cropped to 16:9, a darkened panel for legibility and
the text drawn by libass (the same renderer as burned-in subtitles).

The layout is mirrored when its text panel would cover the main person (found by the framing detector the
user turned on for the project; no model is downloaded here) or, after that, where the picture moves.
"""
from __future__ import annotations

import base64
import math
import re
import subprocess
from pathlib import Path
from typing import Callable

from .environment import find_tool

WIDTH, HEIGHT = 1280, 720
LAYOUTS = ('bottom_band', 'left_panel', 'right_panel', 'top_title')
DEFAULT_LAYOUTS = ('bottom_band', 'left_panel', 'top_title')
LAYOUT_NAMES = {'bottom_band': '아래 띠', 'left_panel': '왼쪽 글자판', 'right_panel': '오른쪽 글자판',
                'top_title': '위 큰 글자'}
# When the text panel would cover where the picture moves, the mirrored layout is used instead.
OPPOSITE = {'bottom_band': 'top_title', 'top_title': 'bottom_band', 'left_panel': 'right_panel',
            'right_panel': 'left_panel'}
SAMPLE_W, SAMPLE_H = 64, 36
COLOR = re.compile(r'#[0-9A-Fa-f]{6}')
MAX_LINES, MAX_LINE_CHARS = 3, 24


class ThumbnailDesignError(ValueError):
    pass


def validate_design(request):
    if not isinstance(request, dict):
        raise ThumbnailDesignError('썸네일 조건이 올바르지 않습니다.')
    text = str(request.get('text') or '').replace('\r\n', '\n').strip()
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    if not lines:
        raise ThumbnailDesignError('썸네일 문구를 입력하세요.')
    if len(lines) > MAX_LINES or any(len(line) > MAX_LINE_CHARS for line in lines):
        raise ThumbnailDesignError(f'썸네일 문구는 {MAX_LINES}줄 이하, 한 줄 {MAX_LINE_CHARS}자 이하로 입력하세요.')
    highlight = str(request.get('highlight') or '').strip()
    if highlight and highlight not in '\n'.join(lines):
        raise ThumbnailDesignError('강조할 말은 썸네일 문구 안에 그대로 있어야 합니다.')
    font = str(request.get('font_name') or 'Malgun Gothic').strip()
    if not font or len(font) > 100 or any(char in font for char in ',{}\\\n'):
        raise ThumbnailDesignError('글꼴 이름을 확인하세요.')
    colors = {}
    for key, default in (('text_color', '#FFFFFF'), ('highlight_color', '#FFE400')):
        value = str(request.get(key) or default)
        if not COLOR.fullmatch(value):
            raise ThumbnailDesignError('글자색과 강조색은 #RRGGBB 형식으로 입력하세요.')
        colors[key] = value.upper()
    layouts = request.get('layouts') or list(DEFAULT_LAYOUTS)
    if not isinstance(layouts, list) or not layouts or any(item not in LAYOUTS for item in layouts):
        raise ThumbnailDesignError('배치를 하나 이상 선택하세요.')
    count = request.get('count', 3)
    if type(count) is not int or not 1 <= count <= 6:
        raise ThumbnailDesignError('시안 수는 1~6개로 입력하세요.')
    exclude = request.get('exclude_sec') or []
    if not isinstance(exclude, list) or any(type(value) not in (int, float) or not math.isfinite(value)
                                            or value < 0 for value in exclude):
        raise ThumbnailDesignError('제외할 장면 시각이 올바르지 않습니다.')
    return {'lines': lines, 'highlight': highlight, 'font_name': font, **colors,
            'layouts': list(dict.fromkeys(layouts)), 'count': count, 'exclude_sec': [float(v) for v in exclude]}


def frame_score(gray, width=SAMPLE_W, height=SAMPLE_H):
    """Preset picture-quality score of an 8-bit grey sample (higher is clearer)."""
    pixels = list(gray)
    count = len(pixels)
    mean = sum(pixels) / count
    contrast = min(1.0, math.sqrt(sum((value - mean) ** 2 for value in pixels) / count) / 64)
    edges = 0
    for y in range(height):
        row = y * width
        for x in range(width - 1):
            edges += abs(pixels[row + x + 1] - pixels[row + x])
    for y in range(height - 1):
        row, below = y * width, (y + 1) * width
        for x in range(width):
            edges += abs(pixels[below + x] - pixels[row + x])
    sharpness = min(1.0, edges / ((width - 1) * height + width * (height - 1)) / 24)
    exposure = max(0.0, 40 - mean, mean - 215) / 40
    return round(.55 * sharpness + .45 * contrast - exposure, 6)


def sample_times(duration, samples=24):
    if not math.isfinite(duration) or duration <= 0:
        raise ThumbnailDesignError('영상 길이를 알 수 없습니다.')
    return [round(duration * (.04 + .92 * (index + .5) / samples), 3) for index in range(samples)]


def grab_gray(ffmpeg, video, seconds, runner=subprocess.run):
    result = runner([ffmpeg, '-v', 'error', '-ss', f'{seconds:.3f}', '-i', str(video), '-frames:v', '1',
                     '-vf', f'scale={SAMPLE_W}:{SAMPLE_H}', '-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1'],
                    capture_output=True, check=False, timeout=120)
    data = result.stdout if result.returncode == 0 else b''
    return data if len(data) == SAMPLE_W * SAMPLE_H else None


def choose_frames(scored, count, duration, exclude=()):
    """Best-scored times, spread out and away from previously used times."""
    spacing = duration / (count * 2)
    ranked = sorted(scored, key=lambda item: (-item[1], item[0]))
    for avoid in (True, False):
        picks = []
        for seconds, _ in ranked:
            if avoid and any(abs(seconds - old) < spacing / 2 for old in exclude):
                continue
            if all(abs(seconds - chosen) >= spacing for chosen in picks):
                picks.append(seconds)
            if len(picks) == count:
                return picks
        if picks and not avoid:
            return picks
    return [seconds for seconds, _ in ranked[:count]]


def _ass_color(value):
    return f'&H00{value[5:7]}{value[3:5]}{value[1:3]}'.upper()


def _ass_text(text):
    return text.replace('\\', '＼').replace('{', '｛').replace('}', '｝')


def text_units(line):
    """Approximate rendered width in font-size units (Hangul/CJK ≈ 1, others ≈ 0.6)."""
    return sum(1.0 if ord(char) > 0x2E80 else .6 for char in line) or 1


def layout_box(layout):
    """(alignment, margin_l, margin_r, margin_v, usable_width, max_size)."""
    if layout == 'left_panel':
        return 4, 56, WIDTH - 56 - 560, 0, 560, 120
    if layout == 'right_panel':
        return 6, WIDTH - 56 - 560, 56, 0, 560, 120
    if layout == 'top_title':
        return 8, 60, 60, 36, WIDTH - 120, 132
    return 2, 60, 60, 40, WIDTH - 120, 128


def text_size(design, layout):
    usable, max_size = layout_box(layout)[4:]
    widest = max(text_units(line) for line in design['lines'])
    return int(max(48, min(max_size, usable / widest * .92, (HEIGHT * .5) / len(design['lines']))))


def panel_band(design, layout):
    """Height of a top/bottom text band: it follows the text block (line height ≈ 1.45 × size)."""
    margin = layout_box(layout)[3]
    return min(int(HEIGHT * .6), int(margin + len(design['lines']) * text_size(design, layout) * 1.45 + 24))


def covers(design, layout, point):
    """Whether a layout's text panel lies over a point (0-1 of the thumbnail)."""
    if layout == 'left_panel':
        return point['x'] < 0.5
    if layout == 'right_panel':
        return point['x'] >= 0.5
    band = panel_band(design, layout) / HEIGHT
    return point['y'] <= band if layout == 'top_title' else point['y'] >= 1 - band


def panel_filter(design, layout):
    """Darkened panel behind the text."""
    if layout == 'left_panel':
        return f'drawbox=x=0:y=0:w={WIDTH // 2}:h={HEIGHT}:color=black@0.55:t=fill'
    if layout == 'right_panel':
        return f'drawbox=x={WIDTH // 2}:y=0:w={WIDTH - WIDTH // 2}:h={HEIGHT}:color=black@0.55:t=fill'
    band = panel_band(design, layout)
    if layout == 'top_title':
        return f'drawbox=x=0:y=0:w={WIDTH}:h={band}:color=black@0.4:t=fill'
    return f'drawbox=x=0:y={HEIGHT - band}:w={WIDTH}:h={band}:color=black@0.55:t=fill'


def thumbnail_ass(design, layout):
    alignment, margin_l, margin_r, margin_v = layout_box(layout)[:4]
    size = text_size(design, layout)
    text = r'\N'.join(_ass_text(line) for line in design['lines'])
    if design['highlight']:
        mark = _ass_text(design['highlight'])
        on = '{\\c&H' + _ass_color(design['highlight_color'])[4:] + '&}'
        off = '{\\c&H' + _ass_color(design['text_color'])[4:] + '&}'
        text = text.replace(mark, f'{on}{mark}{off}', 1)
    outline = max(4, round(size / 14))
    return '\n'.join((
        '[Script Info]', 'ScriptType: v4.00+', f'PlayResX: {WIDTH}', f'PlayResY: {HEIGHT}', 'WrapStyle: 0',
        'ScaledBorderAndShadow: yes', '',
        '[V4+ Styles]',
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, '
        'Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, '
        'MarginR, MarginV, Encoding',
        f'Style: Thumb,{design["font_name"]},{size},{_ass_color(design["text_color"])},&H000000FF,&H00000000,'
        f'&H80000000,-1,0,0,0,100,100,0,0,1,{outline},{max(2, outline // 2)},{alignment},{margin_l},{margin_r},'
        f'{margin_v},1', '',
        '[Events]', 'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text',
        f'Dialogue: 0,0:00:00.00,0:00:05.00,Thumb,,0,0,0,,{text}', ''))


def _filter_path(path):
    return Path(path).resolve().as_posix().replace('\\', r'\\').replace(':', r'\:').replace("'", r"\'")


def compose_command(ffmpeg, video, seconds, ass_path, design, layout, output, fonts_dir=None):
    panel = panel_filter(design, layout)
    fonts = f":fontsdir='{_filter_path(fonts_dir)}'" if fonts_dir else ''
    graph = (f'scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},setsar=1,'
             f'eq=contrast=1.06:saturation=1.12,{panel},'
             f"subtitles=filename='{_filter_path(ass_path)}'{fonts}")
    return [ffmpeg, '-v', 'error', '-y', '-ss', f'{seconds:.3f}', '-i', str(video), '-frames:v', '1',
            '-vf', graph, '-q:v', '2', str(output)]


def to_thumbnail(x, y, size=None):
    """A 0-1 point of the whole video picture in the thumbnail's 0-1 coordinates.

    The frame is scaled to cover 1280x720 and cropped in the middle, so points can fall outside 0-1."""
    width, height = size if size and all(size) else (WIDTH, HEIGHT)
    scale = max(WIDTH / width, HEIGHT / height)
    return ((x * width * scale - (width * scale - WIDTH) / 2) / WIDTH,
            (y * height * scale - (height * scale - HEIGHT) / 2) / HEIGHT)


def moving_point(ffmpeg, video, seconds, duration, size=None, runner: Callable = subprocess.run):
    """Where the picture moves around a frame time (±1 s), in thumbnail coordinates, or None."""
    from .motion_focus import MotionFocusError, choose_motion_focus, movement, read_gray_frames
    try:
        frames = read_gray_frames(ffmpeg, video, max(0.0, seconds - 1), min(float(duration), seconds + 1),
                                  runner=runner)
    except MotionFocusError:
        return None
    point, _ = choose_motion_focus(*movement(frames))
    if not point:
        return None
    x, y = to_thumbnail(point['x'], point['y'], size)
    return {'x': round(x, 4), 'y': round(y, 4)} if 0 <= x <= 1 and 0 <= y <= 1 else None


# Upright people have their head at the top of the detector's box, so the point kept clear of text is the
# middle of the box's upper third (lying or upside-down people are not handled).
HEAD_SHARE = 1 / 3


def person_points(people, size=None):
    """Detected people in thumbnail coordinates, biggest first: the middle of each box's upper third, the
    box clipped to the thumbnail and its share of the thumbnail area.

    ``people`` is ``[{'score', 'box'}]`` with boxes as 0-1 of the whole video picture. People whose point
    lies outside the 16:9 crop are left out."""
    result = []
    for person in people or ():
        box = person['box']
        x, y = to_thumbnail(box['x'] + box['width'] / 2, box['y'] + box['height'] * HEAD_SHARE / 2, size)
        if not (0 <= x <= 1 and 0 <= y <= 1):
            continue
        x0, y0 = to_thumbnail(box['x'], box['y'], size)
        x1, y1 = to_thumbnail(box['x'] + box['width'], box['y'] + box['height'], size)
        x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)
        result.append({'x': round(x, 4), 'y': round(y, 4),
                       'box': {'x': round(x0, 4), 'y': round(y0, 4), 'width': round(x1 - x0, 4),
                               'height': round(y1 - y0, 4)},
                       'area': round((x1 - x0) * (y1 - y0), 4)})
    return sorted(result, key=lambda item: -item['area'])


def layout_cost(design, layout, people, motion):
    """(share of the picture taken by the people whose point the panel covers, whether it covers the motion)."""
    return (round(sum(person['area'] for person in people if covers(design, layout, person)), 4),
            bool(motion and covers(design, layout, motion)))


def choose_layout(design, layout, people, motion):
    """Keep the layout unless the mirrored one covers less of what should stay visible.

    People come first: the mirrored layout is used when it covers fewer (smaller) people; on a tie, when it
    uncovers the moving picture. Returns (layout, the layout it replaced or None, 'person'/'motion'/None)."""
    mine, other = layout_cost(design, layout, people, motion), layout_cost(design, OPPOSITE[layout], people, motion)
    if other < mine:
        return OPPOSITE[layout], layout, 'person' if other[0] < mine[0] else 'motion'
    return layout, None, None


PERSON_CHECK_OFF = '프로젝트에서 인물 위치 찾기를 켜지 않아 사람 위치는 보지 않았습니다.'


def find_frame_people(find_people, times):
    """Run the optional person finder; a failure leaves the drafts to the moving-picture check."""
    if find_people is None:
        return {}, {'used': False, 'reason': PERSON_CHECK_OFF}
    try:
        measured = find_people(times)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        return {}, {'used': False, 'reason': '사람 위치를 찾지 못해 움직임만 보고 배치했습니다: ' + str(error)[-300:]}
    people = measured.get('people') or {}
    return people, {'used': True, 'model': measured.get('model'), 'frames': len(times),
                    'frames_with_person': sum(1 for time in times if people.get(time)),
                    'limitation': measured.get('limitation')}


def make_drafts(video, duration, request, output_directory, *, runner: Callable = subprocess.run,
                ffmpeg=None, fonts_dir=None, size=None, find_people: Callable | None = None):
    """``find_people(times)`` optionally returns ``{'people': {time: [{'score', 'box'}, ...]}, ...}`` for
    the chosen frame times (the user's framing detector); people found there are kept clear of text
    before the moving picture is."""
    design = validate_design(request)
    ffmpeg = ffmpeg or find_tool('ffmpeg')
    if not ffmpeg:
        raise ThumbnailDesignError('ffmpeg가 설치되어 있지 않습니다.')
    if not Path(video).is_file():
        raise ThumbnailDesignError('저장된 영상 파일을 찾을 수 없습니다. 먼저 영상을 저장하세요.')
    scored = []
    for seconds in sample_times(float(duration)):
        gray = grab_gray(ffmpeg, video, seconds, runner)
        if gray is not None:
            scored.append((seconds, frame_score(gray)))
    if not scored:
        raise ThumbnailDesignError('영상에서 화면을 읽지 못했습니다.')
    frames = choose_frames(scored, design['count'], float(duration), design['exclude_sec'])
    scores = dict(scored)
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    stamp = len(list(output.glob('draft-*.jpg')))
    drafts = []
    points = {}
    times = [frames[index % len(frames)] for index in range(design['count'])]
    people, person_check = find_frame_people(find_people, list(dict.fromkeys(times)))
    for index, seconds in enumerate(times):
        layout = design['layouts'][index % len(design['layouts'])]
        if seconds not in points:
            points[seconds] = moving_point(ffmpeg, video, seconds, duration, size, runner)
        point, persons = points[seconds], person_points(people.get(seconds), size)
        layout, adjusted_from, basis = choose_layout(design, layout, persons, point)
        number = stamp + index + 1
        ass_path, image = output / f'draft-{number:03d}.ass', output / f'draft-{number:03d}.jpg'
        ass_path.write_text(thumbnail_ass(design, layout), encoding='utf-8-sig')
        result = runner(compose_command(ffmpeg, video, seconds, ass_path, design, layout, image, fonts_dir),
                        capture_output=True, text=True, encoding='utf-8', errors='replace', check=False, timeout=300)
        if result.returncode or not image.is_file():
            raise ThumbnailDesignError((result.stderr or '')[-2000:] or '썸네일 시안을 만들지 못했습니다.')
        drafts.append({'path': str(image), 'time_sec': seconds, 'layout': layout,
                       'layout_name': LAYOUT_NAMES[layout], 'picture_score': scores[seconds],
                       **({'moving_point': point} if point else {}),
                       **({'people': persons,
                           'people_covered': sum(1 for item in persons if covers(design, layout, item))}
                          if persons else {}),
                       **({'layout_adjusted_from': adjusted_from, 'layout_adjusted_basis': basis}
                          if adjusted_from else {})})
    return {'drafts': drafts, 'design': {key: design[key] for key in
            ('lines', 'highlight', 'font_name', 'text_color', 'highlight_color')},
            'basis': 'picture_quality_preset', 'person_check': person_check}


def draft_preview(path, directory):
    """A draft image as a data URL, only from this episode's draft folder."""
    image = Path(path).expanduser().resolve()
    folder = Path(directory).expanduser().resolve()
    if image.parent != folder or not re.fullmatch(r'draft-\d{3}\.jpg', image.name) or not image.is_file():
        raise ThumbnailDesignError('이 영상의 썸네일 시안이 아닙니다.')
    return 'data:image/jpeg;base64,' + base64.b64encode(image.read_bytes()).decode('ascii')
