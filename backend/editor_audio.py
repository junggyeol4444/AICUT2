"""Lossless music media for separately editable editor audio tracks."""
import math
import os
import subprocess
from fractions import Fraction
from pathlib import Path
from .environment import find_tool


def prepare_editor_music(cues, directory, fps, total_frames, runner=subprocess.run):
    if not cues:
        return []
    ffmpeg = find_tool('ffmpeg')
    if not ffmpeg:
        raise ValueError('편집기 음악 트랙을 준비하려면 FFmpeg가 필요합니다.')
    plans = []
    for cue in cues:
        values = {key: float(cue[key]) for key in ('start_sec', 'end_sec', 'gain_db', 'fade_in_sec', 'fade_out_sec')}
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError('음악 트랙의 시간과 음량이 올바르지 않습니다.')
        start, end = [round(Fraction(str(cue[key])) * fps) for key in ('start_sec', 'end_sec')]
        fade_in, fade_out = [round(Fraction(str(cue[key])) * fps) for key in ('fade_in_sec', 'fade_out_sec')]
        if (not 0 <= start < end <= total_frames or values['fade_in_sec'] < 0 or values['fade_out_sec'] < 0
                or fade_in + fade_out > end - start or not -100 <= values['gain_db'] <= 30):
            raise ValueError('음악 구간·페이드·음량이 다빈치에서 적용 가능한 범위를 벗어났습니다.')
        source = Path(cue['path']).expanduser().resolve()
        if not source.is_file():
            raise ValueError('선택한 BGM 파일을 찾을 수 없습니다.')
        plans.append({'source': source, 'output_start_frame': start, 'frame_count': end - start,
                      'gain_db': values['gain_db'], 'fade_in_frames': fade_in, 'fade_out_frames': fade_out})
    ordered = sorted(plans, key=lambda item: item['output_start_frame'])
    if any(a['output_start_frame'] + a['frame_count'] > b['output_start_frame'] for a, b in zip(ordered, ordered[1:])):
        raise ValueError('편집기 음악 구간이 서로 겹칩니다.')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result = []
    for index, plan in enumerate(plans):
        destination = directory / f'music-{index:04d}.flac'
        temporary = destination.with_suffix('.tmp.flac')
        try:
            # Loop/duration only: gain and fades remain editable in Resolve.
            loop = cues[index].get('loop', True)
            command = [ffmpeg, '-hide_banner', '-y', *(['-stream_loop', '-1'] if loop else []), '-i', str(plan['source']),
                       '-map', '0:a:0', '-vn', '-t', str(float(plan['frame_count'] / fps)),
                       *([] if loop else ['-af','apad']),
                       '-ac', '2', '-ar', '48000', '-c:a', 'flac', str(temporary)]
            response = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
            if response.returncode or not temporary.is_file() or not temporary.stat().st_size:
                raise ValueError('편집기 음악 트랙 준비 실패: ' + (response.stderr or '')[-2000:])
            os.replace(temporary, destination)
            result.append({key: value for key, value in plan.items() if key != 'source'} | {'path': str(destination)})
        finally:
            temporary.unlink(missing_ok=True)
    return result


def prepare_editor_sound_effects(cues, directory, fps, total_frames, runner=subprocess.run):
    """Keep overlapping one-shot sounds independent for native track placement."""
    result = []
    for index, cue in enumerate(cues):
        clips = prepare_editor_music([{**cue, 'loop':False}], Path(directory) / str(index), fps, total_frames, runner)
        result.extend({**clip, 'name':cue.get('name','효과음')} for clip in clips)
    return result
