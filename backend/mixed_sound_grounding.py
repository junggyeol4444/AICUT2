"""Identify directly linked dialogue and visual observations retained in a reviewed mixed edit."""

from collections import defaultdict


def _quoted(citation, text):
    offset, excerpt = citation.get('quote_offset'), citation.get('quote')
    return (isinstance(text, str) and type(offset) is int and offset >= 0
            and isinstance(excerpt, str) and bool(excerpt.strip()) and text.startswith(excerpt, offset))


def _reviewed_frames(episode, candidates, events):
    """Index only observations cited by a visual candidate in its own approved placement."""
    cuts, metadata = episode['timeline'], episode['metadata']
    sequence = metadata.get('mixed_timeline') or []
    citations = defaultdict(list)
    placements = []
    if (metadata.get('mixed_visual_review') or {}).get('decision') == 'APPROVE' and len(sequence) == len(cuts):
        active = {(cut['source_start_sec'], cut['source_end_sec']) for cut, entry in zip(cuts, sequence)
                  if entry.get('kind') == 'visual' and cut.get('pacing_mode') != 'CUT'
                  and (cut['source_start_sec'], cut['source_end_sec']) ==
                      (entry.get('source_start_sec'), entry.get('source_end_sec'))}
        for item in metadata.get('mixed_visual_insertions', []):
            start, end = item['start_sec'], item['end_sec']
            if item['candidate_id'] in episode['candidate_ids'] and (start, end) in active:
                placements.append((item['candidate_id'], metadata.get('visual_evidence', []), start, end, end))
    if (metadata.get('mixed_visual_support_review') or {}).get('decision') == 'APPROVE':
        for item in metadata.get('mixed_visual_support', []):
            index = item.get('existing_cut_index')
            if type(index) is not int or not 0 <= index < len(cuts):
                continue
            cut = cuts[index]
            start, end = cut['source_start_sec'], cut['source_end_sec']
            if (cut.get('pacing_mode') == 'CUT' or start != item.get('source_cut_start_sec')
                    or end != item.get('source_cut_end_sec')
                    or (sequence and (index >= len(sequence) or sequence[index].get('kind') != 'speech'))
                    or not start <= item['start_sec'] <= item['end_sec'] <= end):
                continue
            # An existing speech cut can own reviewed observations of a separate HOLD visual
            # candidate. Its supporting candidate does not own a new visual cut in this episode.
            placements.append((item['candidate_id'], item.get('frames', []), item['start_sec'], item['end_sec'], end))

    for cid, frames, first, last, cut_end in placements:
        times = {mention['start_sec'] for eid in candidates.get(cid, {}).get('event_ids', [])
                 for mention in events.get(eid, {}).get('mentions', [])}
        for frame in frames:
            time = frame.get('source_time_sec')
            if time in times and first <= time <= last and time < cut_end and not frame.get('boundary_only'):
                citations[time].append((cid, frame))
    return citations


def record_mixed_sound_context(manifest, refined, proposed, support, rows):
    """Attribute pairs of source quotes only after speech and visual planning have finished."""
    candidates = {item['candidate_id']: item for item in manifest['candidates']}
    events = {item['event_id']: item for item in manifest['events']}
    proposals = {f'e{i}': item for i, item in enumerate(proposed)}
    pairs = defaultdict(list)
    for raw_id, result in support.items():
        if raw_id not in candidates:
            continue
        anchors = {(c['source_id'], c['quote_offset'], c['quote']): c
                   for c in result['citations'] if c['role'] == 'anchor'}
        for context in result['citations']:
            if context['role'] != 'context':
                continue
            anchor = anchors.get((context.get('linked_anchor_source_id'), context.get('linked_anchor_quote_offset'),
                                  context.get('linked_anchor_quote')))
            if not anchor or {anchor['modality'], context['modality']} != {'speech', 'visual'}:
                continue
            speech, visual = (anchor, context) if anchor['modality'] == 'speech' else (context, anchor)
            index = speech['utterance_id']
            if (type(index) is int and 0 <= index < len(rows) and speech['source_id'] == f'u{index}'
                    and speech['start_sec'] == rows[index]['start_sec'] and speech['end_sec'] == rows[index]['end_sec']
                    and _quoted(speech, rows[index]['text'])):
                pairs[index].append((raw_id, speech, visual, context['reason']))
    adopted = set()
    if not pairs:
        return adopted
    for episode, story in zip(manifest['episodes'], refined):
        frames = _reviewed_frames(episode, candidates, events)
        if not frames or not episode['candidate_ids']:
            continue
        owner = episode['candidate_ids'][0]  # Speech story made by build_manifest, before visual insertions.
        if owner not in candidates or candidates[owner].get('decision') != 'MAKE':
            continue
        sequence = episode['metadata'].get('mixed_timeline') or []
        speech_cuts = [cut for i, cut in enumerate(episode['timeline']) if cut.get('pacing_mode') != 'CUT'
                       and (not sequence or (i < len(sequence) and sequence[i].get('kind') == 'speech'
                            and (cut['source_start_sec'],cut['source_end_sec']) ==
                                (sequence[i].get('source_start_sec'),sequence[i].get('source_end_sec'))))]
        for chapter in story.get('chapter_plan', []):
            proposal = proposals.get(chapter.get('evidence_id'))
            if proposal is None:
                continue
            for index, options in pairs.items():
                row = rows[index]
                if (not all(any(r['first'] <= index <= r['last'] for r in spans)
                            for spans in (chapter['ranges'], proposal['ranges']))
                        or not any(c['source_start_sec'] <= row['start_sec'] < row['end_sec'] <= c['source_end_sec']
                                   for c in speech_cuts)):
                    continue
                for raw_id, speech, visual, reason in options:
                    time = visual['source_time_sec']
                    seen = {cid for cid, frame in frames.get(time, []) if _quoted(visual, frame.get('visible'))
                            and (frame.get('uncertain') or '') == (visual.get('uncertain') or '')}
                    if not seen:
                        continue
                    if speech['role'] == 'anchor':
                        if raw_id not in proposal.get('sound_lead_ids', []):
                            continue
                    elif not any(h['visual_id'] in seen and any(
                            f.get('source_time_sec') == time and _quoted(visual, f.get('visible'))
                            for f in h.get('visual_candidate', {}).get('frames', []))
                            for h in proposal.get('mixed_visual_hypotheses', [])):
                        continue
                    raw = candidates[raw_id]
                    record = {'candidate_id': owner, 'modality': 'speech', 'summary': visual['quote'],
                              'reason': reason, 'source_ranges': [{'start_sec': row['start_sec'],
                              'end_sec': row['end_sec'], 'text': speech['quote']}], 'frame_times': [time],
                              'sound_hypothesis': raw['summary'], 'related_event_ids': list(raw.get('event_ids', []))}
                    if visual['role'] == 'anchor':
                        record['anchor_frame_times'] = [time]
                    records = episode['metadata'].setdefault('sound_grounding', [])
                    if record not in records:
                        records.append(record)
                    adopted.add(raw_id)
    return adopted
