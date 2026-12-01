"""Prepare editable, output-relative subtitles from the cues used for this render."""
from fractions import Fraction
from hashlib import sha256
from html import escape
import json
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

from .subtitles import _dialogue_ticks


def _srt_time(frame, rate):
    milliseconds = round(Fraction(frame * 1000, 1) / rate)
    hours, remainder = divmod(milliseconds, 3600000)
    minutes, remainder = divmod(remainder, 60000)
    seconds, remainder = divmod(remainder, 1000)
    return f'{hours:02}:{minutes:02}:{seconds:02},{remainder:03}'


def prepare_editor_subtitles(episode, directory, rate, total_frames):
    metadata = episode.get('metadata') or {}
    if episode.get('render_status') != 'COMPLETE' or metadata.get('subtitle_source') in (None, 'none'):
        return {'status':'none'}
    if metadata.get('subtitle_source') == 'external':
        return {'status':'unavailable', 'message':'외부 자막을 사용한 영상입니다. 선택한 원본 자막을 다빈치에서 가져오세요.'}
    reference = metadata.get('editor_subtitle_cues') or {}
    incomplete = None
    try:
        data = Path(reference['path']).read_bytes()
        if sha256(data).hexdigest() != reference['sha256']:
            raise ValueError('영상 저장 후 자막 대사 자료가 변경됐습니다.')
        cues = json.loads(data)
        blocks = []
        for index, cue in enumerate(cues):
            # Match the burned-in caption's visible word prefix and its ASS
            # centisecond interval, then select the output frames in [start,end).
            start_tick, end_tick = _dialogue_ticks(cues, index)
            start = math.ceil(Fraction(start_tick, 100) * rate)
            end = math.ceil(Fraction(end_tick, 100) * rate)
            if end <= start:
                continue
            if not 0 <= start < end <= total_frames:
                raise ValueError('자막 시각과 편집기 타임라인의 길이가 다릅니다.')
            text = escape(cue['text'].strip(), quote=False)
            blocks.append(f'{len(blocks)+1}\n{_srt_time(start, rate)} --> {_srt_time(end, rate)}\n{text}\n')
        if not blocks:
            return {'status':'none'}
        # Keep the file alongside the user's other editable timeline assets.
        directory.mkdir(parents=True, exist_ok=True)
        output = ('\n'.join(blocks) + '\n').encode('utf-8-sig')
        with NamedTemporaryFile(prefix='편집 자막-', suffix='.srt', dir=directory, delete=False) as stream:
            path = incomplete = Path(stream.name)
            stream.write(output)
        incomplete = None
        return {'status':'ready', 'path':str(path), 'sha256':sha256(output).hexdigest(), 'count':len(blocks)}
    except (OSError, ValueError, TypeError, KeyError) as error:
        return {'status':'unavailable', 'message':f'편집 자막을 준비하지 못했습니다. {error}'}
    finally:
        if incomplete:
            incomplete.unlink(missing_ok=True)
