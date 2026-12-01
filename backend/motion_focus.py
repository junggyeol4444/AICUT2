"""Where the picture moves, for cuts with no detected person (games, screens, scenery).

Small grey frames (64x36, at most 4 per second) are read from the cut and the
absolute differences between consecutive frames are added up per pixel. If the
movement is concentrated (the best third-of-the-width column band holds at least
1.6 times its share of all movement), its weighted centre becomes the cut's focus
with basis ``motion_activity``. Movement spread over the whole picture (camera
pans, first-person turning) or a still picture gives no focus, and the renderer
keeps its usual centre / blurred-fill framing. These thresholds are fixed presets.
"""
from __future__ import annotations

import math
import subprocess
from typing import Callable

VERSION = 'motion-focus-v1'
WIDTH, HEIGHT = 64, 36
BAND_FRACTION = 1 / 3
MIN_CONCENTRATION = 1.6
MIN_MEAN_CHANGE = 0.8  # grey levels per pixel between consecutive samples
MAX_FRAMES = 96
LIMITATION = ('화면에서 움직임이 몰린 곳일 뿐 중요한 대상인지는 판단하지 않습니다. 채팅창처럼 계속 바뀌는 '
              '화면 요소도 움직임으로 잡힐 수 있습니다.')


class MotionFocusError(ValueError):
    pass


def read_gray_frames(ffmpeg, source, start, end, *, runner: Callable = subprocess.run):
    duration = end - start
    if not math.isfinite(duration) or duration <= 0:
        raise MotionFocusError('컷 시간 범위가 올바르지 않습니다.')
    rate = max(0.5, min(4.0, MAX_FRAMES / duration))
    command = [ffmpeg, '-v', 'error', '-nostdin', '-skip_loop_filter', 'all', '-ss', f'{start:.3f}',
               '-t', f'{duration:.3f}', '-i', str(source), '-map', '0:v:0', '-an', '-sn', '-dn',
               '-vf', f'fps={rate:g},scale={WIDTH}:{HEIGHT}:flags=area,format=gray',
               '-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1']
    result = runner(command, capture_output=True, check=False)
    if result.returncode:
        stderr = result.stderr.decode('utf-8', 'replace') if isinstance(result.stderr, bytes) else result.stderr
        raise MotionFocusError((stderr or '')[-2000:] or '컷 화면을 읽지 못했습니다.')
    size = WIDTH * HEIGHT
    data = result.stdout or b''
    return [data[offset:offset + size] for offset in range(0, len(data) - size + 1, size)]


def movement(frames, exclude=None):
    """Summed absolute change per pixel, and the mean change per pixel per frame pair."""
    energy = [0.0] * (WIDTH * HEIGHT)
    for before, after in zip(frames, frames[1:]):
        for index in range(len(energy)):
            energy[index] += abs(after[index] - before[index])
    if exclude:
        # The facecam the user marked is a person's camera, not where the game action is.
        left, top = int(exclude['x'] * WIDTH), int(exclude['y'] * HEIGHT)
        right = math.ceil((exclude['x'] + exclude['width']) * WIDTH)
        bottom = math.ceil((exclude['y'] + exclude['height']) * HEIGHT)
        for y in range(max(0, top), min(HEIGHT, bottom)):
            for x in range(max(0, left), min(WIDTH, right)):
                energy[y * WIDTH + x] = 0.0
    pairs = max(1, len(frames) - 1)
    return energy, sum(energy) / (WIDTH * HEIGHT * pairs)


def choose_motion_focus(energy, mean_change):
    """Focus point for concentrated movement, else None. Returns (focus, concentration)."""
    total = sum(energy)
    if mean_change < MIN_MEAN_CHANGE or total <= 0:
        return None, 0.0
    columns = [sum(energy[y * WIDTH + x] for y in range(HEIGHT)) for x in range(WIDTH)]
    band = max(1, round(WIDTH * BAND_FRACTION))
    start = max(range(WIDTH - band + 1), key=lambda left: sum(columns[left:left + band]))
    share = sum(columns[start:start + band]) / total
    concentration = share / (band / WIDTH)
    if concentration < MIN_CONCENTRATION:
        return None, round(concentration, 3)
    weight = sum(columns[start:start + band])
    x = sum((column + 0.5) * columns[column] for column in range(start, start + band)) / weight / WIDTH
    rows = [sum(energy[y * WIDTH + column] for column in range(start, start + band)) for y in range(HEIGHT)]
    y = sum((row + 0.5) * rows[row] for row in range(HEIGHT)) / sum(rows) / HEIGHT
    return {'x': round(x, 6), 'y': round(y, 6), 'basis': 'motion_activity'}, round(concentration, 3)


def measure_motion_focus(ffmpeg, source, cuts, *, exclude=None, runner: Callable = subprocess.run):
    """cuts: [{'index', 'start_sec', 'end_sec'}] → {'focus': {index: point}, 'cuts': [...details]}."""
    focus, details = {}, []
    for cut in cuts:
        frames = read_gray_frames(ffmpeg, source, float(cut['start_sec']), float(cut['end_sec']), runner=runner)
        energy, mean_change = movement(frames, exclude)
        point, concentration = choose_motion_focus(energy, mean_change)
        details.append({'index': cut['index'], 'sampled_frames': len(frames), 'mean_change': round(mean_change, 3),
                        'concentration': concentration, 'focus': point})
        if point:
            focus[str(cut['index'])] = point
    return {'version': VERSION, 'focus': focus, 'cuts': details, 'limitation': LIMITATION}


def motion_focus_request(timeline, *, portrait_crop=False):
    """Cuts that will use a focus point but have none: zoomed cuts, and every cut of a cropped portrait video."""
    request = []
    for index, cut in enumerate(timeline):
        if cut.get('pacing_mode') == 'CUT':
            continue
        effect = cut.get('visual_effect')
        effect = {'type': effect} if isinstance(effect, str) else (effect or {})
        if effect.get('focus'):
            continue
        if portrait_crop or effect.get('type') == 'zoom':
            request.append({'index': index, 'start_sec': float(cut['source_start_sec']),
                            'end_sec': float(cut['source_end_sec'])})
    return request
