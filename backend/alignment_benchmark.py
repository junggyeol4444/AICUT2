"""Measure subtitle-alignment models against human word boundaries.

The reference is a short clip whose word start/end times a person marked by
listening. Each installed CTC alignment model aligns the same words and the
difference to those marks is reported in milliseconds. Words whose timing the
model could not support (ASR fallback) are counted separately rather than
being scored as if they had been aligned.
"""
from __future__ import annotations

import math
import re
import unicodedata

ALIGNED_BASES = {'ctc_onset_alignment', 'contextual_speech_onset'}


class AlignmentBenchmarkError(ValueError):
    pass


def _normalized(word):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', str(word)).casefold())


def validate_reference(reference):
    """Return ``{'start_sec','end_sec','words':[{text,start_sec,end_sec}]}`` in time order."""
    if not isinstance(reference, dict) or not isinstance(reference.get('words'), list) or not reference['words']:
        raise AlignmentBenchmarkError('단어 경계 비교에는 사람이 확인한 단어와 시작·종료 시각이 필요합니다.')
    words, previous_end = [], None
    for index, word in enumerate(reference['words'], 1):
        if not isinstance(word, dict):
            raise AlignmentBenchmarkError(f'{index}번째 단어 형식이 올바르지 않습니다.')
        text, start, end = str(word.get('text', '')).strip(), word.get('start_sec'), word.get('end_sec')
        if not text or ' ' in text or not _normalized(text):
            raise AlignmentBenchmarkError(f'{index}번째 단어를 띄어쓰기 없이 입력하세요.')
        if (type(start) not in (int, float) or type(end) not in (int, float) or not math.isfinite(start)
                or not math.isfinite(end) or start < 0 or end <= start):
            raise AlignmentBenchmarkError(f'{index}번째 단어의 시작·종료 시각을 확인하세요.')
        if previous_end is not None and start < previous_end:
            raise AlignmentBenchmarkError('단어 시각은 겹치지 않고 시간 순서여야 합니다.')
        previous_end = end
        words.append({'text': text, 'start_sec': float(start), 'end_sec': float(end)})
    start = reference.get('start_sec', words[0]['start_sec'])
    end = reference.get('end_sec', words[-1]['end_sec'])
    if (type(start) not in (int, float) or type(end) not in (int, float) or not math.isfinite(start)
            or not math.isfinite(end) or start < 0 or start > words[0]['start_sec'] or end < words[-1]['end_sec']):
        raise AlignmentBenchmarkError('비교 구간은 모든 단어를 포함해야 합니다.')
    return {'start_sec': float(start), 'end_sec': float(end), 'words': words}


def alignment_request(reference, model_path, audio, ffmpeg, device, track_index=0):
    """The same segment request the subtitle pipeline sends to the alignment worker."""
    text = ' '.join(word['text'] for word in reference['words'])
    segment = {'start_sec': reference['start_sec'], 'end_sec': reference['end_sec'], 'text': text,
               'track_index': track_index}
    return {'model_path': model_path, 'ffmpeg': ffmpeg, 'source': audio, 'device': device,
            'segments': [segment], 'contexts': [[segment]]}


def _median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def boundary_errors(reference, aligned_segment):
    """Compare predicted word boundaries with the reference, word by word, in order."""
    predicted = aligned_segment.get('words') if isinstance(aligned_segment, dict) else None
    expected = reference['words']
    if predicted is None:
        return {'compared_word_count': 0, 'word_count': len(expected), 'unaligned_word_count': len(expected),
                'note': '모델이 이 대사의 단어 시각을 뒷받침하지 못해 음성 인식 시각을 유지했습니다.'}
    if not isinstance(predicted, list) or len(predicted) != len(expected):
        return {'compared_word_count': 0, 'word_count': len(expected), 'unaligned_word_count': len(expected),
                'error': '정렬 결과의 단어 수가 기준과 달라 비교하지 못했습니다.'}
    starts, ends, unaligned, details = [], [], 0, []
    for truth, word in zip(expected, predicted):
        if _normalized(word.get('word', '')) != _normalized(truth['text']):
            return {'compared_word_count': 0, 'word_count': len(expected), 'unaligned_word_count': len(expected),
                    'error': '정렬 결과의 단어가 기준 단어와 달라 비교하지 못했습니다.'}
        supported = (aligned_segment.get('timing_basis') == 'offline_ctc_alignment'
                     or word.get('timing_basis') in ALIGNED_BASES)
        if not supported:
            unaligned += 1
            details.append({'word': truth['text'], 'aligned': False})
            continue
        start_error = abs(float(word['start_sec']) - truth['start_sec']) * 1000
        end_error = abs(float(word['end_sec']) - truth['end_sec']) * 1000
        starts.append(start_error)
        ends.append(end_error)
        details.append({'word': truth['text'], 'aligned': True, 'start_error_ms': round(start_error, 1),
                        'end_error_ms': round(end_error, 1)})
    result = {'compared_word_count': len(starts), 'word_count': len(expected), 'unaligned_word_count': unaligned,
              'words': details}
    if starts:
        both = starts + ends
        result.update(mean_start_error_ms=round(sum(starts) / len(starts), 1),
                      mean_end_error_ms=round(sum(ends) / len(ends), 1),
                      mean_boundary_error_ms=round(sum(both) / len(both), 1),
                      median_boundary_error_ms=round(_median(both), 1),
                      max_boundary_error_ms=round(max(both), 1))
    return result


def best_alignment(rows):
    """Prefer models that aligned every reference word, then the lowest mean error."""
    valid = [row for row in rows if row.get('role') == 'alignment' and not row.get('error')
             and row.get('compared_word_count') and row['compared_word_count'] == row.get('word_count')]
    return min(valid, key=lambda row: (row['mean_boundary_error_ms'], row.get('seconds', 0)), default=None)
