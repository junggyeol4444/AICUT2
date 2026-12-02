"""Shorten silent pauses inside kept speech to the length learned from finished videos.

A style that measured finished videos (backend/reference_learning.py) knows how long the
pauses between words were after that editor's cuts: the median and the 90th percentile.
A new edit keeps whole transcript rows, so the pauses in it are the speaker's own. Here a
pause longer than the learned 90th percentile (and at least ``MIN_LIMIT_SEC``) is cut down
to the learned median: the cut is split at the pause and the middle of the silence is left
out, as a jump cut.

A pause is kept as it is when the continuous measurement (backend/activity.py) found
something in it: a picture-change or loudness burst, or sound clearly above the quiet level
around it (a laugh or a sound effect the transcript does not hold). It is also kept when it
lies in a reviewed visual-support interval of a mixed long-form, or when a piece would become
shorter than ``MIN_PIECE_SEC``. Without that measurement nothing is cut: silence can hold
action the transcript does not show. Word times come from speech recognition and can be off by
a little; ``EDGE_SEC`` of silence is always left next to the words, and sound within
``SPEECH_TAIL_SEC`` of a word is taken to be that word.
"""
from __future__ import annotations

import math

MIN_LIMIT_SEC = 0.4      # never shorten pauses shorter than this
MIN_REMOVED_SEC = 0.25   # removing less than this is not worth a cut
EDGE_SEC = 0.08          # silence always left after and before the words
MIN_PIECE_SEC = 0.4      # no piece of a split cut shorter than this
TARGET_RANGE_SEC = (0.12, 0.6)
BUSY_MARGIN_SEC = 0.1
SPEECH_TAIL_SEC = 0.25


def settings(pauses):
    """(target, limit) seconds from learned {'median_sec', 'p90_sec'}, or None."""
    if not isinstance(pauses, dict):
        return None
    median, p90 = pauses.get('median_sec'), pauses.get('p90_sec')
    if type(median) not in (int, float) or not math.isfinite(median) or median < 0:
        return None
    target = min(TARGET_RANGE_SEC[1], max(TARGET_RANGE_SEC[0], float(median)))
    limit = max(MIN_LIMIT_SEC, target + MIN_REMOVED_SEC,
                float(p90) if type(p90) in (int, float) and math.isfinite(p90) else 0.0)
    return round(target, 3), round(limit, 3)


def speech_intervals(rows, start, end):
    """Word (or, without word times, row) intervals inside [start, end], merged where they overlap."""
    found = []
    for row in rows:
        if row.get('end_sec', 0) <= start or row.get('start_sec', 0) >= end:
            continue
        words = row.get('words') or (row.get('payload') or {}).get('words') or []
        timed = []
        for word in words:
            if not isinstance(word, dict):
                continue
            # Speech recognition writes start/end; forced alignment writes start_sec/end_sec.
            first, last = word.get('start', word.get('start_sec')), word.get('end', word.get('end_sec'))
            if type(first) in (int, float) and type(last) in (int, float) and last > first:
                timed.append((float(first), float(last)))
        for first, last in timed or [(float(row['start_sec']), float(row['end_sec']))]:
            first, last = max(start, first), min(end, last)
            if last > first:
                found.append([first, last])
    found.sort()
    merged = []
    for first, last in found:
        if merged and first <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return merged


def _busy(gap_start, gap_end, peaks, audible=()):
    if any(gap_start + BUSY_MARGIN_SEC < peak < gap_end - BUSY_MARGIN_SEC for peak in peaks):
        return True
    first, last = gap_start + SPEECH_TAIL_SEC, gap_end - SPEECH_TAIL_SEC
    return last > first and any(low < last and high > first for low, high in audible)


def _protected(first, last, protected):
    return any(first < high and last > low for low, high in protected)


def split_cut(cut, rows, target, limit, peaks, protected, audible=()):
    """Pieces of one cut and what was decided about each long pause."""
    start, end = float(cut['source_start_sec']), float(cut['source_end_sec'])
    speech = speech_intervals(rows, start, end)
    edge = max(EDGE_SEC, target / 2)
    removals, kept = [], {'busy': 0, 'protected': 0, 'short_piece': 0}
    piece_start = start
    for (_, previous_end), (next_start, _) in zip(speech, speech[1:]):
        if next_start - previous_end <= limit:
            continue
        first, last = previous_end + edge, next_start - edge
        if last - first < MIN_REMOVED_SEC:
            continue
        if _busy(previous_end, next_start, peaks, audible):
            kept['busy'] += 1
            continue
        if _protected(first, last, protected):
            kept['protected'] += 1
            continue
        if first - piece_start < MIN_PIECE_SEC or end - last < MIN_PIECE_SEC:
            kept['short_piece'] += 1
            continue
        removals.append((round(first, 3), round(last, 3)))
        piece_start = last
    if not removals:
        return [cut], removals, kept
    bounds = [start] + [value for removal in removals for value in removal] + [end]
    pieces = [{**cut, 'source_start_sec': round(bounds[index], 3) if index else cut['source_start_sec'],
               'source_end_sec': round(bounds[index + 1], 3) if index + 2 < len(bounds) else cut['source_end_sec']}
              for index in range(0, len(bounds), 2)]
    return pieces, removals, kept


