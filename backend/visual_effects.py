"""Per-cut picture effects that the renderer can reproduce exactly.

A cut's ``visual_effect`` may combine an existing centre zoom with a playback
rate (slow or fast motion, also used for replays), a global colour grade and
user-supplied graphic overlays. Every value is explicit: there is no implicit
look, no guessed font and no automatic overlay asset.
"""
from __future__ import annotations

import math
from fractions import Fraction
from pathlib import Path

RATE_RANGE = (0.25, 4.0)
COLOR_RANGES = {'brightness': (-1.0, 1.0), 'contrast': (0.0, 3.0), 'saturation': (0.0, 3.0), 'gamma': (0.1, 10.0)}
OVERLAY_IMAGE_TYPES = {'.png', '.webp', '.jpg', '.jpeg'}


class VisualEffectError(ValueError):
    pass


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_color_grade(color):
    if not isinstance(color, dict) or not color or set(color) - set(COLOR_RANGES):
        raise VisualEffectError('색보정은 밝기·대비·채도·감마 값으로 지정하세요.')
    for key, value in color.items():
        low, high = COLOR_RANGES[key]
        if not _finite(value) or not low <= value <= high:
            raise VisualEffectError(f'색보정 {key} 값은 {low}~{high} 범위여야 합니다.')
    return {key: float(color[key]) for key in sorted(color)}


def validate_overlay(overlay, *, check_file=True):
    required = ('path', 'x', 'y', 'width_ratio')
    if not isinstance(overlay, dict) or any(key not in overlay for key in required):
        raise VisualEffectError('그래픽 오버레이에는 이미지 파일과 위치·크기가 필요합니다.')
    allowed = {*required, 'opacity', 'name', 'description', 'start_sec', 'end_sec'}
    if set(overlay) - allowed:
        raise VisualEffectError('지원하지 않는 그래픽 오버레이 설정입니다.')
    path = overlay['path']
    if not isinstance(path, str) or not path.strip() or Path(path).suffix.lower() not in OVERLAY_IMAGE_TYPES:
        raise VisualEffectError('그래픽 오버레이는 PNG·WEBP·JPG 이미지 파일이어야 합니다.')
    if check_file and not Path(path).is_file():
        raise VisualEffectError('그래픽 오버레이 이미지 파일을 찾을 수 없습니다.')
    for key in ('x', 'y'):
        if not _finite(overlay[key]) or not 0 <= overlay[key] <= 1:
            raise VisualEffectError('오버레이 위치는 화면 비율 0~1로 입력하세요.')
    if not _finite(overlay['width_ratio']) or not 0 < overlay['width_ratio'] <= 1:
        raise VisualEffectError('오버레이 너비는 화면 너비 대비 0보다 크고 1 이하여야 합니다.')
    opacity = overlay.get('opacity', 1.0)
    if not _finite(opacity) or not 0 < opacity <= 1:
        raise VisualEffectError('오버레이 불투명도는 0보다 크고 1 이하여야 합니다.')
    result = {'path': path, 'x': float(overlay['x']), 'y': float(overlay['y']),
              'width_ratio': float(overlay['width_ratio']), 'opacity': float(opacity)}
    for key in ('name', 'description'):
        if key in overlay:
            if not isinstance(overlay[key], str):
                raise VisualEffectError('오버레이 이름과 용도는 문자열이어야 합니다.')
            result[key] = overlay[key]
    if 'start_sec' in overlay or 'end_sec' in overlay:
        start, end = overlay.get('start_sec', 0.0), overlay.get('end_sec')
        if not _finite(start) or start < 0 or (end is not None and (not _finite(end) or end <= start)):
            raise VisualEffectError('오버레이 표시 시간이 올바르지 않습니다.')
        result['start_sec'] = float(start)
        if end is not None:
            result['end_sec'] = float(end)
    return result


ZOOM_MOTIONS = ('static', 'push_in')
VERTICAL_MODES = ('auto', 'subject_crop', 'blur_fill', 'split_facecam')


def validate_focus(focus):
    """A framing point measured on the source picture (0–1 of width and height)."""
    if not isinstance(focus, dict) or set(focus) - {'x', 'y', 'basis', 'box'} or 'x' not in focus or 'y' not in focus:
        raise VisualEffectError('화면 기준점은 가로·세로 비율로 지정하세요.')
    result = {}
    for key in ('x', 'y'):
        if not _finite(focus[key]) or not 0 <= focus[key] <= 1:
            raise VisualEffectError('화면 기준점은 0~1 비율이어야 합니다.')
        result[key] = float(focus[key])
    if 'basis' in focus:
        if not isinstance(focus['basis'], str):
            raise VisualEffectError('화면 기준점 근거는 문자열이어야 합니다.')
        result['basis'] = focus['basis']
    if 'box' in focus:
        result['box'] = validate_region(focus['box'], '인물 영역')
    return result


