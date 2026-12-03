"""Shorten silent pauses inside kept speech to the length learned from finished videos.

A style that measured finished videos (backend/reference_learning.py) knows how long the
pauses between words were after that editor's cuts: the median and the 90th percentile.
A new edit keeps whole transcript rows, so the pauses in it are the speaker's own. Here a
pause longer than the learned 90th percentile (and at least ``MIN_LIMIT_SEC``) is cut down
to the learned median: the cut is split at the pause and the middle of the silence is left
out, as a jump cut.

The pause is taken as heard, not as the word times say: speech-recognition word times were
measured up to about 0.4 s off (early or late) on real Korean speech, so a cut placed
by them alone took the start or end of words with it. The continuous measurement
(backend/activity.py) keeps where any sound stands 6 dB over the quiet level, every 0.05 s.
Sound that overlaps a reported word edge, or starts or ends within ``ATTACH_SEC`` of it, is that
speech, and the pause runs between those sounds; the learned silence is left on both sides of
what is removed. A pause is kept whole when some other sound is in it (a laugh, a sound effect
the transcript does not hold), when a picture-change or loudness burst peaks in it, when it lies
in a reviewed visual-support interval of a mixed long-form, or when a piece would become shorter
than ``MIN_PIECE_SEC``. Without that measurement nothing is cut: silence can hold action the
transcript does not show.

Cut tempo (``tempo_episode``): the measured videos also say how often that editor cut to other
content (hard and jump cuts and gradual transitions per minute; punch-ins and flashes keep the
content and are left to the effect planner). When the new edit still cuts less often after the
long pauses are gone, more jump cuts are made the same way at the silences between transcript
rows (never inside a row), longest shot first and in its middle, until the edit reaches the
learned rate or no shot is longer than the learned average shot. The same checks keep a pause
whole, and each piece stays at least as long as the measured short shots.
"""
from __future__ import annotations

import math

MIN_LIMIT_SEC = 0.4      # never shorten pauses shorter than this
MIN_REMOVED_SEC = 0.25   # removing less than this is not worth a cut
EDGE_SEC = 0.08          # silence always left after and before the words
MIN_PIECE_SEC = 0.4      # no piece of a split cut shorter than this
TARGET_RANGE_SEC = (0.12, 0.6)
BUSY_MARGIN_SEC = 0.1
ATTACH_SEC = 0.3         # sound this close after a word's reported end (before the next word's start) is that speech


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


def heard_pause(previous_end, next_start, sound, peaks=()):
    """The pause between two words as heard: (end of the earlier speech's sound, start of the later's), or None
    when something else sounds in it, a burst peaks in it, or no silence is left."""
    heard_end, heard_start = previous_end, next_start
    for low, high in sound:
        if high <= previous_end or low >= next_start:
            continue
        earlier, later = low <= previous_end + ATTACH_SEC, high >= next_start - ATTACH_SEC
        if earlier and later:
            return None          # sound through the pause, or too close to tell whose it is
        if earlier:
            heard_end = max(heard_end, high)
        elif later:
            heard_start = min(heard_start, low)
        else:
            return None          # another sound inside the pause
    if heard_start <= heard_end or any(heard_end + BUSY_MARGIN_SEC < peak < heard_start - BUSY_MARGIN_SEC
                                       for peak in peaks):
        return None
    return heard_end, heard_start


def _protected(first, last, protected):
    return any(first < high and last > low for low, high in protected)


