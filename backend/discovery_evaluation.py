"""A human reference set for evaluating one broadcast's discovered content topics."""
import hashlib
import json


class EvaluationChanged(ValueError):
    pass


def _snapshot(connection, project_id):
    project = connection.execute('SELECT status FROM projects WHERE project_id=?', (project_id,)).fetchone()
    if project is None:
        raise KeyError(project_id)
    mentions = {}
    for row in connection.execute("""SELECT m.event_id, m.source_start_sec AS start_sec,
        m.source_end_sec AS end_sec, m.role FROM event_mentions m JOIN events e USING(event_id)
        WHERE e.project_id=? ORDER BY m.source_start_sec,m.mention_id""", (project_id,)):
        item = dict(row)
        mentions.setdefault(item.pop('event_id'), []).append(item)
    events = {row['event_id']:{**dict(row), 'mentions':mentions.get(row['event_id'], [])}
              for row in connection.execute('SELECT event_id,summary FROM events WHERE project_id=?', (project_id,))}
    candidates = []
    for row in connection.execute("""SELECT candidate_id,core_summary,related_event_ids_json FROM content_candidates
        WHERE project_id=? ORDER BY candidate_id""", (project_id,)):
        candidates.append({'candidate_id':row['candidate_id'], 'summary':row['core_summary'],
                           'events':[events[k] for k in json.loads(row['related_event_ids_json']) if k in events]})
    digest = hashlib.sha256(json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {'snapshot':digest, 'candidates':candidates, 'can_evaluate':bool(candidates) or project['status']=='NO_CONTENT'}


def _evaluation(connection, project_id, snapshot):
    row = connection.execute('SELECT * FROM discovery_evaluations WHERE project_id=?', (project_id,)).fetchone()
    if row is None:
        return None
    return {**json.loads(row['evaluation_json']), 'revision':row['revision'], 'stale':row['snapshot']!=snapshot}


def read_evaluation(database, project_id):
    with database.connect() as connection:
        connection.execute('BEGIN')
        current = _snapshot(connection, project_id)
        return {**current, 'evaluation':_evaluation(connection, project_id, current['snapshot'])}


def _score(candidates, references, matches):
    if not isinstance(references, list) or not isinstance(matches, list):
        raise ValueError('비교할 주제와 후보를 목록으로 입력하세요.')
    ids = set()
    reference_rows = []
    for row in references:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'].strip()
                or row['id'] in ids or not isinstance(row.get('description'), str) or not row['description'].strip()):
            raise ValueError('사람이 찾은 주제의 번호와 내용을 확인해 주세요.')
        ids.add(row['id'])
        reference_rows.append({'id':row['id'], 'description':row['description'].strip()})
    remaining = {item['candidate_id'] for item in candidates}
    match_rows, matched = [], []
    for row in matches:
        if (not isinstance(row, dict) or not isinstance(row.get('candidate_id'), str)
                or row['candidate_id'] not in remaining or 'reference_id' not in row):
            raise ValueError('현재 후보마다 한 번씩 평가해 주세요.')
        reference = row['reference_id']
        if reference is not None:
            if not isinstance(reference, str) or reference not in ids:
                raise ValueError('목록에 있는 주제를 선택해 주세요.')
            matched.append(reference)
        match_rows.append({'candidate_id':row['candidate_id'], 'reference_id':reference})
        remaining.remove(row['candidate_id'])
    if remaining:
        raise ValueError('아직 평가하지 않은 후보가 있습니다.')
    count, total, correct = len(candidates), len(ids), len(set(matched))
    return {'references':reference_rows, 'matches':match_rows, 'metrics':{
        'candidate_count':count, 'reference_count':total, 'true_positive':correct,
        'false_positive':count-correct, 'false_negative':total-correct,
        'duplicate_count':len(matched)-correct, 'unmatched_count':count-len(matched),
        'precision':correct/count if count else None, 'recall':correct/total if total else None}}


def save_evaluation(database, project_id, payload):
    with database.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        current = _snapshot(connection, project_id)
        old = _evaluation(connection, project_id, current['snapshot'])
        revision = old['revision'] if old else 0
        if (type(payload.get('revision')) is not int or payload['revision'] != revision
                or payload.get('snapshot') != current['snapshot']):
            raise EvaluationChanged('후보나 저장된 평가가 바뀌었습니다. 최신 목록을 열어 다시 확인해 주세요.')
        if not current['can_evaluate']:
            raise ValueError('방송 분석에서 후보 발견 또는 콘텐츠 없음 판단이 끝난 뒤 평가해 주세요.')
        result = _score(current['candidates'], payload.get('references'), payload.get('matches'))
        connection.execute("""INSERT INTO discovery_evaluations(project_id,snapshot,revision,evaluation_json)
            VALUES(?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET snapshot=excluded.snapshot,
            revision=excluded.revision,evaluation_json=excluded.evaluation_json""",
            (project_id,current['snapshot'],revision+1,json.dumps(result,ensure_ascii=False)))
        return {**current, 'evaluation':{**result, 'revision':revision+1, 'stale':False}}