def validate_region(region, name='화면 영역'):
    if not isinstance(region, dict) or set(region) != {'x', 'y', 'width', 'height'}:
        raise VisualEffectError(f'{name}은 x·y·width·height 비율로 지정하세요.')
    values = {key: region[key] for key in ('x', 'y', 'width', 'height')}
    if (any(not _finite(value) for value in values.values()) or values['x'] < 0 or values['y'] < 0
            or values['width'] <= 0 or values['height'] <= 0
            or values['x'] + values['width'] > 1 + 1e-9 or values['y'] + values['height'] > 1 + 1e-9):
        raise VisualEffectError(f'{name}은 화면 안의 0~1 비율이어야 합니다.')
    return {key: float(value) for key, value in values.items()}


def _clamped_offset(center, size, limit):
    """FFmpeg expression for a window of ``size`` centred on ``center`` inside ``limit``."""
    return f"max(0\\,min({limit}-{size}\\,{center:.6g}*{limit}-{size}/2))"


def subject_crop_filters(width, height, focus):
    """Crop the source to the output aspect around a measured horizontal point."""
    x = focus['x'] if focus else 0.5
    return [f"crop=w='min(iw\\,ih*{width}/{height})':h='min(ih\\,iw*{height}/{width})'"
            f":x='{_clamped_offset(x, 'out_w', 'in_w')}':y='(in_h-out_h)/2'",
            f"scale={width}:{height}"]


def zoom_filters(width, height, ratio, focus=None, motion='static', frames=None, rate=None):
    """Crop the output canvas by ``ratio`` around ``focus``.

    ``push_in`` grows from 1 to ``ratio`` over ``frames`` output frames and must
    run after the frame clock (constant ``rate``); it uses FFmpeg ``zoompan``,
    whose window position is whole pixels.
    """
    fx, fy = (focus['x'], focus['y']) if focus else (0.5, 0.5)
    if motion == 'push_in' and frames and rate:
        last = max(1, int(frames) - 1)
        return [f"zoompan=z='1+{ratio - 1:.6g}*min(on/{last}\\,1)'"
                f":x='max(0\\,min(iw-iw/zoom\\,{fx:.6g}*iw-iw/zoom/2))'"
                f":y='max(0\\,min(ih-ih/zoom\\,{fy:.6g}*ih-ih/zoom/2))'"
                f":d=1:s={width}x{height}:fps={rate}", 'setsar=1']
    zoom_w, zoom_h = int(width / ratio), int(height / ratio)
    if focus is None:
        return [f"crop={zoom_w}:{zoom_h}:(iw-ow)/2:(ih-oh)/2,scale={width}:{height}"]
    return [f"crop={zoom_w}:{zoom_h}:x='{_clamped_offset(fx, 'out_w', 'in_w')}':y='{_clamped_offset(fy, 'out_h', 'in_h')}'",
            f"scale={width}:{height}"]