def split_cut(cut, rows, target, limit, peaks, protected, sound=()):
    """Pieces of one cut and what was decided about each long pause."""
    start, end = float(cut['source_start_sec']), float(cut['source_end_sec'])
    speech = speech_intervals(rows, start, end)
    edge = max(EDGE_SEC, target / 2)
    removals, kept = [], {'busy': 0, 'protected': 0, 'short_piece': 0}
    piece_start = start
    for (_, previous_end), (next_start, _) in zip(speech, speech[1:]):
        if next_start - previous_end <= limit:
            continue
        heard = heard_pause(previous_end, next_start, sound, peaks)
        if heard is None:
            kept['busy'] += 1
            continue
        if heard[1] - heard[0] <= limit:
            continue
        first, last = heard[0] + edge, heard[1] - edge
        if last - first < MIN_REMOVED_SEC:
            continue
        if _protected(first, last, protected):
            kept['protected'] += 1
            continue
        if first - piece_start < MIN_PIECE_SEC or end - last < MIN_PIECE_SEC:
            kept['short_piece'] += 1
            continue
        removals.append((round(first, 3), round(last, 3)))
        piece_start = last
    return _pieces(cut, removals), removals, kept


def _pieces(cut, removals):
    """The cut without the given (sorted) source spans."""
    if not removals:
        return [cut]
    bounds = [float(cut['source_start_sec'])] + [value for removal in removals for value in removal] + [float(cut['source_end_sec'])]
    return [{**cut, 'source_start_sec': round(bounds[index], 3) if index else cut['source_start_sec'],
             'source_end_sec': round(bounds[index + 1], 3) if index + 2 < len(bounds) else cut['source_end_sec']}
            for index in range(0, len(bounds), 2)]


def _measured(busy_spans):
    """(burst peaks, fine sound spans), or None when the fine sound edges were not measured."""
    if not isinstance(busy_spans, dict) or not isinstance(busy_spans.get('sound'), list):
        return None
    peaks = [float(span[2]) for span in busy_spans.get('bursts') or [] if isinstance(span, (list, tuple)) and len(span) >= 3]
    sound = [(float(span[0]), float(span[1])) for span in busy_spans['sound']
             if isinstance(span, (list, tuple)) and len(span) >= 2]
    return peaks, sound


def _supports(metadata):
    supports = metadata.get('mixed_visual_support') or []
    protected = [(float(item['start_sec']), float(item['end_sec'])) for item in supports
                 if isinstance(item, dict) and type(item.get('start_sec')) in (int, float)
                 and type(item.get('end_sec')) in (int, float)]
    return supports, protected


def _sequence(metadata, episode):
    """The mixed long-form cut record, False when it does not match the cut list, None without one."""
    sequence = metadata.get('mixed_timeline')
    if sequence is not None and (not isinstance(sequence, list) or len(sequence) != len(episode['timeline'])
                                 or not all(isinstance(entry, dict) for entry in sequence)):
        return False
    return sequence


def _speech_cut(cut, entry):
    return cut.get('pacing_mode') != 'CUT' and (entry is None or entry.get('kind') == 'speech')


def _rebuild(episode, metadata, sequence, supports, removals_by_index):
    """Replace each cut by its pieces without the removed spans; remap the mixed long-form records."""
    timeline, new_sequence, index_map = [], [], {}
    for index, cut in enumerate(episode['timeline']):
        pieces = _pieces(cut, sorted(removals_by_index.get(index) or []))
        index_map[index] = list(range(len(timeline), len(timeline) + len(pieces)))
        timeline.extend(pieces)
        if sequence:
            new_sequence.extend({**sequence[index], 'source_start_sec': piece['source_start_sec'],
                                 'source_end_sec': piece['source_end_sec']} for piece in pieces)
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