def tighten_episode(episode, rows, pauses, busy_spans):
    """Split the episode's speech cuts at long silent pauses (in place). Returns the record kept in metadata.

    ``busy_spans`` is the activity measurement ({'bursts': [[start, end, peak]], 'audible': [[start, end]]}),
    or None when the picture and loudness were not measured; then nothing is changed.
    """
    metadata = episode.setdefault('metadata', {})
    chosen = settings(pauses)
    if not chosen or not rows or metadata.get('analysis_modality') == 'visual_only':
        metadata.pop('pause_tightening', None)
        return None
    target, limit = chosen
    record = {'basis': 'learned_reference_pauses', 'target_sec': target, 'limit_sec': limit,
              'learned': {key: pauses.get(key) for key in ('median_sec', 'p90_sec') if key in pauses}}
    if not isinstance(busy_spans, dict):
        record.update(applied=False, reason='화면 변화·소리 크기를 재지 않아 공백 안에서 일어난 일을 알 수 없어 줄이지 않았습니다.')
        metadata['pause_tightening'] = record
        return record
    peaks = [float(span[2]) for span in busy_spans.get('bursts') or [] if isinstance(span, (list, tuple)) and len(span) >= 3]
    audible = [(float(span[0]), float(span[1])) for span in busy_spans.get('audible') or []
               if isinstance(span, (list, tuple)) and len(span) >= 2]
    supports = metadata.get('mixed_visual_support') or []
    protected = [(float(item['start_sec']), float(item['end_sec'])) for item in supports
                 if isinstance(item, dict) and type(item.get('start_sec')) in (int, float)
                 and type(item.get('end_sec')) in (int, float)]
    sequence = metadata.get('mixed_timeline')
    if sequence is not None and (not isinstance(sequence, list) or len(sequence) != len(episode['timeline'])
                                 or not all(isinstance(entry, dict) for entry in sequence)):
        record.update(applied=False, reason='혼합 롱폼의 컷 기록이 컷 목록과 맞지 않아 줄이지 않았습니다.')
        metadata['pause_tightening'] = record
        return record
    timeline, new_sequence, index_map, removed = [], [], {}, []
    kept_total = {'busy': 0, 'protected': 0, 'short_piece': 0}
    for index, cut in enumerate(episode['timeline']):
        entry = sequence[index] if sequence else None
        speech_cut = cut.get('pacing_mode') != 'CUT' and (entry is None or entry.get('kind') == 'speech')
        pieces, removals, kept = (split_cut(cut, rows, target, limit, peaks, protected, audible) if speech_cut
                                  else ([cut], [], {}))
        index_map[index] = list(range(len(timeline), len(timeline) + len(pieces)))
        timeline.extend(pieces)
        if sequence:
            new_sequence.extend({**entry, 'source_start_sec': piece['source_start_sec'],
                                 'source_end_sec': piece['source_end_sec']} for piece in pieces)
        removed.extend([first, last] for first, last in removals)
        for key, value in kept.items():
            kept_total[key] += value
    if removed:
        episode['timeline'] = timeline
        if sequence:
            metadata['mixed_timeline'] = new_sequence
        for item in supports:
            if not isinstance(item, dict) or type(item.get('existing_cut_index')) is not int:
                continue
            for new_index in index_map.get(item['existing_cut_index'], []):
                piece = timeline[new_index]
                if piece['source_start_sec'] <= item['start_sec'] and item['end_sec'] <= piece['source_end_sec']:
                    item.update(existing_cut_index=new_index, source_cut_start_sec=piece['source_start_sec'],
                                source_cut_end_sec=piece['source_end_sec'])
                    break
    record.update(applied=True, removed=removed, removed_sec=round(sum(last - first for first, last in removed), 3),
                  kept_long_pauses=kept_total)
    metadata['pause_tightening'] = record
    return record


def apply(episodes, rows, style, busy_spans):
    """Tighten every episode with the style's learned pauses (no-op without them)."""
    pauses = ((style or {}).get('learned_from_videos') or {}).get('pauses')
    return [tighten_episode(episode, rows, pauses, busy_spans) for episode in episodes]