def validate_visual_effect(effect, *, check_files=True):
    """Return a normalized effect dict. ``{}`` means no picture effect."""
    if effect in (None, '', 'none'):
        return {}
    if isinstance(effect, str):
        effect = {'type': effect}
    if not isinstance(effect, dict):
        raise VisualEffectError('컷 효과 형식이 올바르지 않습니다.')
    allowed = {'type', 'ratio', 'playback_rate', 'replay', 'color', 'overlays', 'reason', 'focus', 'zoom_motion'}
    if set(effect) - allowed:
        raise VisualEffectError('지원하지 않는 컷 효과가 포함되어 있습니다.')
    result = {}
    kind = effect.get('type')
    if kind not in (None, 'none', 'zoom', 'effects'):
        raise VisualEffectError('지원하지 않는 컷 효과 종류입니다.')
    if kind == 'zoom':
        # Legacy timelines stored a bare 'zoom'; the renderer always used 1.08x.
        ratio = effect.get('ratio', 1.08)
        if not _finite(ratio) or not 1 <= ratio <= 1.5:
            raise VisualEffectError('확대 비율은 1~1.5배여야 합니다.')
        result.update(type='zoom', ratio=ratio)
    elif 'ratio' in effect:
        raise VisualEffectError('확대 비율은 확대 효과에만 지정할 수 있습니다.')
    if 'zoom_motion' in effect:
        if effect['zoom_motion'] not in ZOOM_MOTIONS:
            raise VisualEffectError('확대 움직임은 고정 또는 점점 확대만 지정할 수 있습니다.')
        if kind != 'zoom':
            raise VisualEffectError('확대 움직임은 확대 효과에만 지정할 수 있습니다.')
        if effect['zoom_motion'] != 'static':
            result['zoom_motion'] = effect['zoom_motion']
    if 'focus' in effect:
        result['focus'] = validate_focus(effect['focus'])
    if 'playback_rate' in effect:
        rate = effect['playback_rate']
        if not _finite(rate) or not RATE_RANGE[0] <= rate <= RATE_RANGE[1]:
            raise VisualEffectError(f'재생 속도는 {RATE_RANGE[0]}~{RATE_RANGE[1]}배여야 합니다.')
        if rate != 1:
            result['playback_rate'] = float(rate)
    if 'replay' in effect:
        if type(effect['replay']) is not bool:
            raise VisualEffectError('리플레이 표시는 참/거짓 값이어야 합니다.')
        if effect['replay']:
            result['replay'] = True
    if 'color' in effect:
        result['color'] = validate_color_grade(effect['color'])
    if 'overlays' in effect:
        overlays = effect['overlays']
        if not isinstance(overlays, list) or not overlays:
            raise VisualEffectError('오버레이 목록이 올바르지 않습니다.')
        result['overlays'] = [validate_overlay(item, check_file=check_files) for item in overlays]
    if 'reason' in effect:
        if not isinstance(effect['reason'], str):
            raise VisualEffectError('효과 선택 이유는 문자열이어야 합니다.')
        if result:
            result['reason'] = effect['reason']
    if result and 'type' not in result:
        result['type'] = 'effects'
    return result


def playback_rate(cut):
    effect = cut.get('visual_effect') or {}
    if isinstance(effect, dict) and _finite(effect.get('playback_rate')) and effect['playback_rate'] > 0:
        return float(effect['playback_rate'])
    return 1.0


def output_span(cut):
    """Seconds this cut occupies on the output timeline."""
    return (float(cut['source_end_sec']) - float(cut['source_start_sec'])) / playback_rate(cut)


def exact_output_span(cut):
    """Exact rational output length used by the shared frame clock."""
    start, end = Fraction(str(cut['source_start_sec'])), Fraction(str(cut['source_end_sec']))
    return (end - start) / Fraction(str(playback_rate(cut)))


def stretch_filter(rate, method='atempo'):
    """Audio tempo change for a retimed cut.

    ``rubberband`` (crisp transients, short window) keeps sound onsets close to
    their place: measured on a tone burst at 0.5x, the half-level onset moved
    about 13 ms early versus about 38 ms with ``atempo``. It needs an FFmpeg
    built with librubberband; ``atempo`` is the fallback.
    """
    if method == 'rubberband':
        return f'rubberband=tempo={float(rate):.9g}:transients=crisp:window=short'
    return atempo_chain(rate)


def atempo_chain(rate):
    """FFmpeg atempo accepts 0.5–100 per stage; chain stages for slower rates."""
    if not RATE_RANGE[0] <= rate <= RATE_RANGE[1]:
        raise VisualEffectError('재생 속도가 지원 범위를 벗어났습니다.')
    stages, remaining = [], rate
    while remaining < 0.5:
        stages.append(0.5)
        remaining /= 0.5
    stages.append(remaining)
    return ','.join(f'atempo={value:.9g}' for value in stages)


def color_filter(color):
    color = validate_color_grade(color)
    values = {'brightness': 0.0, 'contrast': 1.0, 'saturation': 1.0, 'gamma': 1.0, **color}
    return ('eq=' + ':'.join(f'{key}={values[key]:.6g}' for key in ('brightness', 'contrast', 'saturation', 'gamma')))


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def frame_statistics(image_bytes):
    """Mean/stdev of luma and mean saturation of one decoded still (0–1 scale)."""
    import io
    import numpy as np
    from PIL import Image
    with Image.open(io.BytesIO(image_bytes)) as image:
        rgb = np.asarray(image.convert('RGB'), dtype=np.float64) / 255.0
    luma = rgb @ np.array([0.299, 0.587, 0.114])
    high, low = rgb.max(axis=2), rgb.min(axis=2)
    saturation = np.where(high > 0, (high - low) / np.where(high > 0, high, 1), 0)
    return {'luma_mean': float(luma.mean()), 'luma_std': float(luma.std()),
            'saturation_mean': float(saturation.mean())}