def tighten_episode(episode, rows, pauses, busy_spans):
    """Split the episode's speech cuts at long silent pauses (in place). Returns the record kept in metadata.

    ``busy_spans`` is the activity measurement ({'bursts': [[start, end, peak]], 'sound': [[start, end]], ...}),
    or None when the picture and loudness (with fine sound edges) were not measured; then nothing is changed.
    """
    metadata = episode.setdefault('metadata', {})
    chosen = settings(pauses)
    if not chosen or not rows or metadata.get('analysis_modality') == 'visual_only':
        metadata.pop('pause_tightening', None)
        return None
    target, limit = chosen
    record = {'basis': 'learned_reference_pauses', 'target_sec': target, 'limit_sec': limit,
              'learned': {key: pauses.get(key) for key in ('median_sec', 'p90_sec') if key in pauses}}
    measured = _measured(busy_spans)
    if measured is None:
        record.update(applied=False, reason='화면 변화·소리 크기(소리 경계 포함)를 재지 않아 공백 안에서 일어난 일을 알 수 없어 줄이지 않았습니다. '
                                            '분석을 다시 실행하면 잽니다.')
        metadata['pause_tightening'] = record
        return record
    peaks, sound = measured
    supports, protected = _supports(metadata)
    sequence = _sequence(metadata, episode)
    if sequence is False:
        record.update(applied=False, reason='혼합 롱폼의 컷 기록이 컷 목록과 맞지 않아 줄이지 않았습니다.')
        metadata['pause_tightening'] = record
        return record
    removals_by_index, removed = {}, []
    kept_total = {'busy': 0, 'protected': 0, 'short_piece': 0}
    for index, cut in enumerate(episode['timeline']):
        if not _speech_cut(cut, sequence[index] if sequence else None):
            continue
        _, removals, kept = split_cut(cut, rows, target, limit, peaks, protected, sound)
        if removals:
            removals_by_index[index] = removals
        removed.extend([first, last] for first, last in removals)
        for key, value in kept.items():
            kept_total[key] += value
    if removed:
        _rebuild(episode, metadata, sequence, supports, removals_by_index)
    record.update(applied=True, removed=removed, removed_sec=round(sum(last - first for first, last in removed), 3),
                  kept_long_pauses=kept_total)
    metadata['pause_tightening'] = record
    return record


def _between_rows(rows, first, last):
    """True when no single transcript row spans the silence [first, last]: a pause between rows."""
    return not any(float(row.get('start_sec', 0)) < first and float(row.get('end_sec', 0)) > last for row in rows)


def _tempo_gaps(start, end, rows, edge, min_piece, peaks, protected, sound):
    """Silences between rows inside [start, end] that can become a jump cut: (first, last) to leave out."""
    rows = [row for row in rows if float(row.get('end_sec', 0)) > start and float(row.get('start_sec', 0)) < end]
    speech = speech_intervals(rows, start, end)
    gaps = []
    for (_, previous_end), (next_start, _) in zip(speech, speech[1:]):
        if next_start - previous_end < 2 * edge + MIN_REMOVED_SEC or not _between_rows(rows, previous_end, next_start):
            continue
        heard = heard_pause(previous_end, next_start, sound, peaks)
        if heard is None:
            continue
        first, last = heard[0] + edge, heard[1] - edge
        if (last - first < MIN_REMOVED_SEC or _protected(first, last, protected)
                or first - start < min_piece or end - last < min_piece):
            continue
        gaps.append((round(first, 3), round(last, 3)))
    return gaps


def _content_cuts(cuts):
    """Places where the kept cuts jump to other source time: what a viewer sees as a cut."""
    return sum(1 for previous, current in zip(cuts, cuts[1:])
               if abs(float(current['source_start_sec']) - float(previous['source_end_sec'])) > 0.001)


