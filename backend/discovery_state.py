"""Keep an external discovery pass resumable without using stale source evidence."""
from __future__ import annotations

import hashlib
import json


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


# A distinct application marker keeps ownership and the inserted rows in the
# same transaction. Full project analysis replacement also clears the marker.
STATE_KEY = digest(['content-discovery', 'applied-state-v1'])
COLLECTIONS = (('events', 'event_id'), ('candidates', 'candidate_id'))


def discovery_request(database, project_id, editing_context, source_signature):
    data = database.analysis_input(project_id, editing_context=editing_context)
    for window in data['scan_windows']:
        window.pop('status', None)
    with database.connect() as connection:
        reviews = {r[0] for r in connection.execute(
            'SELECT candidate_id FROM content_candidates WHERE project_id=? AND reviewed_at IS NOT NULL',
            (project_id,))}
    # This is a forward pass. All current project context is available to a
    # new worker. Later planning, searches and renders do not restart an
    # already-applied pass unless its source evidence or human review changes.
    downstream = {'events', 'candidates', 'episodes', 'retrieved_scenes', 'planning_versions'}
    upstream = {key: value for key, value in data.items() if key not in downstream}
    reviewed_candidates = [item for item in data['candidates'] if item['candidate_id'] in reviews]
    reviewed_episodes = [(item['episode_id'], item['review_status']) for item in data['episodes']
                         if item.get('review_status') in ('APPROVED', 'CHANGES_REQUESTED')]
    data['reviewed_candidate_ids'] = sorted(reviews)
    key = digest(['discovery-forward-v1', source_signature, upstream, reviewed_candidates, reviewed_episodes])
    return data, key, digest([key, {name: data[name] for name in downstream}])


def read_state(connection, project_id):
    row = connection.execute(
        'SELECT details_json FROM analysis_applications WHERE project_id=? AND application_id=?',
        (project_id, STATE_KEY)).fetchone()
    if row is None:
        return None
    try:
        state = json.loads(row[0])
        if (state['version'] == 1 and isinstance(state['result'], str)
                and all(isinstance(state[name], dict) and all(
                    isinstance(record, list) and len(record) == 2
                    and all(isinstance(value, str) for value in record) for record in state[name].values())
                    for name, _ in COLLECTIONS)):
            return state
    except (ValueError, KeyError, TypeError):
        pass
    raise ValueError('기존 사건과 후보의 저장 이력을 읽지 못했습니다. 기존 프로젝트를 보존했습니다. '
                     '같은 방송을 새 프로젝트에서 다시 분석할 수 있습니다.')


def graph_hash(connection, project_id):
    """Detect any user edit before replacing a graph owned solely by this pass."""
    queries = (
        'SELECT * FROM events WHERE project_id=? ORDER BY event_id',
        '''SELECT m.* FROM event_mentions m JOIN events e USING(event_id)
           WHERE e.project_id=? ORDER BY m.mention_id''',
        'SELECT * FROM content_candidates WHERE project_id=? ORDER BY candidate_id',
    )
    tables = [[tuple(row) for row in connection.execute(query, (project_id,))] for query in queries]
    # Older discovery hashes predate the optional evidence basis column.
    tables[0] = [row[:-1] if row[-1] is None else row for row in tables[0]]
    return digest(tables)


def can_replace(connection, project_id, state, current):
    if not state or not state.get('exclusive_graph') or graph_hash(connection, project_id) != state['exclusive_graph']:
        return False
    if current['episodes'] or current['planning_versions'] or current['retrieved_scenes'] or current['reviewed_candidate_ids']:
        return False
    return all({str(item[key]) for item in current[name]} == {record[1] for record in state[name].values()}
               for name, key in COLLECTIONS)


def plan_changes(manifest, state, current):
    """Select previously inserted rows to reuse, including their remapped IDs."""
    prior = state or {}
    reused = {}
    retired = False
    for name, key in COLLECTIONS:
        rows = {str(item[key]): item for item in manifest.get(name, [])}
        known = prior.get(name, {})
        current_ids = {str(item[key]) for item in current[name]}
        reused[name] = {raw: saved for raw, (fingerprint, saved) in known.items()
                        if raw in rows and digest(rows[raw]) == fingerprint and saved in current_ids}
        retired |= len(reused[name]) != len(known)
    return reused, retired


def prepare_application(database, connection, project_id, original, verification, editing_context):
    """Return rows to insert plus their provenance, or an existing/held result."""
    from .database import _remap_composed_evidence_conflicts

    current, signature, guard = discovery_request(
        database, project_id, editing_context, verification['source_signature'])
    prior = read_state(connection, project_id)
    result_hash = digest(original)
    already_saved = bool(prior and prior['result'] == result_hash)
    applied_checkpoint = already_saved and verification['cached'] and prior.get('input_hash') == signature
    if signature != verification['input_hash'] or (not applied_checkpoint and guard != verification['guard']):
        raise ValueError('콘텐츠 발견 중 대사·관찰 또는 기존 편집이 바뀌었습니다. 다시 분석을 실행하세요.')
    if already_saved:
        if prior.get('input_hash') != signature:
            prior['input_hash'] = signature
            connection.execute('UPDATE analysis_applications SET details_json=? WHERE project_id=? AND application_id=?',
                               (json.dumps(prior), project_id, STATE_KEY))
        return None, {'applied': False, 'mode': 'already_applied', 'episode_ids': []}

    reusable, retired = plan_changes(original, prior, current)
    if prior:
        exclusive = can_replace(connection, project_id, prior, current)
    else:
        exclusive = not any(current[name] for name in (
            'events', 'candidates', 'episodes', 'planning_versions', 'retrieved_scenes'))
    if retired and not exclusive:
        return None, {'applied': False, 'mode': 'discovery_review', 'episode_ids': [],
                      'reason': '이전에 저장한 사건이나 후보가 새 결과에서 달라졌고, 기존 검토·편집과 분리할 수 없습니다.'}
    for name, key in COLLECTIONS:
        existing = {str(item[key]) for item in current[name]}
        known = (prior or {}).get(name, {})
        for item in original[name]:
            raw = str(item[key])
            if raw in existing and (raw not in known or known[raw][1] != raw):
                return None, {'applied': False, 'mode': 'discovery_review', 'episode_ids': [],
                              'reason': '새 사건이나 후보의 식별자가 출처가 다른 기존 기록과 겹칩니다.'}
    if retired:
        # All rows still match the original insert, with no human reviews,
        # saved episodes, scene searches, or planning links.
        connection.execute('DELETE FROM content_candidates WHERE project_id=?', (project_id,))
        connection.execute('DELETE FROM events WHERE project_id=?', (project_id,))
        reusable = {name: {} for name, _ in COLLECTIONS}

    remapped = _remap_composed_evidence_conflicts(connection, original, reused_rows=reusable)
    state = {'version': 1, 'result': result_hash, 'input_hash': signature}
    additions = {**remapped}
    for name, key in COLLECTIONS:
        state[name] = {}
        additions[name] = []
        for item, saved in zip(original[name], remapped[name]):
            raw = str(item[key])
            state[name][raw] = [digest(item), str(saved[key])]
            if raw not in reusable[name]:
                additions[name].append(saved)
    return additions, (state, exclusive)


def record_application(connection, project_id, ownership, timestamp):
    state, exclusive = ownership
    state['exclusive_graph'] = graph_hash(connection, project_id) if exclusive else None
    connection.execute('INSERT OR REPLACE INTO analysis_applications(project_id,application_id,details_json,applied_at) '
                       'VALUES(?,?,?,?)', (project_id, STATE_KEY, json.dumps(state), timestamp))