def derive_color_grade(pairs):
    """Estimate one global linear grade from reviewed source/output still pairs.

    Each pair is ``(source_stats, output_stats)`` from ``frame_statistics``. The
    estimate models eq's contrast around mid grey and an offset for brightness;
    it cannot reproduce curves, LUTs, masks or per-shot grading, and the result
    is returned with the spread between pairs so a reviewer can reject it.
    """
    usable = [(s, o) for s, o in pairs if s['luma_std'] > 1e-3 and s['saturation_mean'] > 1e-3]
    if len(usable) < 2:
        raise VisualEffectError('색보정을 추정하려면 대비와 색이 있는 원본·완성본 화면 쌍이 두 개 이상 필요합니다.')
    contrasts = [o['luma_std'] / s['luma_std'] for s, o in usable]
    contrast = min(max(_median(contrasts), COLOR_RANGES['contrast'][0]), COLOR_RANGES['contrast'][1])
    offsets = [o['luma_mean'] - ((s['luma_mean'] - 0.5) * contrast + 0.5) for s, o in usable]
    brightness = min(max(_median(offsets), -1.0), 1.0)
    saturations = [o['saturation_mean'] / s['saturation_mean'] for s, o in usable]
    saturation = min(max(_median(saturations), 0.0), 3.0)
    spread = {'contrast': max(contrasts) - min(contrasts), 'brightness': max(offsets) - min(offsets),
              'saturation': max(saturations) - min(saturations)}
    return {'color': {'brightness': round(brightness, 4), 'contrast': round(contrast, 4),
                      'saturation': round(saturation, 4)},
            'pair_count': len(usable), 'spread': spread, 'basis': 'paired_still_luma_saturation_statistics',
            'limitation': '화면 전체의 평균 밝기·대비·채도 차이로 추정한 단일 보정값입니다. 곡선·LUT·부분 보정은 재현하지 않습니다.'}


def read_still(ffmpeg, path, at_sec, *, runner=None):
    import subprocess
    runner = runner or subprocess.run
    if type(at_sec) not in (int, float) or not math.isfinite(at_sec) or at_sec < 0:
        raise VisualEffectError('화면 시각은 0 이상의 초여야 합니다.')
    if not Path(path).is_file():
        raise VisualEffectError('영상 파일을 찾을 수 없습니다.')
    result = runner([ffmpeg, '-v', 'error', '-ss', f'{at_sec:.6f}', '-i', str(path), '-frames:v', '1',
                     '-vf', 'scale=320:-2', '-f', 'image2pipe', '-c:v', 'png', 'pipe:1'],
                    capture_output=True, stdin=subprocess.DEVNULL, check=False)
    if result.returncode or not result.stdout:
        raise VisualEffectError(f'{at_sec:g}초 화면을 읽지 못했습니다.')
    return result.stdout


def measure_color_grade(ffmpeg, source, output, pairs, *, runner=None):
    """Read each reviewed time pair into memory and estimate one global grade."""
    if not isinstance(pairs, list) or len(pairs) < 2:
        raise VisualEffectError('원본·완성본 화면 시각 쌍을 두 개 이상 입력하세요.')
    measured = []
    for pair in pairs:
        if not isinstance(pair, dict):
            raise VisualEffectError('화면 시각 쌍 형식이 올바르지 않습니다.')
        measured.append((frame_statistics(read_still(ffmpeg, source, pair.get('source_sec'), runner=runner)),
                         frame_statistics(read_still(ffmpeg, output, pair.get('output_sec'), runner=runner))))
    return derive_color_grade(measured)