def tempo_episode(episode, rows, pauses, tempo, busy_spans):
    """Add jump cuts between transcript rows until the edit cuts as often as the measured videos (in place).

    ``tempo`` is {'content_cuts_per_minute', 'short_shot_sec'} from backend/reference_learning.py; the
    silence left at each new cut is the learned pause, as in ``tighten_episode``. Returns the record kept
    in metadata['cut_tempo'], or None without learned tempo and pauses."""
    metadata = episode.setdefault('metadata', {})
    chosen = settings(pauses)
    rate = (tempo or {}).get('content_cuts_per_minute') if isinstance(tempo, dict) else None
    if (not chosen or type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0 or not rows
            or metadata.get('analysis_modality') == 'visual_only'):
        metadata.pop('cut_tempo', None)
        return None
    short = tempo.get('short_shot_sec')
    min_piece = max(MIN_PIECE_SEC, float(short) if type(short) in (int, float) and math.isfinite(short) else 0.0)
    average = 60.0 / rate
    record = {'basis': 'learned_reference_tempo', 'learned_cuts_per_minute': round(float(rate), 2),
              'average_shot_sec': round(average, 2), 'min_shot_sec': round(min_piece, 2)}
    measured = _measured(busy_spans)
    if measured is None:
        record.update(applied=False, reason='화면 변화·소리 크기(소리 경계 포함)를 재지 않아 공백 안에서 일어난 일을 알 수 없어 컷을 더하지 않았습니다. '
                                            '분석을 다시 실행하면 잽니다.')
        metadata['cut_tempo'] = record
        return record
    sequence = _sequence(metadata, episode)
    if sequence is False:
        record.update(applied=False, reason='혼합 롱폼의 컷 기록이 컷 목록과 맞지 않아 컷을 더하지 않았습니다.')
        metadata['cut_tempo'] = record
        return record
    kept = [cut for cut in episode['timeline'] if cut.get('pacing_mode') != 'CUT']
    minutes = sum(float(cut['source_end_sec']) - float(cut['source_start_sec']) for cut in kept) / 60
    if minutes <= 0:
        metadata.pop('cut_tempo', None)
        return None
    before = _content_cuts(kept)
    goal = round(rate * minutes)
    record.update(before_cuts=before, before_cuts_per_minute=round(before / minutes, 2), goal_cuts=goal)
    peaks, sound = measured
    supports, protected = _supports(metadata)
    edge = max(EDGE_SEC, chosen[0] / 2)
    shots = [(index, float(cut['source_start_sec']), float(cut['source_end_sec']))
             for index, cut in enumerate(episode['timeline']) if _speech_cut(cut, sequence[index] if sequence else None)]
    removals_by_index, added, done = {}, [], set()
    while before + len(added) < goal:
        open_shots = [shot for shot in shots if shot not in done]
        if not open_shots:
            break
        shot = max(open_shots, key=lambda item: item[2] - item[1])
        index, start, end = shot
        if end - start <= average:
            break
        gaps = _tempo_gaps(start, end, rows, edge, min_piece, peaks, protected, sound)
        if not gaps:
            done.add(shot)
            continue
        middle = (start + end) / 2
        first, last = min(gaps, key=lambda gap: abs((gap[0] + gap[1]) / 2 - middle))
        shots.remove(shot)
        shots.extend([(index, start, first), (index, last, end)])
        removals_by_index.setdefault(index, []).append((first, last))
        added.append([first, last])
    if added:
        _rebuild(episode, metadata, sequence, supports, removals_by_index)
    after = before + len(added)
    after_minutes = minutes - sum(last - first for first, last in added) / 60
    record.update(applied=True, added=sorted(added), removed_sec=round(sum(last - first for first, last in added), 3),
                  after_cuts=after, after_cuts_per_minute=round(after / after_minutes, 2) if after_minutes > 0 else None)
    if after < goal:
        record['reason'] = ('학습한 영상보다 컷이 적습니다: 평균 장면 길이보다 긴 장면에 문장 사이 공백이 더 없거나, '
                            '공백에서 화면·소리가 바뀌어 자르지 않았습니다.')
    metadata['cut_tempo'] = record
    return record


PUNCH_MAX_GAP_SEC = 10.0     # kept cuts this close in the source show the same scene: the cut between is a jump cut
PUNCH_MIN_PIECE_SEC = 1.0    # a zoomed piece shorter than this flickers


def punch_in_episode(episode, punch_ins):
    """Zoom pieces between jump cuts like the measured videos did (in place). Returns metadata['punch_in_tempo'].

    ``punch_ins`` is {'per_minute', 'zoom'} from backend/reference_learning.py: how often the framing
    changed by a punch-in or out on the same picture, and how far. Kept cuts less than PUNCH_MAX_GAP_SEC
    apart in the source form a run of one scene; every second piece of a run is a candidate (wide,
    close, wide, ...), as editors cut a talking shot. Candidates are taken evenly over the edit until
    the framing changes about as often as learned (a zoomed piece inside a run changes it twice)."""
    metadata = episode.setdefault('metadata', {})
    rate = (punch_ins or {}).get('per_minute') if isinstance(punch_ins, dict) else None
    zoom = (punch_ins or {}).get('zoom') if isinstance(punch_ins, dict) else None
    if (type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0 or type(zoom) not in (int, float)
            or not 1.0 < zoom <= 1.5):
        metadata.pop('punch_in_tempo', None)
        return None
    sequence = _sequence(metadata, episode)
    timeline = episode['timeline']
    kept = [index for index, cut in enumerate(timeline) if cut.get('pacing_mode') != 'CUT']
    minutes = sum(float(timeline[index]['source_end_sec']) - float(timeline[index]['source_start_sec']) for index in kept) / 60
    if minutes <= 0 or sequence is False:
        metadata.pop('punch_in_tempo', None)
        return None
    goal = round(rate * minutes)
    runs, current = [], []
    for index in kept:
        cut = timeline[index]
        speech = _speech_cut(cut, sequence[index] if sequence else None)
        if current and speech and 0 < float(cut['source_start_sec']) - float(timeline[current[-1]]['source_end_sec']) <= PUNCH_MAX_GAP_SEC:
            current.append(index)
            continue
        if current:
            runs.append(current)
        current = [index] if speech else []
    if current:
        runs.append(current)
    candidates = [(index, 1 if position == len(run) - 1 else 2) for run in runs for position, index in enumerate(run)
                  if position % 2 == 1 and float(timeline[index]['source_end_sec']) - float(timeline[index]['source_start_sec'])
                  >= PUNCH_MIN_PIECE_SEC and (timeline[index].get('visual_effect') or {}).get('type') != 'zoom']
    record = {'basis': 'learned_reference_punch_ins', 'learned_per_minute': round(float(rate), 2), 'zoom': round(float(zoom), 2),
              'goal_changes': goal}
    chosen, changes = [], 0
    if goal > 0 and candidates:
        wanted = min(len(candidates), max(1, math.ceil(goal / 2)))
        picks = sorted({int((order + 0.5) * len(candidates) / wanted) for order in range(wanted)})
        for pick in picks:
            if changes >= goal:
                break
            index, count = candidates[pick]
            chosen.append(index)
            changes += count
    for index in chosen:
        cut = timeline[index]
        cut['visual_effect'] = {**(cut.get('visual_effect') or {}), 'type': 'zoom', 'ratio': round(float(zoom), 2),
                                'reason': '학습한 확대 컷 템포'}
    record.update(applied=True, zoomed=[[timeline[index]['source_start_sec'], timeline[index]['source_end_sec']] for index in chosen],
                  changes=changes)
    if changes < goal:
        record['reason'] = '점프 컷 사이의 장면이 모자라 학습한 영상보다 확대가 적습니다(1초보다 짧은 조각은 확대하지 않음).'
    metadata['punch_in_tempo'] = record
    return record


def apply(episodes, rows, style, busy_spans):
    """Tighten every episode with the style's learned pauses, bring its cut tempo up to the learned one,
    then zoom pieces between jump cuts as the learned videos did (each a no-op without the learned values)."""
    learned = (style or {}).get('learned_from_videos') or {}
    records = []
    for episode in episodes:
        records.append(tighten_episode(episode, rows, learned.get('pauses'), busy_spans))
        tempo_episode(episode, rows, learned.get('pauses'), learned.get('tempo'), busy_spans)
        punch_in_episode(episode, learned.get('punch_ins'))
    return records