# Transitions between two adjacent retained cuts. Keys are stored in edit plans;
# values are FFmpeg ``xfade`` transition names. ``cross_dissolve`` is the usual
# editor dissolve (xfade "fade"), not xfade's pixel-noise "dissolve".
CROSS_TRANSITIONS = {
    'cross_dissolve': 'fade', 'dip_to_black': 'fadeblack', 'dip_to_white': 'fadewhite',
    'wipe_left': 'wipeleft', 'wipe_right': 'wiperight', 'wipe_up': 'wipeup', 'wipe_down': 'wipedown',
    'slide_left': 'slideleft', 'slide_right': 'slideright', 'slide_up': 'slideup', 'slide_down': 'slidedown',
    'circle_open': 'circleopen', 'circle_close': 'circleclose', 'zoom_in': 'zoomin',
}
CROSS_TRANSITION_LABELS = {
    'cross_dissolve': '디졸브(교차 페이드)', 'dip_to_black': '검은 화면 거쳐 전환', 'dip_to_white': '흰 화면 거쳐 전환',
    'wipe_left': '왼쪽으로 닦아내기', 'wipe_right': '오른쪽으로 닦아내기', 'wipe_up': '위로 닦아내기',
    'wipe_down': '아래로 닦아내기', 'slide_left': '왼쪽으로 밀기', 'slide_right': '오른쪽으로 밀기',
    'slide_up': '위로 밀기', 'slide_down': '아래로 밀기', 'circle_open': '원형으로 열기',
    'circle_close': '원형으로 닫기', 'zoom_in': '확대하며 전환',
}
CROSS_DURATION_RANGE = (0.04, 3.0)


def validate_cross_transition_setting(setting):
    """A style's transition choice: one type and one duration, chosen by the user."""
    if not isinstance(setting, dict) or set(setting) - {'type', 'duration_sec'}:
        raise VisualEffectError('화면 전환 설정은 종류와 길이로 지정하세요.')
    kind, seconds = setting.get('type'), setting.get('duration_sec')
    if kind not in CROSS_TRANSITIONS:
        raise VisualEffectError('지원하지 않는 화면 전환 종류입니다.')
    low, high = CROSS_DURATION_RANGE
    if not _finite(seconds) or not low <= seconds <= high:
        raise VisualEffectError(f'화면 전환 길이는 {low}~{high}초여야 합니다.')
    return {'type': kind, 'duration_sec': float(seconds)}


def validate_cross_transitions(transitions, cut_count):
    """Normalize planned transitions between cut ``after_cut`` and ``after_cut + 1``."""
    if not isinstance(transitions, (list, tuple)):
        raise VisualEffectError('화면 전환 목록이 올바르지 않습니다.')
    result, seen = [], set()
    for item in transitions:
        if not isinstance(item, dict) or set(item) - {'after_cut', 'type', 'duration_sec', 'reason', 'basis'}:
            raise VisualEffectError('화면 전환 항목이 올바르지 않습니다.')
        after = item.get('after_cut')
        if type(after) is not int or not 0 <= after < cut_count - 1 or after in seen:
            raise VisualEffectError('화면 전환 위치가 올바르지 않거나 중복되었습니다.')
        seen.add(after)
        setting = validate_cross_transition_setting({'type': item.get('type'), 'duration_sec': item.get('duration_sec')})
        normalized = {'after_cut': after, **setting}
        for key in ('reason', 'basis'):
            if key in item:
                if not isinstance(item[key], str):
                    raise VisualEffectError('화면 전환 이유는 문자열이어야 합니다.')
                normalized[key] = item[key]
        result.append(normalized)
    return sorted(result, key=lambda value: value['after_cut'])


def cross_transition_frames(transitions, counts, rate):
    """Split each transition into frames taken before and after its cut point.

    A transition of ``D`` frames uses ``tail`` handle frames of the earlier cut
    (source after its out point) and ``head`` handle frames of the later cut
    (source before its in point), so the output length is unchanged. Returns
    ``(pre, post, lengths)`` per cut and the per-transition frame counts.
    """
    pre, post = [0] * len(counts), [0] * len(counts)
    frames = {}
    for item in transitions:
        total = max(2, int(round(float(item['duration_sec']) * float(rate))))
        before, after = total // 2, total - total // 2
        index = item['after_cut']
        # The later cut's head plays before the cut point, the earlier cut's tail after it.
        post[index], pre[index + 1] = after, before
        frames[index] = (before, after, total)
    for index, count in enumerate(counts):
        # Transition regions inside one cut's own frames must not overlap.
        used = (frames.get(index - 1, (0, 0, 0))[1] if index else 0) + frames.get(index, (0, 0, 0))[0]
        if used > count:
            raise VisualEffectError(f'컷 {index + 1}이 앞뒤 화면 전환 길이보다 짧습니다.')
    return pre, post, frames


def transition_source_handles(cuts, pre, post, rate):
    """Source seconds needed before and after each cut for its transition handles."""
    handles = []
    for cut, before, after in zip(cuts, pre, post):
        speed = playback_rate(cut)
        handles.append((float(Fraction(before, 1) / Fraction(rate)) * speed,
                        float(Fraction(after, 1) / Fraction(rate)) * speed))
    return handles
