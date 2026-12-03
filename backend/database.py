from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import sqlite3
import uuid
from contextlib import contextmanager, closing, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .project_run_locks import ProjectRunLocks

ROOT = Path(__file__).resolve().parent
_NO_TRANSCRIPT_GUARD = object()
_PRODUCER_EVIDENCE_KEYS = ('sound_grounding', 'learned_dialogue_reuse_review')


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _retained_sound_grounding(metadata, cuts, candidate_ids):
    """A sound-led inference needs every cited observation in the current edit."""
    if not isinstance(metadata, dict) or 'sound_grounding' not in metadata:
        return metadata
    result = dict(metadata)
    records = result.pop('sound_grounding')
    if not isinstance(records, list):
        return result
    spans = []
    for cut in cuts:
        if cut['pacing_mode'] == 'CUT':
            continue
        start, end = cut['source_start_sec'], cut['source_end_sec']
        # A sentence can cross a simple split and still play uninterrupted.
        if spans and spans[-1][1] == start:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))

    def source_time(value):
        return type(value) in (int, float) and math.isfinite(value) and value >= 0

    kept = []
    for record in records:
        if not isinstance(record, dict) or record.get('candidate_id') not in candidate_ids:
            continue
        lines, frames = record.get('source_ranges', []), record.get('frame_times', [])
        if not isinstance(lines, list) or not isinstance(frames, list) or not (lines or frames):
            continue
        if record.get('modality') == 'visual':
            anchors = record.get('anchor_frame_times')
            if not frames or (anchors is not None and (
                    not isinstance(anchors, list) or not anchors
                    or not all(source_time(time) and time in frames for time in anchors))):
                continue
        elif record.get('modality') != 'speech' or not lines:
            continue
        if not all(isinstance(line, dict) and source_time(line.get('start_sec')) and source_time(line.get('end_sec'))
                   and line['start_sec'] < line['end_sec']
                   and any(start <= line['start_sec'] and line['end_sec'] <= end for start, end in spans)
                   for line in lines):
            continue
        if not all(source_time(time) and any(start <= time < end for start, end in spans) for time in frames):
            continue
        if lines and record['modality'] == 'visual' and not all(
                any(line['start_sec'] <= time < line['end_sec'] for line in lines) for time in frames):
            continue
        kept.append(record)
    if kept:
        result['sound_grounding'] = kept
    return result


def _remap_composed_evidence_conflicts(connection, manifest, *, include_episodes=False, preserve_evidence=False,
                                       reused_rows=None):
    """Give colliding evidence new IDs without changing existing user records."""
    result = copy.deepcopy(manifest)
    maps = {'event': {}, 'candidate': {}, 'episode': {}}
    tables=[] if preserve_evidence else [('event','events','events'),('candidate','candidates','content_candidates')]
    if include_episodes:tables.append(('episode','episodes','episodes'))
    for kind, collection, table in tables:
        key=kind+'_id'
        # Manifest validation accepts identifiers convertible to strings; SQLite
        # stores these keys as text even if a custom producer supplied numbers.
        incoming={str(item[key]) for item in result.get(collection,[])}
        known=(reused_rows or {}).get(collection,{})
        maps[kind].update(known)
        reserved=set(incoming) | set(known.values())
        for identity in incoming:
            if identity in known:
                continue
            if not connection.execute(f'SELECT 1 FROM {table} WHERE {key}=?',(identity,)).fetchone():
                continue
            replacement=str(uuid.uuid4())
            while replacement in reserved or connection.execute(
                    f'SELECT 1 FROM {table} WHERE {key}=?',(replacement,)).fetchone():
                replacement=str(uuid.uuid4())
            maps[kind][identity]=replacement
            reserved.add(replacement)
    def rewrite(value, *, joint_selection=False, visual_decision=False, knowledge_decision=False, visual_knowledge=False):
        if isinstance(value,list):return [rewrite(item) for item in value]
        if not isinstance(value,dict):return value
        output={}
        for key,item in value.items():
            if key == 'production_knowledge' and isinstance(item,list):
                output[key] = [rewrite(entry, knowledge_decision=True,
                                       visual_knowledge=value.get('analysis_modality')=='visual_only') for entry in item]
                continue
            if knowledge_decision and key == 'pattern':
                # Reference evidence belongs to its own video. Identical text
                # IDs in the current project must not rewrite its provenance.
                output[key] = item
                continue
            if visual_knowledge and key == 'source_evidence_ids' and isinstance(item,list):
                output[key] = [maps['event'].get(entry,entry) if isinstance(entry,str) else entry for entry in item]
                continue
            if joint_selection and key=='visual_candidate_ids' and isinstance(item,list):
                output[key]=[maps['candidate'].get(str(entry),entry)
                             if isinstance(entry,(str,int)) and not isinstance(entry,bool) else entry for entry in item]
                continue
            if joint_selection and key=='visual' and isinstance(item,list):
                output[key]=[rewrite(entry,visual_decision=True) for entry in item]
                continue
            if visual_decision and key=='id' and isinstance(item,(str,int)) and not isinstance(item,bool):
                output[key]=maps['candidate'].get(str(item),item)
                continue
            kind = 'event' if key in ('event_id','event_ids','related_event_ids') else (
                'candidate' if key in ('candidate_id','candidate_ids') else (
                'episode' if key in ('episode_id','episode_ids') else None))
            if kind and isinstance(item,(str,int)) and not isinstance(item,bool):
                output[key]=maps[kind].get(str(item),item)
            elif kind and isinstance(item,list):
                output[key]=[maps[kind].get(str(entry),entry)
                             if isinstance(entry,(str,int)) and not isinstance(entry,bool) else rewrite(entry)
                             for entry in item]
            else:
                output[key]=rewrite(item,joint_selection=key in ('joint_candidate_selection',
                                                                  'previous_joint_candidate_selection'))
        return output
    return rewrite(result)


# Stored in SQLite ``PRAGMA user_version``. Version 1 is the schema in
# schema.sql plus the column additions in ``_apply_schema``; databases made
# before versioning report 0. Raise this and add an entry to ``MIGRATIONS``
# for each later change.
SCHEMA_VERSION = 5
# v2: activity_measurements table (created by schema.sql; nothing to convert).
# v3: project_content_types table (created by schema.sql; nothing to convert).
# v4: content_categories table, filled with the built-in categories and the
#     categories already given to learned editing styles.
# v5: reference_style_jobs table (created by schema.sql; nothing to convert).


def _add_category(connection, category_id, value, *, builtin, position):
    stamp = now()
    connection.execute(
        'INSERT INTO content_categories(category_id,name,description,rules_json,builtin,position,created_at,updated_at) '
        'VALUES(?,?,?,?,?,?,?,?)',
        (category_id, value['name'], value.get('description', ''), json.dumps(value.get('rules') or {}, ensure_ascii=False),
         1 if builtin else 0, position, stamp, stamp))


def _seed_content_categories(connection):
    from .content_types import builtin_categories, new_category_id
    taken = {row[0].casefold() for row in connection.execute('SELECT name FROM content_categories')}
    ids = {row[0] for row in connection.execute('SELECT category_id FROM content_categories')}
    position = connection.execute('SELECT COALESCE(MAX(position),0) FROM content_categories').fetchone()[0]
    for item in builtin_categories():
        if item['category_id'] in ids or item['name'].casefold() in taken:
            continue
        position += 1
        _add_category(connection, item['category_id'], item, builtin=True, position=position)
        taken.add(item['name'].casefold())
    for (profile,) in connection.execute('SELECT profile_json FROM editing_styles ORDER BY rowid').fetchall():
        try:
            name = ' '.join(str(json.loads(profile).get('category') or '').split())
        except ValueError:
            continue
        if name and name.casefold() not in taken:
            position += 1
            _add_category(connection, new_category_id(), {'name': name}, builtin=False, position=position)
            taken.add(name.casefold())


def ensure_content_category(connection, name):
    """A category typed for a learned editing style joins the category list (inside the caller's transaction)."""
    from .content_types import new_category_id
    name = ' '.join(str(name or '').split())
    if not name or connection.execute('SELECT 1 FROM content_categories WHERE name=?', (name,)).fetchone():
        return
    position = connection.execute('SELECT COALESCE(MAX(position),0)+1 FROM content_categories').fetchone()[0]
    _add_category(connection, new_category_id(), {'name': name}, builtin=False, position=position)


MIGRATIONS: dict[int, Any] = {4: _seed_content_categories}


class DatabaseVersionError(RuntimeError):
    pass


class Database:
    connection_timeout_sec = 30

    def delete_project(self, project_id):
        lease = self.project_locks.try_acquire(project_id)
        if lease is None:
            raise ValueError('작업을 중단한 뒤 프로젝트를 삭제하세요.')
        with closing(lease), self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if not connection.execute('SELECT 1 FROM projects WHERE project_id=?', (project_id,)).fetchone():
                raise ValueError('프로젝트를 찾을 수 없습니다.')
            if connection.execute("SELECT 1 FROM pipeline_steps WHERE project_id=? AND status='RUNNING'", (project_id,)).fetchone():
                raise ValueError('작업을 중단한 뒤 프로젝트를 삭제하세요.')
            if connection.execute("SELECT 1 FROM upload_jobs u JOIN episodes e ON e.episode_id=u.episode_id WHERE e.project_id=? AND u.status IN ('QUEUED','UPLOADING','RETRY_QUEUED','RUNNING')", (project_id,)).fetchone():
                raise ValueError('업로드 작업이 있는 프로젝트는 삭제할 수 없습니다.')
            connection.execute('DELETE FROM projects WHERE project_id=?', (project_id,))
        return {'deleted': True, 'project_id': project_id, 'media_preserved': True}

    def __init__(self, path: str | Path, *, upgrade_backup_directory: str | Path | None = None):
        self.path = str(path)
        self.upgrade_backup_directory = (Path(upgrade_backup_directory) if upgrade_backup_directory
                                         else Path(self.path).expanduser().resolve().parent / 'backups')
        self.upgrade_backup: str | None = None
        self.project_locks = ProjectRunLocks(path)
        self.upload_locks = ProjectRunLocks(path, group='upload')
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=self.connection_timeout_sec)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {self.connection_timeout_sec * 1000}")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def stored_version(self) -> tuple[int, bool]:
        """(PRAGMA user_version, whether the file already holds AICUT tables)."""
        with closing(sqlite3.connect(self.path, timeout=self.connection_timeout_sec)) as connection:
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            has_tables = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1").fetchone()
        return int(version), bool(has_tables)

    def initialize(self) -> None:
        """Create or upgrade the schema; an existing database is backed up first and restored on failure."""
        version, has_tables = self.stored_version()
        if version > SCHEMA_VERSION:
            raise DatabaseVersionError(
                f'이 DB는 더 새 버전의 AICUT에서 사용한 것입니다(DB v{version}, 이 앱 v{SCHEMA_VERSION}). '
                '최신 AICUT로 여세요. 파일은 바꾸지 않았습니다.')
        backup = None
        if has_tables and version < SCHEMA_VERSION:
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
            backup = self.backup_to(self.upgrade_backup_directory /
                                    f'pre-upgrade-v{version}-to-v{SCHEMA_VERSION}-{stamp}.sqlite3')['path']
        try:
            with self.connect() as connection:
                self._apply_schema(connection)
                for target in range(version + 1, SCHEMA_VERSION + 1):
                    if target in MIGRATIONS:
                        MIGRATIONS[target](connection)
                connection.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
        except Exception as error:
            if backup is None:
                raise
            self._restore_from(backup)
            raise DatabaseVersionError(
                f'DB 업그레이드(v{version}→v{SCHEMA_VERSION})에 실패해 업그레이드 전 상태로 되돌렸습니다. '
                f'백업: {backup} · 원인: {error}') from error
        self.upgrade_backup = backup

    def _restore_from(self, backup: str) -> None:
        with closing(sqlite3.connect(backup)) as source, \
                closing(sqlite3.connect(self.path, timeout=self.connection_timeout_sec)) as target:
            source.backup(target)

    def _apply_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        if 'evidence_basis' not in {r['name'] for r in connection.execute('PRAGMA table_info(events)')}:
            connection.execute('ALTER TABLE events ADD COLUMN evidence_basis TEXT')
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(pipeline_steps)")}
        migrations = {
            "input_hash": "ALTER TABLE pipeline_steps ADD COLUMN input_hash TEXT",
            "checkpoint_version": "ALTER TABLE pipeline_steps ADD COLUMN checkpoint_version INTEGER NOT NULL DEFAULT 1",
            "attempt_count": "ALTER TABLE pipeline_steps ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0",
        }
        for column, statement in migrations.items():
            if column not in columns:
                connection.execute(statement)

        timeline_columns = {row["name"] for row in connection.execute("PRAGMA table_info(edit_timeline)")}
        if "pacing_reason" not in timeline_columns:
            connection.execute("ALTER TABLE edit_timeline ADD COLUMN pacing_reason TEXT NOT NULL DEFAULT ''")
        upload_columns = {row["name"] for row in connection.execute("PRAGMA table_info(upload_jobs)")}
        upload_migrations = {
            "publication_status": "ALTER TABLE upload_jobs ADD COLUMN publication_status TEXT NOT NULL DEFAULT 'PRIVATE'",
            "scheduled_publish_at": "ALTER TABLE upload_jobs ADD COLUMN scheduled_publish_at TEXT",
            "thumbnail_uploaded_at": "ALTER TABLE upload_jobs ADD COLUMN thumbnail_uploaded_at TEXT",
            "upload_session_url": "ALTER TABLE upload_jobs ADD COLUMN upload_session_url TEXT",
            "uploaded_bytes": "ALTER TABLE upload_jobs ADD COLUMN uploaded_bytes INTEGER NOT NULL DEFAULT 0",
            "attempt_count": "ALTER TABLE upload_jobs ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0",
        }
        for column, statement in upload_migrations.items():
            if column not in upload_columns:
                connection.execute(statement)
        reference_columns = {row["name"] for row in connection.execute("PRAGMA table_info(reference_analysis_jobs)")}
        if "signal_options_json" not in reference_columns:
            connection.execute(
                "ALTER TABLE reference_analysis_jobs ADD COLUMN signal_options_json TEXT NOT NULL DEFAULT '{}'")

    def backup_to(self, destination: str | Path) -> dict[str, Any]:
        target = Path(destination).expanduser().resolve()
        source = Path(self.path).expanduser().resolve()
        if target == source:
            raise ValueError("backup 대상은 현재 SQLite DB와 달라야 합니다.")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            with self.connect() as source_connection, closing(sqlite3.connect(temporary)) as backup_connection:
                source_connection.backup(backup_connection)
            with closing(sqlite3.connect(temporary)) as verification_connection:
                integrity = verification_connection.execute("PRAGMA quick_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimeError(f"SQLite backup 무결성 검사에 실패했습니다: {integrity}")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        digest = hashlib.sha256()
        with target.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
        return {
            "path": str(target), "size_bytes": target.stat().st_size,
            "sha256": digest.hexdigest(), "integrity": integrity, "created_at": now(),
        }

    def save_scheduler_run(self, results: dict, completed_at: str | None = None) -> dict[str, Any]:
        timestamp = completed_at or now()
        payload = json.dumps(results, ensure_ascii=False, sort_keys=True)
        with self.connect() as connection:
            cursor = connection.execute(
                "INSERT INTO runtime_scheduler_runs(completed_at,results_json) VALUES(?,?)",
                (timestamp, payload),
            )
            row = connection.execute(
                "SELECT * FROM runtime_scheduler_runs WHERE run_id=?", (cursor.lastrowid,),
            ).fetchone()
        item = dict(row)
        item["results"] = json.loads(item.pop("results_json"))
        return item

    def list_scheduler_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        if limit <= 0 or limit > 500:
            raise ValueError("scheduler run 조회 limit은 1~500이어야 합니다.")
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runtime_scheduler_runs ORDER BY run_id DESC LIMIT ?", (limit,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["results"] = json.loads(item.pop("results_json"))
            result.append(item)
        return result

    def create_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        project_id = str(uuid.uuid4())
        timestamp = now()
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO projects
                (project_id,name,file_path,duration_sec,status,progress,target_duration_hint,
                 channel_ref,calibration_profile_id,media_info_json,error_message,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (project_id, payload.get("name") or Path(payload["file_path"]).stem,
                 payload["file_path"], float(payload.get("duration_sec", 0)), "QUEUED", 0,
                 payload.get("target_duration_hint"), payload.get("channel_ref"),
                 payload.get("calibration_profile_id"), "{}", None, timestamp, timestamp),
            )
            self._log(connection, project_id, "QUEUED", "프로젝트가 분석 큐에 등록되었습니다.")
        return self.get_project(project_id)

    def list_projects(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT p.*,
                (SELECT count(*) FROM content_candidates c WHERE c.project_id=p.project_id) candidate_count,
                (SELECT count(*) FROM episodes e WHERE e.project_id=p.project_id) episode_count
                FROM projects p ORDER BY p.created_at DESC"""
            ).fetchall()
        return [dict(row) for row in rows]

    def get_project(self, project_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute("SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone()
            options = connection.execute('SELECT options_json FROM project_run_options WHERE project_id=?', (project_id,)).fetchone()
        if not row:
            raise KeyError(project_id)
        saved_options = json.loads(options[0]) if options else {}
        return {**dict(row), 'render_output_directory': saved_options.get('render_output_directory', ''),
                'analysis_workspace_directory': saved_options.get('analysis_workspace_directory', ''),
                'editing_style_id': saved_options.get('editing_style_id')}

    def update_status(self, project_id: str, status: str, progress: int, message: str) -> None:
        with self.connect() as connection:
            result = connection.execute(
                "UPDATE projects SET status=?,progress=?,updated_at=?,error_message=CASE WHEN ?='FAILED' THEN error_message ELSE NULL END WHERE project_id=?",
                (status, progress, now(), status, project_id),
            )
            if not result.rowcount:
                raise KeyError(project_id)
            self._log(connection, project_id, status, message)

    def set_media_info(self, project_id: str, media_info: dict[str, Any]) -> None:
        with self.connect() as connection:
            result = connection.execute(
                "UPDATE projects SET duration_sec=?,media_info_json=?,updated_at=? WHERE project_id=?",
                (media_info["duration_sec"], json.dumps(media_info, ensure_ascii=False), now(), project_id),
            )
            if not result.rowcount:
                raise KeyError(project_id)

    def fail_project(self, project_id: str, message: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE projects SET status='FAILED',error_message=?,updated_at=? WHERE project_id=?",
                (message, now(), project_id),
            )
            self._log(connection, project_id, "FAILED", message)

    def save_pipeline_step(
        self, project_id: str, step: str, status: str, progress: int,
        output: dict[str, Any] | None = None, error_message: str | None = None,
        input_hash: str | None = None, checkpoint_version: int = 1,
    ) -> dict[str, Any]:
        timestamp = now()
        with self.connect() as connection:
            if not connection.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
                raise KeyError(project_id)
            previous = connection.execute(
                "SELECT started_at FROM pipeline_steps WHERE project_id=? AND step=?", (project_id, step),
            ).fetchone()
            started_at = (previous["started_at"] if previous else None) or (timestamp if status == "RUNNING" else None)
            completed_at = timestamp if status in {"COMPLETE", "FAILED", "CANCELLED"} else None
            connection.execute(
                """INSERT INTO pipeline_steps
                (project_id,step,status,progress,output_json,input_hash,checkpoint_version,attempt_count,
                 error_message,started_at,completed_at,updated_at)
                VALUES(?,?,?,?,?,?,?,CASE WHEN ?='RUNNING' THEN 1 ELSE 0 END,?,?,?,?)
                ON CONFLICT(project_id,step) DO UPDATE SET
                  status=excluded.status,progress=excluded.progress,output_json=excluded.output_json,
                  input_hash=COALESCE(excluded.input_hash,pipeline_steps.input_hash),
                  checkpoint_version=excluded.checkpoint_version,
                  attempt_count=pipeline_steps.attempt_count + CASE WHEN excluded.status='RUNNING' THEN 1 ELSE 0 END,
                  error_message=excluded.error_message,
                  started_at=COALESCE(pipeline_steps.started_at,excluded.started_at),
                  completed_at=excluded.completed_at,updated_at=excluded.updated_at""",
                (project_id, step, status, progress, json.dumps(output or {}, ensure_ascii=False),
                 input_hash, checkpoint_version, status, error_message, started_at, completed_at, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM pipeline_steps WHERE project_id=? AND step=?", (project_id, step),
            ).fetchone()
        value = dict(row)
        value["output"] = json.loads(value.pop("output_json"))
        return value

    def recover_interrupted_pipeline_steps(self) -> list[dict[str, str]]:
        """Recover only projects for which there is no live pipeline owner."""
        with self.connect() as connection:
            projects = connection.execute(
                """SELECT project_id FROM pipeline_steps WHERE status='RUNNING'
                UNION SELECT project_id FROM episodes WHERE render_status IN ('RUNNING','RENDERING')
                ORDER BY project_id"""
            ).fetchall()
        recovered = []
        for row in projects:
            project_id = row['project_id']
            lease = self.project_locks.try_acquire(project_id)
            if lease is not None:
                with closing(lease):
                    recovered.extend(self.recover_claimed_project(project_id))
        return recovered

    def recover_claimed_project(self, project_id):
        """The caller must hold this project's execution lock."""
        timestamp = now()
        message = "이전 프로세스에서 중단된 pipeline 단계를 복구했습니다."
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            rows = connection.execute(
                """SELECT project_id,step FROM pipeline_steps WHERE project_id=?
                AND status='RUNNING' ORDER BY updated_at""", (project_id,)
            ).fetchall()
            if rows:
                connection.execute(
                    """UPDATE pipeline_steps SET status='CANCELLED',error_message=?,
                    completed_at=?,updated_at=? WHERE project_id=? AND status='RUNNING'""",
                    (message, timestamp, timestamp, project_id),
                )
            interrupted = connection.execute(
                """UPDATE episodes SET render_status='CANCELLED' WHERE project_id=?
                AND render_status IN ('RUNNING','RENDERING')""", (project_id,)
            ).rowcount
            if rows or interrupted:
                connection.execute(
                    """UPDATE projects SET status='QUEUED',error_message=NULL,updated_at=?
                    WHERE project_id=?""", (timestamp, project_id)
                )
                self._log(connection, project_id, "QUEUED", message)
        return [dict(row) for row in rows]

    def pipeline_steps(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM pipeline_steps WHERE project_id=? ORDER BY updated_at", (project_id,),
            ).fetchall()
        result = []
        for row in rows:
            value = dict(row)
            raw_output = value.pop("output_json")
            try:
                value["output"] = json.loads(raw_output)
                value["corrupt_output"] = not isinstance(value["output"], dict)
                if value["corrupt_output"]:
                    value["output"] = {}
            except (TypeError, json.JSONDecodeError):
                value["output"] = {}
                value["corrupt_output"] = True
            result.append(value)
        return result

    def analysis_input(self, project_id: str, *, editing_context=None) -> dict[str, Any]:
        from .editing_styles import execution_style, selected_style
        if editing_context is None:
            style = selected_style(self, project_id)
            examples = self.reviewed_editing_examples(style)
        else:
            style, examples = copy.deepcopy(editing_context)
        project = self.get_project(project_id)
        with self.connect() as connection:
            windows = connection.execute(
                "SELECT pass_kind,start_sec,end_sec,reason,status FROM scan_windows WHERE project_id=? ORDER BY start_sec",
                (project_id,),
            ).fetchall()
            segments = connection.execute(
                """SELECT track_index,start_sec,end_sec,speaker_tag,text,confidence,words_json
                FROM transcript_segments WHERE project_id=? ORDER BY start_sec,track_index""", (project_id,),
            ).fetchall()
            artifacts = connection.execute(
                "SELECT kind,path,metadata_json FROM source_artifacts WHERE project_id=? AND kind NOT IN ('transcript_source_identity','audio_source_identity','imported_transcript') ORDER BY artifact_id", (project_id,),
            ).fetchall()
            observations = connection.execute(
                """SELECT modality,kind,track_index,start_sec,end_sec,confidence,payload_json
                FROM analysis_observations WHERE project_id=? ORDER BY start_sec,modality,track_index""",
                (project_id,),
            ).fetchall()
            summaries = connection.execute(
                """SELECT sequence_order,start_sec,end_sec,summary,memory_json,precision_ranges_json
                FROM understanding_windows WHERE project_id=? ORDER BY sequence_order""", (project_id,),
            ).fetchall()
            event_rows = connection.execute(
                "SELECT event_id,summary,people_json,relations_json,evidence_basis FROM events WHERE project_id=? ORDER BY rowid",
                (project_id,),
            ).fetchall()
            candidate_rows = connection.execute(
                """SELECT candidate_id,core_summary,related_event_ids_json,required_context,
                independence_score,decision,decision_reason,user_feedback FROM content_candidates
                WHERE project_id=? ORDER BY independence_score DESC""", (project_id,),
            ).fetchall()
            retrieval_rows = connection.execute(
                """SELECT candidate_id,query,start_sec,end_sec,score,scene_role,reasons_json
                FROM scene_retrieval_results WHERE project_id=? ORDER BY candidate_id,score DESC,start_sec""",
                (project_id,),
            ).fetchall()
            planning_rows = connection.execute(
                """SELECT planning_version_id,version_number,manifest_json,created_at FROM planning_versions
                WHERE project_id=? ORDER BY version_number DESC""", (project_id,),
            ).fetchall()
        transcript = [self._decode(dict(row), "words_json") for row in segments]
        observation_items = [self._decode(dict(row), "payload_json") for row in observations]
        timeline = [{
            "modality": "STT", "kind": "TRANSCRIPT_SEGMENT", "track_index": item["track_index"],
            "start_sec": item["start_sec"], "end_sec": item["end_sec"], "confidence": item["confidence"],
            "payload": {"speaker_tag": item["speaker_tag"], "text": item["text"], "words": item["words"]},
        } for item in transcript] + observation_items
        timeline.sort(key=lambda item: (
            item["start_sec"], item["end_sec"], {"STT": 0, "AUDIO": 1, "VISION": 2}[item["modality"]],
            -1 if item.get("track_index") is None else item["track_index"],
        ))
        events = []
        with self.connect() as connection:
            for row in event_rows:
                event = self._decode(self._decode(dict(row), "people_json"), "relations_json")
                if event['evidence_basis'] is None:
                    del event['evidence_basis']
                mentions = connection.execute(
                    """SELECT source_start_sec start_sec,source_end_sec end_sec,role
                    FROM event_mentions WHERE event_id=? ORDER BY source_start_sec""", (event["event_id"],),
                ).fetchall()
                event["mentions"] = [dict(item) for item in mentions]
                events.append(event)
        episode_items = self.list_episodes(project_id)
        for episode in episode_items:
            episode["timeline"] = self.get_timeline(episode["episode_id"])
        active_strategy = self.active_strategy(project.get("channel_ref")) if project.get("channel_ref") else None
        return {
            "project": {
                "project_id": project_id, "duration_sec": project["duration_sec"],
                **({'channel_ref': project['channel_ref']} if active_strategy else {}),
                "file_path": project['file_path'],
                "media_info": json.loads(project.get("media_info_json") or "{}"),
                "target_duration_hint": project.get("target_duration_hint"),
            },
            "scan_windows": [dict(row) for row in windows],
            "transcript": transcript,
            "artifacts": [self._decode(dict(row), "metadata_json") for row in artifacts],
            "observations": observation_items,
            "timeline": timeline,
            "understanding_windows": [self._decode(self._decode(dict(row), "memory_json"), "precision_ranges_json")
                                      for row in summaries],
            "events": events,
            "candidates": [{
                "candidate_id": item["candidate_id"], "summary": item["core_summary"],
                "event_ids": item["related_event_ids"], "required_context": item["required_context"],
                "independence_score": item["independence_score"], "decision": item["decision"],
                "decision_reason": item["decision_reason"],
                "user_feedback": item.get("user_feedback") or "",
            } for item in (self._decode(dict(row), "related_event_ids_json") for row in candidate_rows)],
            "retrieved_scenes": [self._decode(dict(row), "reasons_json") for row in retrieval_rows],
            "planning_versions": [self._decode(dict(row), "manifest_json") for row in planning_rows],
            "production_strategy": active_strategy,
            # A shared snapshot can contain the original examples. Only the
            # separately selected, provenance-checked copies belong in analysis.
            "editing_style": execution_style(style),
            "reviewed_editing_examples": examples,
            "production_patterns": self.list_production_patterns(),
            "episodes": episode_items,
            **({'activity_leads': activity} if (activity := self.activity_leads(project_id)) else {}),
            **({'activity_spans': spans} if (spans := self.activity_spans(project_id)) is not None else {}),
        }

    def reviewed_editing_examples(self, style, *, include_excluded=False, connection=None):
        from .editing_styles import list_styles, style_pair_ids
        from .learning_provenance import confirmed_example_context
        if style and 'reviewed_editing_examples' in style:
            examples = style['reviewed_editing_examples']
            if not isinstance(examples, list) or any(not isinstance(item, dict) for item in examples):
                raise ValueError('편집법의 검수 예시 형식이 올바르지 않습니다.')
            excluded = style.get('excluded_pair_ids', [])
            if not isinstance(excluded,list) or any(not isinstance(pair_id,str) for pair_id in excluded):
                raise ValueError('편집법에서 제외한 예시 목록이 올바르지 않습니다.')
            return [confirmed_example_context(item) for item in examples
                    if include_excluded or item.get('pair_id') not in excluded]
        classified_pairs = {p for s in list_styles(self, connection=connection) for p in style_pair_ids(s)}
        selected_pairs = set(style_pair_ids(style)) if style else set()
        if style and not include_excluded:
            selected_pairs.difference_update(style.get('excluded_pair_ids', []))
        return [
                confirmed_example_context({'pair_id': p['pair_id'], 'instruction': p['selection_analysis'].get('editing_instruction'),
                 'cut_decisions': p['selection_analysis'].get('cut_decisions', []),
                 'reviewed_matches': p['selection_analysis'].get('reviewed_matches', []),
                 **({'style_observations': p['selection_analysis']['style_observations'],
                     'observation_limitations': p['selection_analysis'].get('observation_limitations', [])}
                    if p['selection_analysis'].get('style_observations') else {}),
                 'alignment_scope': p['selection_analysis'].get('alignment_scope') or
                    ('partial_matches' if p['selection_analysis'].get('alignment_basis') == 'speech_similarity_reviewed' else 'unknown'),
                 'reordered_cuts': p['selection_analysis'].get('reordered_cuts', []),
                 # Keep the reviewed relationship between repeated and
                 # emphasized cuts, not just a boolean on an isolated cut.
                 **{key:p['selection_analysis'][key] for key in
                    ('repeated_sources','emphasized_cuts','discarded_cuts')
                    if isinstance(p['selection_analysis'].get(key),list)}})
                for p in self.list_source_output_pairs(connection=connection) if p['selection_analysis'].get('human_reviewed')
                and (p['pair_id'] in selected_pairs if style else p['pair_id'] not in classified_pairs)
            ]

    def apply_pacing_decisions(self, project_id: str, decisions: list[dict[str, Any]], *,
                               application_hash: str | None = None, episode_ids: list[str] | None = None,
                               pacing_executable: list[str] | None = None,
                               expected_episodes: list[dict[str, Any]] | None = None,
                               expected_input: dict[str, Any] | None = None,
                               editing_context: Any = None) -> int:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if application_hash is not None:
                if (not isinstance(application_hash,str) or len(application_hash)!=64
                        or any(ch not in '0123456789abcdef' for ch in application_hash)
                        or not isinstance(episode_ids,list) or not episode_ids
                        or any(not isinstance(item,str) or not item for item in episode_ids)
                        or len(episode_ids)!=len(set(episode_ids))
                        or not isinstance(pacing_executable,list) or not pacing_executable
                        or any(not isinstance(item,str) or not item for item in pacing_executable)):
                    raise ValueError('페이싱 적용 정보가 올바르지 않습니다.')
                allowed=set(episode_ids)
                if any(item.get('episode_id') not in allowed for item in decisions):
                    raise ValueError('선택한 영상 밖의 페이싱은 적용할 수 없습니다.')
                rows=connection.execute('SELECT episode_id FROM episodes WHERE project_id=?',(project_id,)).fetchall()
                if not allowed <= {row['episode_id'] for row in rows}:
                    raise ValueError('페이싱 대상 영상이 변경되어 기존 영상을 보존합니다.')
                if connection.execute('SELECT 1 FROM pacing_applications WHERE project_id=? AND application_hash=?',
                                      (project_id,application_hash)).fetchone():
                    return 0
                if expected_episodes is not None:
                    if (not isinstance(expected_episodes,list) or
                            any(not isinstance(item,dict) or not isinstance(item.get('episode_id'),str)
                                for item in expected_episodes)):
                        raise ValueError('페이싱 입력 영상 기록이 올바르지 않습니다.')
                    expected={item['episode_id']:item for item in expected_episodes}
                    if len(expected)!=len(expected_episodes) or set(expected)!=allowed:
                        raise ValueError('페이싱 입력 영상이 선택한 영상과 다릅니다.')
                    for episode_id,wanted in expected.items():
                        row=connection.execute('SELECT * FROM episodes WHERE project_id=? AND episode_id=?',
                                               (project_id,episode_id)).fetchone()
                        current=dict(row) if row else None
                        if current is not None:
                            for key in ('candidate_ids_json','planned_structure_json','metadata_json'):
                                current=self._decode(current,key)
                            cuts=connection.execute('SELECT * FROM edit_timeline WHERE episode_id=? ORDER BY sequence_order',
                                                    (episode_id,)).fetchall()
                            current['timeline']=[self._decode(dict(cut),'visual_effect_json') for cut in cuts]
                        if current!=wanted:
                            raise ValueError('페이싱 분석 중 영상이나 편집이 변경되어 기존 편집을 보존합니다.')
                if expected_input is not None:
                    if not isinstance(expected_input,dict):
                        raise ValueError('페이싱 판단 근거 기록이 올바르지 않습니다.')
                    # BEGIN IMMEDIATE above excludes concurrent writers. The
                    # following WAL reads therefore see a stable committed view
                    # until the pacing decisions are applied in this transaction.
                    current_input=self.analysis_input(project_id,editing_context=editing_context)
                    current_input={**current_input,'episodes':[item for item in current_input['episodes']
                                                               if item['episode_id'] in allowed]}
                    if current_input!=expected_input:
                        raise ValueError('페이싱 분석 중 대사나 사건 등 판단 근거가 변경되어 기존 편집을 보존합니다.')
            final_modes = {}
            for item in decisions:
                final_modes.setdefault(item['episode_id'], {})[item['sequence_order']] = item['pacing_mode']
            for episode_id, modes in final_modes.items():
                # A reprise review assessed the order and surrounding context of the entire edit.
                # Consider the net playback change when a batch updates one cut more than once.
                prior_modes = connection.execute("""
                    SELECT t.sequence_order,t.pacing_mode FROM episodes e JOIN edit_timeline t USING(episode_id)
                    WHERE e.project_id=? AND e.episode_id=?
                    AND json_type(e.metadata_json,'$.learned_dialogue_reuse_review') IS NOT NULL""",
                    (project_id,episode_id))
                if any(order in modes and (mode == 'CUT') != (modes[order] == 'CUT') for order,mode in prior_modes):
                    connection.execute("""UPDATE episodes
                        SET metadata_json=json_remove(metadata_json,'$.learned_dialogue_reuse_review')
                        WHERE episode_id=?""", (episode_id,))
            for item in decisions:
                result = connection.execute(
                    """UPDATE edit_timeline SET pacing_mode=?,pacing_reason=?
                    WHERE episode_id IN (SELECT episode_id FROM episodes WHERE project_id=?)
                    AND episode_id=? AND sequence_order=?""",
                    (item["pacing_mode"], item["reason"], project_id,
                     item["episode_id"], item["sequence_order"]),
                )
                if not result.rowcount:
                    raise ValueError("페이싱 결과가 존재하지 않는 프로젝트 컷을 참조합니다.")
            for episode_id in {item['episode_id'] for item in decisions if item['pacing_mode']=='CUT'}:
                row = connection.execute('SELECT metadata_json,candidate_ids_json FROM episodes WHERE episode_id=?',
                                         (episode_id,)).fetchone()
                metadata = json.loads(row['metadata_json'])
                if 'sound_grounding' in metadata:
                    cuts = connection.execute("""SELECT source_start_sec,source_end_sec,pacing_mode FROM edit_timeline
                        WHERE episode_id=? ORDER BY sequence_order""", (episode_id,))
                    retained = _retained_sound_grounding(metadata, cuts, json.loads(row['candidate_ids_json']))
                    if retained != metadata:
                        connection.execute('UPDATE episodes SET metadata_json=? WHERE episode_id=?',
                                           (json.dumps(retained, ensure_ascii=False), episode_id))
            if application_hash is not None:
                connection.execute('''INSERT INTO pacing_applications
                    (project_id,application_hash,episode_ids_json,applied_at) VALUES(?,?,?,?)''',
                    (project_id,application_hash,json.dumps({'episode_ids':sorted(episode_ids),
                                                             'executable':pacing_executable}),now()))
            self._log(connection, project_id, "PLANNING", f"스마트 페이싱 컷 {len(decisions)}개 적용")
        return len(decisions)

    def pacing_application(self, project_id: str, application_hash: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row=connection.execute('SELECT episode_ids_json FROM pacing_applications WHERE project_id=? AND application_hash=?',
                                   (project_id,application_hash)).fetchone()
        if not row:return None
        try:value=json.loads(row['episode_ids_json'])
        except (TypeError,ValueError):return None
        if (not isinstance(value,dict) or not isinstance(value.get('episode_ids'),list)
                or not all(isinstance(item,str) for item in value['episode_ids'])
                or not isinstance(value.get('executable'),list)):
            return None
        return value

    def save_planning_version(self, project_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as connection:
            if not connection.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
                raise KeyError(project_id)
            version = connection.execute(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM planning_versions WHERE project_id=?", (project_id,),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO planning_versions(project_id,version_number,manifest_json,created_at)
                VALUES(?,?,?,?)""", (project_id, version, json.dumps(manifest, ensure_ascii=False), now()),
            )
            row = connection.execute(
                "SELECT * FROM planning_versions WHERE project_id=? AND version_number=?", (project_id, version),
            ).fetchone()
        return self._decode(dict(row), "manifest_json")

    def latest_planning_version_for_episode(self, episode_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self._episode_planning_version(connection, episode_id)

    @staticmethod
    def _episode_planning_version(connection, episode_id):
        rows = connection.execute(
                """SELECT v.planning_version_id,v.version_number,v.created_at,v.manifest_json,e.metadata_json FROM planning_versions v
                JOIN episodes e ON e.project_id=v.project_id WHERE e.episode_id=?
                ORDER BY v.version_number DESC""", (episode_id,),
            ).fetchall()
        if not rows:return None
        try:metadata=json.loads(rows[0]['metadata_json'])
        except (ValueError,TypeError):return None
        # An explicit re-edit can change cuts, subtitles, or effects after the
        # saved plan. Keep the historical plan, but do not attribute the edited
        # output's performance to it until a new provenance record exists.
        if not isinstance(metadata,dict) or 'previous_timeline' in metadata:return None
        for row in rows:
            try:manifest=json.loads(row['manifest_json'])
            except (ValueError,TypeError):continue
            if not isinstance(manifest,dict) or not isinstance(manifest.get('episodes'),list):continue
            if any(isinstance(item,dict) and item.get('episode_id') is not None
                   and str(item['episode_id'])==str(episode_id)
                   for item in manifest['episodes']):
                return {key:row[key] for key in ('planning_version_id','version_number','created_at')}
        return None

    def replace_retrieved_scenes(self, project_id: str, scenes: list[dict[str, Any]], *,
                                 expected_signature: str | None = None,
                                 executable: list[str] | None = None,
                                 editing_context=None) -> int:
        duration = float(self.get_project(project_id)["duration_sec"])
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if expected_signature is not None:
                from .retrieval import scene_retrieval_input
                current=self.analysis_input(project_id,editing_context=editing_context)
                _,signature=scene_retrieval_input(current,executable)
                if signature!=expected_signature:
                    raise ValueError('장면 검색 중 원본 근거나 후보 검토가 변경되어 이전 검색 결과를 보존합니다. 다시 검색하세요.')
            candidate_ids = {row[0] for row in connection.execute(
                "SELECT candidate_id FROM content_candidates WHERE project_id=?", (project_id,),
            )}
            rows = []
            for item in scenes:
                start, end, score = float(item["start_sec"]), float(item["end_sec"]), float(item["score"])
                if item["candidate_id"] not in candidate_ids or start < 0 or end <= start or end > duration:
                    raise ValueError("검색 장면의 후보 또는 원본 시간 범위가 올바르지 않습니다.")
                if not 0 <= score <= 1:
                    raise ValueError("검색 장면 점수는 0과 1 사이여야 합니다.")
                rows.append((project_id, item["candidate_id"], item.get("query", ""), start, end, score,
                             item["scene_role"], json.dumps(item["reasons"], ensure_ascii=False)))
            connection.execute("DELETE FROM scene_retrieval_results WHERE project_id=?", (project_id,))
            connection.executemany("""INSERT INTO scene_retrieval_results
                (project_id,candidate_id,query,start_sec,end_sec,score,scene_role,reasons_json)
                VALUES(?,?,?,?,?,?,?,?)""", rows)
            self._log(connection, project_id, "PLANNING", f"검색 장면 {len(rows)}개 저장")
        return len(rows)

    def replace_understanding_windows(self, project_id: str, windows: list[dict[str, Any]]) -> int:
        duration = float(self.get_project(project_id)["duration_sec"])
        rows = []
        for order, item in enumerate(windows):
            start, end = float(item["start_sec"]), float(item["end_sec"])
            if start < 0 or end <= start or end > duration:
                raise ValueError("장기 이해 창이 원본 시간 범위를 벗어났습니다.")
            if not str(item.get("summary", "")).strip() or not isinstance(item.get("memory"), dict):
                raise ValueError("장기 이해 요약과 메모리가 올바르지 않습니다.")
            rows.append((project_id, order, start, end, item["summary"],
                         json.dumps(item["memory"], ensure_ascii=False),
                         json.dumps(item.get("precision_ranges", []), ensure_ascii=False)))
        with self.connect() as connection:
            connection.execute("DELETE FROM understanding_windows WHERE project_id=?", (project_id,))
            connection.executemany("""INSERT INTO understanding_windows
                (project_id,sequence_order,start_sec,end_sec,summary,memory_json,precision_ranges_json)
                VALUES(?,?,?,?,?,?,?)""", rows)
            self._log(connection, project_id, "UNDERSTANDING", f"누적 장기 이해 창 {len(rows)}개 저장")
        return len(rows)

    def replace_observations(self, project_id: str, modality: str, observations: list[dict[str, Any]], *,
                             source_provenance: dict[str, Any] | None = None) -> int:
        if modality not in {"AUDIO", "VISION"}:
            raise ValueError("modality must be AUDIO or VISION")
        duration = float(self.get_project(project_id)["duration_sec"])
        rows = []
        for item in observations:
            start, end = float(item["start_sec"]), float(item["end_sec"])
            if start < 0 or end <= start or end > duration + 1e-6:
                raise ValueError(f"관찰 시간 범위가 원본을 벗어났습니다: {start}~{end}")
            rows.append((project_id, modality, item["kind"], item.get("track_index"), start, end,
                         item.get("confidence"), json.dumps(item.get("payload", {}), ensure_ascii=False)))
        with self.connect() as connection:
            if modality=='AUDIO':
                # A replacement invalidates the old source link even when the
                # new observations came from an external or unknown analyzer.
                connection.execute("DELETE FROM source_artifacts WHERE project_id=? AND kind='audio_source_identity'",(project_id,))
            connection.execute("DELETE FROM analysis_observations WHERE project_id=? AND modality=?", (project_id, modality))
            connection.executemany(
                """INSERT INTO analysis_observations
                (project_id,modality,kind,track_index,start_sec,end_sec,confidence,payload_json)
                VALUES(?,?,?,?,?,?,?,?)""", rows,
            )
            if modality=='AUDIO' and source_provenance:
                from .audio_provenance import audio_observation_fingerprint
                identity=source_provenance.get('source_identity')
                settings=source_provenance.get('settings')
                steps=source_provenance.get('steps')
                if (isinstance(identity,dict) and identity.get('exists') is True
                        and isinstance(identity.get('path'),str) and isinstance(settings,dict)
                        and isinstance(steps,dict) and steps):
                    verified=True
                    for name,input_hash in steps.items():
                        row=connection.execute('SELECT status,input_hash FROM pipeline_steps WHERE project_id=? AND step=?',
                                               (project_id,name)).fetchone()
                        if (not isinstance(name,str) or not name.startswith('AUDIO_ANALYSIS')
                                or not isinstance(input_hash,str) or not row or row['status']!='COMPLETE'
                                or row['input_hash']!=input_hash):
                            verified=False;break
                    if verified:
                        value={'source_identity':identity,'settings':settings,'steps':steps,
                               'observation_hash':audio_observation_fingerprint(observations)}
                        connection.execute('INSERT INTO source_artifacts(project_id,kind,path,metadata_json,created_at) VALUES(?,?,?,?,?)',
                            (project_id,'audio_source_identity',identity['path'],
                             json.dumps(value,ensure_ascii=False,allow_nan=False),now()))
            self._log(connection, project_id, "UNDERSTANDING", f"{modality} 시간축 관찰 {len(rows)}개 저장")
        return len(rows)

    def audio_source_identity(self, project_id: str):
        with self.connect() as connection:
            row=connection.execute("SELECT metadata_json FROM source_artifacts WHERE project_id=? AND kind='audio_source_identity'",
                                   (project_id,)).fetchone()
        if not row:return None
        try:
            value=json.loads(row[0])
            return value if isinstance(value,dict) else None
        except (TypeError,ValueError):return None

    def clear_audio_source_identity(self, project_id: str):
        """Mark retained audio as unverified without deleting observations."""
        with self.connect() as connection:
            connection.execute("DELETE FROM source_artifacts WHERE project_id=? AND kind='audio_source_identity'",
                               (project_id,))

    def replace_precision_observations(self, project_id: str, observations: list[dict[str, Any]]) -> int:
        grouped = {"AUDIO": [], "VISION": []}
        for item in observations:
            modality = item.get("modality")
            if modality not in grouped or not str(item.get("kind", "")).startswith("PRECISION_"):
                raise ValueError("정밀 관찰에는 AUDIO/VISION modality와 PRECISION_ kind가 필요합니다.")
            grouped[modality].append(item)
        duration = float(self.get_project(project_id)["duration_sec"])
        with self.connect() as connection:
            connection.execute("DELETE FROM analysis_observations WHERE project_id=? AND kind LIKE 'PRECISION_%'", (project_id,))
            for modality, items in grouped.items():
                for item in items:
                    start, end = float(item["start_sec"]), float(item["end_sec"])
                    if start < 0 or end <= start or end > duration + 1e-6:
                        raise ValueError(f"정밀 관찰 시간 범위가 원본을 벗어났습니다: {start}~{end}")
                    connection.execute(
                        """INSERT INTO analysis_observations
                        (project_id,modality,kind,track_index,start_sec,end_sec,confidence,payload_json)
                        VALUES(?,?,?,?,?,?,?,?)""",
                        (project_id, modality, item["kind"], item.get("track_index"), start, end,
                         item.get("confidence"), json.dumps(item.get("payload", {}), ensure_ascii=False)),
                    )
            self._log(connection, project_id, "UNDERSTANDING", f"2차 정밀 관찰 {len(observations)}개 저장")
        return len(observations)

    def run_options(self, project_id, changes=None):
        self.get_project(project_id)
        with self.connect() as connection:
            row = connection.execute('SELECT options_json FROM project_run_options WHERE project_id=?', (project_id,)).fetchone()
            value = json.loads(row[0]) if row else {}
            if changes is not None:
                # An explicit library selection supersedes an editor's old snapshot.
                if 'editing_style_id' in changes and 'editing_style_snapshot' not in changes:
                    value.pop('editing_style_snapshot', None)
                # A different selected library style replaces an earlier global
                # subtitle override unless this same request specifies one.
                # Keep per-episode overrides and same-style requests intact.
                if ('editing_style_id' in changes and changes['editing_style_id'] != value.get('editing_style_id')
                        and 'subtitle_style' not in changes):
                    value.pop('subtitle_style', None)
                value.update(changes)
                connection.execute('INSERT OR REPLACE INTO project_run_options VALUES(?,?)', (project_id, json.dumps(value)))
            return value

    def import_analysis(self, project_id: str, manifest: dict[str, Any], *, append: bool = False,
                        remap_composed_conflicts: bool = False, application_id: str | None = None,
                        preserve_existing: bool = False, legacy_reuse: bool = False,
                        record_planning_version: bool = False,
                        expected_planning_signature: str | None = None,
                        expected_planning_existing_guard: str | None = None,
                        planning_executable: list[str] | None = None,
                        editing_context=None, discovery_validation=None) -> dict[str, Any]:
        """Atomically replace AI analysis output using the documented interchange contract."""
        from .producer import validate_analysis_manifest

        project = self.get_project(project_id)
        manifest = validate_analysis_manifest(manifest, float(project["duration_sec"]))
        if remap_composed_conflicts and not append:
            raise ValueError('기존 자료와의 식별자 충돌 처리는 새 영상 추가에만 사용할 수 있습니다.')
        if expected_planning_signature is not None and (not preserve_existing or not expected_planning_existing_guard):
            raise ValueError('동적 기획을 저장하려면 기존 영상과 검토를 함께 확인해야 합니다.')
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
                raise KeyError(project_id)
            reuse_evidence=expected_planning_signature is not None
            if discovery_validation:
                from . import discovery_state as discovery
                manifest, ownership = discovery.prepare_application(
                    self, connection, project_id, manifest, discovery_validation, editing_context)
                if manifest is None:
                    return ownership
                append = True
            if reuse_evidence:
                from .planning import dynamic_planning_input, dynamic_planning_existing_guard
                current=self.analysis_input(project_id,editing_context=editing_context)
                request,signature=dynamic_planning_input(current,planning_executable)
                if (signature!=expected_planning_signature or
                        dynamic_planning_existing_guard(current)!=expected_planning_existing_guard):
                    raise ValueError('동적 기획 중 후보·장면 또는 원본 근거가 변경되어 이전 영상과 검토를 보존합니다. 다시 기획하세요.')
                def stored_form(collection,item):
                    # Compare what would be stored: omitted fields take the same
                    # defaults the database applies, nothing else is relaxed.
                    if not isinstance(item,dict):return item
                    defaults=({'people':[],'relations':[]} if collection=='events' else
                              {'required_context':'','decision':'HOLD','decision_reason':'','user_feedback':''})
                    value={**defaults,**item}
                    if collection=='events' and value.get('evidence_basis') is None:value.pop('evidence_basis',None)
                    return value
                for collection,key in (('events','event_id'),('candidates','candidate_id')):
                    # A planner may select the existing evidence but cannot
                    # silently invent, replace or merge the user's records.
                    expected={str(item[key]):stored_form(collection,item) for item in request.get(collection,[])}
                    actual={str(item[key]):stored_form(collection,item) for item in manifest.get(collection,[])}
                    if len(actual)!=len(manifest.get(collection,[])) or actual!=expected:
                        raise ValueError('동적 기획의 사건·후보가 요청한 기존 근거와 달라 새 영상을 저장하지 않았습니다.')
            marker = None
            if application_id is not None and not discovery_validation:
                if (not isinstance(application_id,str) or len(application_id)!=64
                        or any(ch not in '0123456789abcdef' for ch in application_id)):
                    raise ValueError('기획 적용 식별자가 올바르지 않습니다.')
                marker=application_id
                saved=connection.execute('SELECT details_json FROM analysis_applications WHERE project_id=? AND application_id=?',
                                         (project_id,marker)).fetchone()
                if saved:
                    try:prior=json.loads(saved['details_json'])
                    except (ValueError,TypeError):prior={}
                    if (not isinstance(prior,dict) or prior.get('mode') not in ('initial','appended')
                            or not isinstance(prior.get('episode_ids'),list)
                            or any(not isinstance(value,str) for value in prior['episode_ids'])):
                        return {'applied':False,'mode':'legacy_uncertain','episode_ids':[]}
                    self._log(connection,project_id,'PLANNING',
                        '이미 적용한 기획을 다시 적용하지 않았습니다. 기존 영상과 검토를 보존합니다.')
                    return {'applied':False,'mode':'already_applied','original_mode':prior.get('mode'),
                            'episode_ids':prior.get('episode_ids',[])}
            collections=(('events','events','event_id'),('candidates','content_candidates','candidate_id'),
                         ('episodes','episodes','episode_id'))
            current={name:{str(row[0]) for row in connection.execute(
                f'SELECT {key} FROM {table} WHERE project_id=?',(project_id,))}
                for name,table,key in collections} if preserve_existing else {}
            incoming={name:{str(item[key]) for item in manifest.get(name,[])}
                      for name,_table,key in collections} if preserve_existing else {}
            legacy_present=(legacy_reuse and any(incoming.values()) and
                            all(ids <= current[name] for name,ids in incoming.items())) if preserve_existing else False
            if legacy_present:
                # Old versions did not record atomic application markers; IDs
                # alone cannot prove the stored edit is this exact result.
                return {'applied':False,'mode':'legacy_uncertain','episode_ids':[]}
            appending=bool(preserve_existing and any(current.values()))
            if appending and not discovery_validation:
                manifest=_remap_composed_evidence_conflicts(connection,manifest,include_episodes=True,
                                                            preserve_evidence=reuse_evidence)
                append=True
            if remap_composed_conflicts:
                manifest = _remap_composed_evidence_conflicts(connection, manifest)
            events = manifest.get("events", [])
            candidates = manifest.get("candidates", [])
            episodes = manifest.get("episodes", [])
            if not append:
                if connection.execute(
                    """SELECT 1 FROM upload_jobs u JOIN episodes e ON e.episode_id=u.episode_id
                    WHERE e.project_id=? AND u.status='UPLOADING' LIMIT 1""", (project_id,),
                ).fetchone():
                    raise ValueError('이 프로젝트의 영상은 업로드 중입니다. 업로드를 취소하거나 완료한 뒤 재분석하세요.')
                connection.execute("DELETE FROM events WHERE project_id=?", (project_id,))
                connection.execute("DELETE FROM content_candidates WHERE project_id=?", (project_id,))
                connection.execute("DELETE FROM episodes WHERE project_id=?", (project_id,))
                if not preserve_existing:
                    connection.execute('DELETE FROM analysis_applications WHERE project_id=?',(project_id,))
                    connection.execute('DELETE FROM pacing_applications WHERE project_id=?',(project_id,))
            for event in ([] if reuse_evidence else events):
                event_id = event.get("event_id") or str(uuid.uuid4())
                connection.execute(
                    """INSERT INTO events(event_id,project_id,summary,people_json,relations_json,evidence_basis)
                       VALUES(?,?,?,?,?,?)""",
                    (event_id, project_id, event["summary"], json.dumps(event.get("people", []), ensure_ascii=False),
                     json.dumps(event.get("relations", []), ensure_ascii=False), event.get('evidence_basis')),
                )
                for mention in event.get("mentions", []):
                    connection.execute(
                        "INSERT INTO event_mentions(event_id,source_start_sec,source_end_sec,role) VALUES(?,?,?,?)",
                        (event_id, mention["start_sec"], mention["end_sec"], mention["role"]),
                    )
            for candidate in ([] if reuse_evidence else candidates):
                connection.execute(
                    """INSERT INTO content_candidates
                    (candidate_id,project_id,core_summary,related_event_ids_json,required_context,
                     independence_score,decision,decision_reason) VALUES(?,?,?,?,?,?,?,?)""",
                    (candidate.get("candidate_id") or str(uuid.uuid4()), project_id, candidate["summary"],
                     json.dumps(candidate.get("event_ids", [])), candidate.get("required_context", ""),
                     candidate["independence_score"], candidate.get("decision", "HOLD"), candidate.get("decision_reason", "")),
                )
            cut_count = 0
            for episode in episodes:
                episode_id = episode.get("episode_id") or str(uuid.uuid4())
                metadata = _retained_sound_grounding(episode.get('metadata', {}), episode.get('timeline', []),
                                                     episode.get('candidate_ids', []))
                connection.execute(
                    """INSERT INTO episodes
                    (episode_id,project_id,candidate_ids_json,planned_structure_json,target_type,
                     planned_duration_sec,render_status,review_status,metadata_json)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (episode_id, project_id, json.dumps(episode.get("candidate_ids", [])),
                     json.dumps(episode.get("structure", {}), ensure_ascii=False), episode.get("target_type"),
                     episode.get("planned_duration_sec"), "PENDING", "PENDING", json.dumps(metadata, ensure_ascii=False)),
                )
                for order, cut in enumerate(episode.get("timeline", []), 1):
                    connection.execute(
                        """INSERT INTO edit_timeline
                        (episode_id,sequence_order,source_start_sec,source_end_sec,speaker_tag,scene_role,
                         pacing_mode,visual_effect_json,subtitle_ref) VALUES(?,?,?,?,?,?,?,?,?)""",
                        (episode_id, order, cut["source_start_sec"], cut["source_end_sec"], cut.get("speaker_tag", "UNKNOWN"),
                         cut["scene_role"], cut["pacing_mode"], json.dumps(cut.get("visual_effect", {}), ensure_ascii=False), cut.get("subtitle_ref")),
                    )
                    cut_count += 1
            pending_candidates = any(item.get('decision', 'HOLD') != 'REJECT' for item in candidates)
            if appending:
                pending_candidates=bool(connection.execute(
                    "SELECT 1 FROM content_candidates WHERE project_id=? AND decision<>'REJECT' LIMIT 1",(project_id,)).fetchone())
                has_episodes=bool(connection.execute('SELECT 1 FROM episodes WHERE project_id=? LIMIT 1',(project_id,)).fetchone())
            else:has_episodes=bool(episodes)
            status = "PLANNING" if has_episodes else ("EVALUATING" if pending_candidates else "NO_CONTENT")
            connection.execute("UPDATE projects SET status=?,progress=?,updated_at=? WHERE project_id=?", (status, 68 if episodes else 100, now(), project_id))
            prefix='기존 영상과 검토를 보존하며 새 기획 추가' if appending else '분석 매니페스트 적용 완료'
            self._log(connection, project_id, status, f"{prefix} · 사건 {len(events)}, 후보 {len(candidates)}, 컷 {cut_count}")
            if record_planning_version:
                version=connection.execute('SELECT COALESCE(MAX(version_number),0)+1 FROM planning_versions WHERE project_id=?',
                                           (project_id,)).fetchone()[0]
                connection.execute('''INSERT INTO planning_versions(project_id,version_number,manifest_json,created_at)
                    VALUES(?,?,?,?)''',(project_id,version,json.dumps(manifest,ensure_ascii=False),now()))
            if marker:
                stamp=now()
                connection.execute('''INSERT INTO analysis_applications
                    (project_id,application_id,details_json,applied_at) VALUES(?,?,?,?)''',
                    (project_id,marker,json.dumps({'mode':'appended' if appending else 'initial',
                        'episode_ids':[str(item['episode_id']) for item in episodes]}),stamp))
            if discovery_validation:
                discovery.record_application(connection, project_id, ownership, now())
        if application_id is not None:
            return {'applied':True,'mode':'appended' if appending else 'initial',
                    'episode_ids':[str(item['episode_id']) for item in episodes]}
        return {"events": len(events), "candidates": len(candidates), "episodes": len(episodes), "cuts": cut_count}

    def list_candidates(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM content_candidates WHERE project_id=? ORDER BY independence_score DESC",
                (project_id,),
            ).fetchall()
        return [self._decode(dict(row), "related_event_ids_json") for row in rows]

    def list_events(self, project_id: str) -> list[dict[str, Any]]:
        """Expose exact source mentions without converting gaps into one scene."""
        self.get_project(project_id)
        with self.connect() as connection:
            rows=connection.execute('SELECT * FROM events WHERE project_id=? ORDER BY rowid',(project_id,)).fetchall()
            mentions=connection.execute('''SELECT m.event_id,m.source_start_sec AS start_sec,
                m.source_end_sec AS end_sec,m.role FROM event_mentions m JOIN events e USING(event_id)
                WHERE e.project_id=? ORDER BY m.source_start_sec,m.mention_id''',(project_id,)).fetchall()
        by_event={}
        for mention in mentions:
            item=dict(mention);identity=item.pop('event_id')
            by_event.setdefault(identity,[]).append(item)
        result=[]
        for row in rows:
            item=self._decode(self._decode(dict(row),'people_json'),'relations_json')
            item['mentions']=by_event.get(item['event_id'],[])
            result.append(item)
        return result

    def review_candidate(self, candidate_id: str, decision: str, feedback: str = "") -> dict[str, Any]:
        allowed = {"MAKE", "COMBINE", "HOLD", "REJECT"}
        if decision not in allowed:
            raise ValueError(f"decision must be one of {sorted(allowed)}")
        with self.connect() as connection:
            result = connection.execute(
                "UPDATE content_candidates SET decision=?,user_feedback=?,reviewed_at=? WHERE candidate_id=?",
                (decision, feedback, now(), candidate_id),
            )
            if not result.rowcount:
                raise KeyError(candidate_id)
            row = connection.execute("SELECT * FROM content_candidates WHERE candidate_id=?", (candidate_id,)).fetchone()
        return self._decode(dict(row), "related_event_ids_json")

    def _check_pending_episode_edit(self, connection, episode_id, expected_episode, expected_cuts):
        row=connection.execute('''SELECT e.*,p.file_path FROM episodes e
            JOIN projects p USING(project_id) WHERE e.episode_id=?''',(episode_id,)).fetchone()
        if row is None:
            raise ValueError('편집법 적용 중 영상이 삭제되어 기존 편집을 변경하지 않았습니다.')
        current=dict(row)
        if 'file_path' not in expected_episode:current.pop('file_path',None)
        for key in ('candidate_ids_json','planned_structure_json','metadata_json'):
            current=self._decode(current,key)
        rows=connection.execute('SELECT * FROM edit_timeline WHERE episode_id=? ORDER BY sequence_order',
                                (episode_id,)).fetchall()
        current_cuts=[self._decode(dict(row),'visual_effect_json') for row in rows]
        if current != expected_episode or current_cuts != expected_cuts:
            raise ValueError('편집법 적용 중 영상이나 검토 또는 컷이 변경되어 기존 편집을 보존합니다.')
        if (current.get('output_mp4_path') or current.get('render_status')=='COMPLETE'
                or current.get('review_status')!='PENDING'
                or 'previous_timeline' in current.get('metadata',{})
                or current.get('metadata',{}).get('previous_output_mp4_path')):
            raise ValueError('기존 영상이나 검토 이력이 있어 편집법 적용을 보류합니다.')

    def replace_episode_edit(self, episode_id, edited, *, expected_episode=None, expected_cuts=None):
        """Commit a validated single-candidate edit without replacing other episodes."""
        from .producer import validate_analysis_manifest
        existing = self.get_episode(episode_id)
        project = self.get_project(existing['project_id'])
        edited = {**edited, 'episode_id': episode_id, 'candidate_ids': []}
        validate_analysis_manifest({'episodes': [edited]}, float(project['duration_sec']))
        metadata = {**existing.get('metadata', {}), **edited.get('metadata', {}),
                    'previous_timeline': self.get_timeline(episode_id),
                    'previous_output_mp4_path': existing.get('output_mp4_path')}
        # Only a newly planned style can refer to the replacement cut indices.
        if 'style_edit_plan' not in (edited.get('metadata') or {}):
            metadata.pop('style_edit_plan', None)
            metadata.pop('style_name', None)
        # Applicability claims belong to this edit, never to the replaced timeline.
        if 'learning_effect_application' not in (edited.get('metadata') or {}):
            metadata.pop('learning_effect_application', None)
        # So do the records of pauses shortened and jump cuts added in the replaced cuts.
        for key in ('pause_tightening', 'cut_tempo', 'punch_in_tempo'):
            if key not in (edited.get('metadata') or {}):
                metadata.pop(key, None)
        # Mixed re-edits may echo the original episode metadata while moving its cuts.
        # Only a new assessment or an unchanged playback can carry that review forward.
        supplied_review = (edited.get('metadata') or {}).get('learned_dialogue_reuse_review')
        if supplied_review is None:
            metadata.pop('learned_dialogue_reuse_review', None)
        elif supplied_review == existing['metadata'].get('learned_dialogue_reuse_review'):
            def playback(timeline):
                return [(cut['source_start_sec'],cut['source_end_sec']) for cut in timeline
                        if cut.get('pacing_mode') != 'CUT']
            if playback(edited['timeline']) != playback(metadata['previous_timeline']):
                metadata.pop('learned_dialogue_reuse_review', None)
        # Observations belong to particular source times. A caller replacing the
        # timeline must explicitly provide the stills that survive the new edit.
        if 'visual_evidence' not in (edited.get('metadata') or {}):
            metadata.pop('visual_evidence', None)
        if 'sound_grounding' in (edited.get('metadata') or {}):
            metadata = _retained_sound_grounding(metadata, edited['timeline'], existing['candidate_ids'])
        else:
            metadata.pop('sound_grounding', None)
        # Evidence selected for an earlier speech cut cannot be claimed for a
        # newly planned cut unless this edit explicitly reviewed it again.
        if 'mixed_visual_support' not in (edited.get('metadata') or {}):
            metadata.pop('mixed_visual_support', None)
            metadata.pop('mixed_visual_support_review', None)
        if 'source_retrieval' not in (edited.get('metadata') or {}):
            previous_retrieval=metadata.pop('source_retrieval',None)
            if previous_retrieval is not None:
                metadata['previous_source_retrieval']=previous_retrieval
        if 'joint_candidate_selection' not in (edited.get('metadata') or {}):
            previous_selection=metadata.pop('joint_candidate_selection',None)
            if previous_selection is not None:
                metadata['previous_joint_candidate_selection']=previous_selection
        metadata.pop('basic_edit_rejection', None)
        with self.connect() as connection:
            if expected_episode is not None:
                connection.execute('BEGIN IMMEDIATE')
                self._check_pending_episode_edit(connection,episode_id,expected_episode,expected_cuts)
            self._invalidate_episode_uploads(connection, episode_id)
            connection.execute('DELETE FROM edit_timeline WHERE episode_id=?', (episode_id,))
            for order, cut in enumerate(edited['timeline'], 1):
                connection.execute('''INSERT INTO edit_timeline
                    (episode_id,sequence_order,source_start_sec,source_end_sec,speaker_tag,scene_role,
                     pacing_mode,visual_effect_json,subtitle_ref) VALUES(?,?,?,?,?,?,?,?,?)''',
                    (episode_id, order, cut['source_start_sec'], cut['source_end_sec'],
                     cut.get('speaker_tag', 'UNKNOWN'), cut['scene_role'], cut['pacing_mode'],
                     json.dumps(cut.get('visual_effect', {})), cut.get('subtitle_ref')))
            connection.execute('''UPDATE episodes SET planned_duration_sec=?,metadata_json=?,
                render_status='PENDING',review_status='PENDING',output_mp4_path=NULL WHERE episode_id=?''',
                (edited['planned_duration_sec'], json.dumps(metadata, ensure_ascii=False), episode_id))

    def replace_pending_episode_effects(self, episode_id, expected, original_cuts, edited):
        """Replace only effects if the unrendered episode is still exactly unchanged."""
        updated=edited.get('timeline')
        details=edited.get('metadata') or {}
        if not isinstance(updated,list) or len(updated)!=len(original_cuts) or not isinstance(details,dict):
            raise ValueError('효과 재기획 결과가 올바르지 않습니다. 기존 편집을 보존합니다.')
        for old,new in zip(original_cuts,updated):
            if not isinstance(new,dict) or {k:v for k,v in old.items() if k!='visual_effect'} != {
                    k:v for k,v in new.items() if k!='visual_effect'}:
                raise ValueError('효과 재기획 중 컷이 바뀌어 기존 편집을 보존합니다.')
            effect=new.get('visual_effect') or {}
            from .visual_effects import VisualEffectError, validate_visual_effect
            try:
                if not isinstance(effect,dict) or validate_visual_effect(effect)!=effect:
                    raise VisualEffectError('정규화되지 않은 효과')
            except VisualEffectError as error:
                raise ValueError('효과 재기획의 화면 효과 설정이 올바르지 않습니다.') from error
            if old.get('pacing_mode')=='CUT' and effect!=(old.get('visual_effect') or {}):
                raise ValueError('제외된 컷의 기존 효과를 보존합니다.')
        keys=('style_edit_plan','style_name','learning_effect_application',
              'editing_style_signature','style_effect_timeline_signature')
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT * FROM episodes WHERE episode_id=?',(episode_id,)).fetchone()
            if not row:raise ValueError('영상이 삭제되어 효과를 적용하지 않았습니다.')
            current=self._decode(dict(row),'metadata_json')
            for key in ('project_id','metadata','render_status','review_status','output_mp4_path'):
                if current.get(key)!=expected.get(key):
                    raise ValueError('효과 재기획 중 영상이나 검토가 변경되어 기존 편집을 보존합니다.')
            if current.get('output_mp4_path') or current.get('render_status')=='COMPLETE' or current.get('review_status')!='PENDING':
                raise ValueError('기존 영상이나 검토가 있어 효과 재기획을 보류합니다.')
            rows=connection.execute('SELECT * FROM edit_timeline WHERE episode_id=? ORDER BY sequence_order',
                                    (episode_id,)).fetchall()
            if [self._decode(dict(row),'visual_effect_json') for row in rows]!=original_cuts:
                raise ValueError('효과 재기획 중 컷이 변경되어 기존 편집을 보존합니다.')
            metadata=dict(current['metadata'])
            for key in keys:
                if key in details:metadata[key]=details[key]
                else:metadata.pop(key,None)
            metadata['style_effect_plan_pending_render']=True
            for cut in updated:
                connection.execute('UPDATE edit_timeline SET visual_effect_json=? WHERE cut_id=? AND episode_id=?',
                    (json.dumps(cut.get('visual_effect') or {},ensure_ascii=False,allow_nan=False),cut['cut_id'],episode_id))
            connection.execute('UPDATE episodes SET metadata_json=? WHERE episode_id=?',
                               (json.dumps(metadata,ensure_ascii=False,allow_nan=False),episode_id))

    def reject_episode_edit(self, episode_id, reason, *, expected_episode=None, expected_cuts=None):
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if expected_episode is not None:
                self._check_pending_episode_edit(connection,episode_id,expected_episode,expected_cuts)
            row = connection.execute('SELECT metadata_json,output_mp4_path FROM episodes WHERE episode_id=?',
                                     (episode_id,)).fetchone()
            if row is None:
                raise KeyError(episode_id)
            metadata = {**json.loads(row['metadata_json']), 'basic_edit_rejection': reason,
                        'previous_output_mp4_path': row['output_mp4_path']}
            self._invalidate_episode_uploads(connection, episode_id)
            connection.execute('''UPDATE episodes SET metadata_json=?,render_status='PENDING',
                review_status='PENDING',output_mp4_path=NULL WHERE episode_id=?''',
                (json.dumps(metadata, ensure_ascii=False), episode_id))

    def get_timeline(self, episode_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM edit_timeline WHERE episode_id=? ORDER BY sequence_order", (episode_id,)
            ).fetchall()
        return [self._decode(dict(row), "visual_effect_json") for row in rows]

    def create_episode_version(self, episode_id, request_id, style_id, output_directory):
        """Create one independent edit draft; retrying the same request is idempotent."""
        from .editing_styles import selected_style
        try:
            request_id=str(uuid.UUID(request_id))
        except (ValueError,TypeError,AttributeError) as error:
            raise ValueError('새 버전 요청 식별자가 올바르지 않습니다.') from error
        if style_id is not None and (not isinstance(style_id,str) or not style_id):
            raise ValueError('편집법을 다시 선택하세요.')
        if not isinstance(output_directory,str) or not output_directory:
            raise ValueError('새 영상 저장 폴더를 선택하세요.')
        version_id=str(uuid.uuid5(uuid.NAMESPACE_URL,'aicut-episode-version:'+request_id))
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            prior=connection.execute('SELECT metadata_json FROM episodes WHERE episode_id=?',(version_id,)).fetchone()
            if prior:
                marker=json.loads(prior['metadata_json']).get('version_origin') or {}
                if (marker.get('source_episode_id')!=episode_id or marker.get('request_id')!=request_id
                        or marker.get('style_id')!=style_id or marker.get('output_directory')!=output_directory):
                    raise ValueError('이미 사용한 새 버전 요청입니다. 선택한 영상과 설정을 확인하세요.')
                return {'episode_id':version_id,'created':False}
            source=connection.execute('SELECT * FROM episodes WHERE episode_id=?',(episode_id,)).fetchone()
            if not source:raise ValueError('원본 편집 영상을 찾을 수 없습니다.')
            cuts=connection.execute('SELECT * FROM edit_timeline WHERE episode_id=? ORDER BY sequence_order',
                                    (episode_id,)).fetchall()
            if not cuts or not any(cut['pacing_mode']!='CUT' for cut in cuts):
                raise ValueError('새 버전으로 만들 활성 편집 구간이 없습니다.')
            project_id=source['project_id']
            style=selected_style(self,project_id,connection=connection,options={'editing_style_id':style_id})
            examples=self.reviewed_editing_examples(style,connection=connection)
            original=json.loads(source['metadata_json'])
            evidence_keys=('title','composition_mode','required_context','chapter_plan','analysis_modality',
                'editorial_review','visual_evidence','mixed_visual_insertions','mixed_timeline',
                'mixed_visual_support','mixed_visual_support_review','mixed_visual_review',
                'mixed_visual_boundary_evidence','mixed_sequence_review','mixed_style_reapply',
                'source_retrieval','topic_comparison_scope','production_knowledge','sound_grounding',
                'learned_dialogue_reuse_review')
            metadata={key:original[key] for key in evidence_keys if key in original}
            metadata = _retained_sound_grounding(metadata, cuts, json.loads(source['candidate_ids_json']))
            # These are source evidence only; old effect, subtitle, packaging,
            # upload and human-approval claims are never copied as results.
            metadata['version_origin']={'source_episode_id':episode_id,'request_id':request_id,
                'style_id':style_id,'output_directory':output_directory,'style':style,'examples':examples}
            connection.execute('''INSERT INTO episodes
                (episode_id,project_id,candidate_ids_json,planned_structure_json,target_type,planned_duration_sec,
                 output_mp4_path,thumbnail_path,render_status,review_status,metadata_json)
                VALUES(?,?,?,?,?,?,NULL,NULL,'PENDING','PENDING',?)''',
                (version_id,project_id,source['candidate_ids_json'],source['planned_structure_json'],
                 source['target_type'],source['planned_duration_sec'],json.dumps(metadata,ensure_ascii=False,allow_nan=False)))
            for cut in cuts:
                connection.execute('''INSERT INTO edit_timeline
                    (episode_id,sequence_order,source_start_sec,source_end_sec,speaker_tag,scene_role,pacing_mode,
                     pacing_reason,visual_effect_json,subtitle_ref) VALUES(?,?,?,?,?,?,?,?,'{}',NULL)''',
                    (version_id,cut['sequence_order'],cut['source_start_sec'],cut['source_end_sec'],
                     cut['speaker_tag'],cut['scene_role'],cut['pacing_mode'],cut['pacing_reason']))
            self._log(connection,project_id,'PLANNING','기존 영상과 검토를 보존하고 새 편집 버전을 만들었습니다.')
        return {'episode_id':version_id,'created':True}

    def get_episode(self, episode_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT e.*,p.file_path FROM episodes e JOIN projects p USING(project_id)
                WHERE e.episode_id=?""", (episode_id,),
            ).fetchone()
        if not row:
            raise KeyError(episode_id)
        value = dict(row)
        for key in ("candidate_ids_json", "planned_structure_json", "metadata_json"):
            value = self._decode(value, key)
        return value

    def list_episodes(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM episodes WHERE project_id=? ORDER BY rowid", (project_id,),
            ).fetchall()
        result = []
        for row in rows:
            value = dict(row)
            for key in ("candidate_ids_json", "planned_structure_json", "metadata_json"):
                value = self._decode(value, key)
            result.append(value)
        return result

    def set_render_status(self, episode_id: str, status: str, output_path: str | None = None) -> None:
        with self.connect() as connection:
            if status in ('RUNNING','RENDERING'):
                self._invalidate_episode_uploads(connection, episode_id)
                connection.execute("UPDATE episodes SET review_status='PENDING' WHERE episode_id=?", (episode_id,))
            result = connection.execute(
                "UPDATE episodes SET render_status=?,output_mp4_path=COALESCE(?,output_mp4_path) WHERE episode_id=?",
                (status, output_path, episode_id),
            )
            if not result.rowcount:
                raise KeyError(episode_id)

    def complete_episode_render(self, episode_id, output_path, render_metadata, caption_rows=(), *,
                                style_plan_applied=True, edit_clock=None):
        """Commit the output and its own review evidence together."""
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            episode = connection.execute('SELECT metadata_json FROM episodes WHERE episode_id=?', (episode_id,)).fetchone()
            if episode is None:
                raise KeyError(episode_id)
            metadata = json.loads(episode['metadata_json'])
            for key in ('subtitle_learning_application', 'editor_subtitle_cues', 'subtitle_source',
                        'subtitle_review_count', 'subtitle_review_required', 'motion_repaired_frames', 'motion_review_required'):
                metadata.pop(key, None)
            if style_plan_applied:
                metadata.pop('style_effect_plan_pending_render', None)
            elif any((metadata.get('style_edit_plan') or {}).get(key)
                     for key in ('music_cues', 'sound_effect_cues', 'transitions', 'monochrome_cuts', 'cross_transitions',
                                 'subtitle_emphasis', 'screen_captions')):
                metadata['style_effect_plan_pending_render'] = True
            metadata.update({key:value for key,value in render_metadata.items() if key not in _PRODUCER_EVIDENCE_KEYS})
            connection.execute('DELETE FROM rendered_edit_clocks WHERE episode_id=?', (episode_id,))
            if edit_clock is not None:
                stat = Path(output_path).stat()
                if edit_clock.get('file_identity') != {'size_bytes':stat.st_size,'modified_ns':stat.st_mtime_ns}:
                    raise ValueError('저장된 파일이 변경되어 영상의 컷 시간표를 연결하지 못했습니다.')
                edit_clock = {**edit_clock, 'planning_version':self._episode_planning_version(connection,episode_id)}
                connection.execute('INSERT INTO rendered_edit_clocks VALUES(?,?,?,?,?)',
                    (episode_id, output_path, stat.st_size, stat.st_mtime_ns, json.dumps(edit_clock, allow_nan=False)))
            connection.execute('DELETE FROM rendered_caption_decisions WHERE episode_id=?', (episode_id,))
            if caption_rows:
                metadata['subtitle_learning_application'] = {
                    **metadata['subtitle_learning_application'], 'review_id': uuid.uuid4().hex}
                connection.executemany('INSERT INTO rendered_caption_decisions VALUES(?,?,?)', (
                    (episode_id, index, json.dumps(row, ensure_ascii=False, allow_nan=False))
                    for index, row in enumerate(caption_rows)))
            connection.execute("""UPDATE episodes SET output_mp4_path=?,render_status='COMPLETE',metadata_json=?
                                  WHERE episode_id=?""",
                               (output_path, json.dumps(metadata, ensure_ascii=False, allow_nan=False), episode_id))

    def caption_review_page(self, episode_id, review_id, offset=0, limit=20):
        if type(offset) is not int or not 0 <= offset < 2**63 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('자막 목록의 페이지 범위를 확인해 주세요.')
        with self.connect() as connection:
            connection.execute('BEGIN')
            episode = connection.execute('SELECT render_status,metadata_json FROM episodes WHERE episode_id=?',
                                         (episode_id,)).fetchone()
            if episode is None:
                raise KeyError(episode_id)
            application = json.loads(episode['metadata_json']).get('subtitle_learning_application') or {}
            if not review_id or episode['render_status'] != 'COMPLETE' or application.get('review_id') != review_id:
                raise ValueError('현재 저장된 영상의 자막 기록이 바뀌었습니다. 영상 목록을 다시 열어 주세요.')
            rows = connection.execute("""SELECT decision_json FROM rendered_caption_decisions
                WHERE episode_id=? AND ordinal>=? ORDER BY ordinal LIMIT ?""", (episode_id, offset, limit + 1)).fetchall()
        return {'items': [json.loads(row[0]) for row in rows[:limit]], 'offset': offset,
                'previous_offset': max(0, offset - limit) if offset else None,
                'next_offset': offset + limit if len(rows) > limit else None, 'total': application['phrase_count']}

    @staticmethod
    def _invalidate_episode_uploads(connection, episode_id):
        # Serialize with claiming an upload; a re-render must not race a sender.
        if not connection.in_transaction:
            connection.execute('BEGIN IMMEDIATE')
        if connection.execute("SELECT 1 FROM upload_jobs WHERE episode_id=? AND status='UPLOADING'", (episode_id,)).fetchone():
            raise ValueError('이 영상은 업로드 중입니다. 업로드를 취소하거나 완료한 뒤 변경하세요.')
        connection.execute("""UPDATE upload_jobs SET status='FAILED',upload_session_url=NULL,uploaded_bytes=0,
            retry_at=NULL,error_message=?,updated_at=? WHERE episode_id=? AND status IN ('QUEUED','RETRY_QUEUED')""",
            ('영상이나 검수 상태가 변경됐습니다. 완성본 검수 후 업로드를 새로 요청하세요.', now(), episode_id))

    def review_episode(self, episode_id: str, approved: bool) -> dict[str, Any]:
        if type(approved) is not bool:
            raise ValueError('검수 결과는 승인 또는 수정 요청으로 명확히 선택하세요.')
        status = "APPROVED" if approved else "CHANGES_REQUESTED"
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if approved:
                current = connection.execute('SELECT render_status FROM episodes WHERE episode_id=?', (episode_id,)).fetchone()
                if current and current['render_status'] in ('RUNNING','RENDERING'):
                    raise ValueError('영상 저장이 끝난 뒤 완성본을 확인하고 승인해 주세요.')
            else:
                self._invalidate_episode_uploads(connection, episode_id)
            result = connection.execute("UPDATE episodes SET review_status=? WHERE episode_id=?", (status, episode_id))
            if not result.rowcount:
                raise KeyError(episode_id)
            row = connection.execute("SELECT * FROM episodes WHERE episode_id=?", (episode_id,)).fetchone()
        return self._decode(self._decode(self._decode(dict(row), "candidate_ids_json"), "planned_structure_json"), "metadata_json")

    def update_episode_metadata(self, episode_id: str, metadata: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT metadata_json FROM episodes WHERE episode_id=?',(episode_id,)).fetchone()
            if not row:raise KeyError(episode_id)
            previous=json.loads(row['metadata_json'])
            # Title/description updates can arrive with an old episode snapshot.
            metadata = {k:v for k,v in metadata.items() if k not in _PRODUCER_EVIDENCE_KEYS}
            metadata.update({key:previous[key] for key in _PRODUCER_EVIDENCE_KEYS if key in previous})
            if isinstance(previous,dict) and 'previous_timeline' in previous:
                # Packaging payloads may contain only title/description. Never
                # erase the fact that this episode was re-edited afterward.
                metadata={**metadata,'previous_timeline':previous['previous_timeline']}
            result = connection.execute(
                "UPDATE episodes SET metadata_json=? WHERE episode_id=?",
                (json.dumps(metadata, ensure_ascii=False), episode_id),
            )
            if not result.rowcount:
                raise KeyError(episode_id)

    def set_episode_package(
        self, episode_id: str, metadata: dict[str, Any], thumbnail_path: str | None = None,
    ) -> None:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT metadata_json FROM episodes WHERE episode_id=?',(episode_id,)).fetchone()
            if not row:raise KeyError(episode_id)
            existing=json.loads(row['metadata_json'])
            if not isinstance(existing,dict) or not isinstance(metadata,dict):
                raise ValueError('영상과 패키징 메타데이터는 객체여야 합니다.')
            metadata={**existing,**{key:value for key,value in metadata.items() if key not in _PRODUCER_EVIDENCE_KEYS}}
            if 'previous_timeline' in existing:metadata['previous_timeline']=existing['previous_timeline']
            result = connection.execute(
                """UPDATE episodes SET metadata_json=?,thumbnail_path=COALESCE(?,thumbnail_path)
                WHERE episode_id=?""",
                (json.dumps(metadata, ensure_ascii=False), thumbnail_path, episode_id),
            )
            if not result.rowcount:
                raise KeyError(episode_id)

    def save_activity(self, project_id: str, measurement: dict[str, Any],
                      source_identity: dict[str, Any] | None = None) -> None:
        """Store measured activity leads for a project, replacing earlier ones."""
        with self.connect() as connection:
            connection.execute(
                'INSERT INTO activity_measurements(project_id,version,source_identity_json,leads_json,summary_json,created_at) '
                'VALUES(?,?,?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET version=excluded.version,'
                'source_identity_json=excluded.source_identity_json,leads_json=excluded.leads_json,'
                'summary_json=excluded.summary_json,created_at=excluded.created_at',
                (project_id, measurement['version'], json.dumps(source_identity or {}, ensure_ascii=False),
                 json.dumps(measurement['leads'], ensure_ascii=False),
                 json.dumps(measurement.get('summary', {}), ensure_ascii=False), now()))

    def save_content_type(self, project_id: str, content: dict[str, Any]) -> None:
        with self.connect() as connection:
            connection.execute(
                'INSERT INTO project_content_types(project_id,content_json,updated_at) VALUES(?,?,?) '
                'ON CONFLICT(project_id) DO UPDATE SET content_json=excluded.content_json,updated_at=excluded.updated_at',
                (project_id, json.dumps(content, ensure_ascii=False), now()))

    def content_type(self, project_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT content_json FROM project_content_types WHERE project_id=?',
                                     (project_id,)).fetchone()
        return json.loads(row['content_json']) if row else None

    @staticmethod
    def _category_row(row) -> dict[str, Any]:
        return {'category_id': row['category_id'], 'name': row['name'], 'description': row['description'],
                'rules': json.loads(row['rules_json']), 'builtin': bool(row['builtin'])}

    def content_categories(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute('SELECT * FROM content_categories ORDER BY position, rowid').fetchall()
        return [self._category_row(row) for row in rows]

    def content_category(self, category_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM content_categories WHERE category_id=?', (category_id,)).fetchone()
        return self._category_row(row) if row else None

    def create_content_category(self, value: dict[str, Any]) -> dict[str, Any]:
        from .content_types import ContentTypeError, new_category_id, validate_category
        checked = validate_category(value)
        category_id = new_category_id()
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute('SELECT 1 FROM content_categories WHERE name=?', (checked['name'],)).fetchone():
                raise ContentTypeError('같은 이름의 카테고리가 있습니다.')
            position = connection.execute('SELECT COALESCE(MAX(position),0)+1 FROM content_categories').fetchone()[0]
            _add_category(connection, category_id, checked, builtin=False, position=position)
        return self.content_category(category_id)

    def update_content_category(self, category_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Edit name, description or minimal rules. A new name follows into that category's learned styles."""
        from .content_types import ContentTypeError, same_name, validate_category
        from .editing_styles import export_style_library, validate_style
        if not isinstance(changes, dict) or set(changes) - {'name', 'description', 'rules'}:
            raise ContentTypeError('지원하지 않는 카테고리 수정 항목입니다.')
        renamed = 0
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('SELECT * FROM content_categories WHERE category_id=?', (category_id,)).fetchone()
            if row is None:
                raise ContentTypeError('카테고리를 찾을 수 없습니다.')
            previous = self._category_row(row)
            checked = validate_category({**previous, **changes})
            if connection.execute('SELECT 1 FROM content_categories WHERE name=? AND category_id<>?',
                                  (checked['name'], category_id)).fetchone():
                raise ContentTypeError('같은 이름의 카테고리가 있습니다.')
            if checked['name'] != previous['name']:
                for style_id, profile in connection.execute('SELECT style_id, profile_json FROM editing_styles').fetchall():
                    style = json.loads(profile)
                    if same_name(style.get('category'), previous['name']):
                        style = validate_style({**style, 'category': checked['name']})
                        connection.execute('UPDATE editing_styles SET profile_json=? WHERE style_id=?',
                                           (json.dumps(style, ensure_ascii=False, allow_nan=False), style_id))
                        renamed += 1
            connection.execute(
                'UPDATE content_categories SET name=?,description=?,rules_json=?,updated_at=? WHERE category_id=?',
                (checked['name'], checked['description'], json.dumps(checked['rules'], ensure_ascii=False), now(),
                 category_id))
        if renamed:
            export_style_library(self)
        return {'category': self.content_category(category_id), 'renamed_styles': renamed}

    def delete_content_category(self, category_id: str) -> dict[str, Any]:
        """Remove a category no learned style uses; projects that chose it go back to the estimate."""
        from .content_types import FALLBACK_ID, ContentTypeError, same_name
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute('SELECT * FROM content_categories WHERE category_id=?', (category_id,)).fetchone()
            if row is None:
                raise ContentTypeError('카테고리를 찾을 수 없습니다.')
            if category_id == FALLBACK_ID:
                raise ContentTypeError(f"'{row['name']}' 카테고리는 다른 카테고리에 맞지 않는 영상에 쓰므로 지울 수 없습니다.")
            styles = [style.get('name') for style in (json.loads(profile) for (profile,) in
                      connection.execute('SELECT profile_json FROM editing_styles').fetchall())
                      if same_name(style.get('category'), row['name'])]
            if styles:
                raise ContentTypeError(f"이 카테고리로 학습한 편집법이 {len(styles)}개 있습니다({', '.join(map(str, styles[:3]))}). "
                                       '편집법의 카테고리를 바꾼 뒤 지우세요.')
            reset = 0
            for project_id, options_json in connection.execute(
                    'SELECT project_id, options_json FROM project_run_options').fetchall():
                options = json.loads(options_json)
                if options.get('content_type') == category_id:
                    options['content_type'] = 'auto'
                    connection.execute('UPDATE project_run_options SET options_json=? WHERE project_id=?',
                                       (json.dumps(options), project_id))
                    reset += 1
            connection.execute('DELETE FROM content_categories WHERE category_id=?', (category_id,))
        return {'deleted': True, 'category_id': category_id, 'reset_projects': reset}

    def restore_builtin_categories(self) -> dict[str, Any]:
        """Put back built-in categories that were removed (a name now used by another category is skipped)."""
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            before = connection.execute('SELECT COUNT(*) FROM content_categories').fetchone()[0]
            _seed_content_categories(connection)
            added = connection.execute('SELECT COUNT(*) FROM content_categories').fetchone()[0] - before
        return {'added': added}

    def clear_activity(self, project_id: str) -> None:
        with self.connect() as connection:
            connection.execute('DELETE FROM activity_measurements WHERE project_id=?', (project_id,))

    def activity_leads(self, project_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            row = connection.execute('SELECT leads_json FROM activity_measurements WHERE project_id=?',
                                     (project_id,)).fetchone()
        return json.loads(row['leads_json']) if row else []

    def activity_spans(self, project_id: str) -> dict[str, list] | None:
        """Every measured burst ([start, end, peak]), audible stretch and fine sound stretch ([start, end]);
        None when activity was not measured (or was measured before these were all kept)."""
        with self.connect() as connection:
            row = connection.execute('SELECT summary_json FROM activity_measurements WHERE project_id=?',
                                     (project_id,)).fetchone()
        summary = json.loads(row['summary_json'] or '{}') if row else {}
        bursts, audible, sound = summary.get('busy_spans'), summary.get('audible_spans'), summary.get('sound_spans')
        if not all(isinstance(value, list) for value in (bursts, audible, sound)):
            return None
        return {'bursts': bursts, 'audible': audible, 'sound': sound}

    def set_episode_thumbnail(self, episode_id: str, thumbnail_path: str) -> None:
        """The thumbnail the user chose for this video (used when uploading it)."""
        with self.connect() as connection:
            result = connection.execute('UPDATE episodes SET thumbnail_path=? WHERE episode_id=?',
                                        (thumbnail_path, episode_id))
            if not result.rowcount:
                raise KeyError(episode_id)

    def queue_upload(self, episode_id: str, privacy_status: str = "PRIVATE") -> dict[str, Any]:
        if privacy_status not in {"PRIVATE", "UNLISTED"}:
            raise ValueError("검수 게이트에서는 PRIVATE 또는 UNLISTED 업로드만 허용됩니다.")
        upload_id = str(uuid.uuid4())
        timestamp = now()
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            episode = connection.execute(
                "SELECT review_status,render_status,output_mp4_path FROM episodes WHERE episode_id=?", (episode_id,)
            ).fetchone()
            if not episode:
                raise KeyError(episode_id)
            if episode["review_status"] != "APPROVED":
                raise ValueError("사람 검수를 승인한 에피소드만 업로드할 수 있습니다.")
            if episode["render_status"] != "COMPLETE" or not episode["output_mp4_path"]:
                raise ValueError("렌더링이 완료된 에피소드만 업로드할 수 있습니다.")
            connection.execute(
                """INSERT INTO upload_jobs
                (upload_id,episode_id,privacy_status,status,created_at,updated_at)
                VALUES(?,?,?,?,?,?)""",
                (upload_id, episode_id, privacy_status, "QUEUED", timestamp, timestamp),
            )
            timing = connection.execute('SELECT * FROM rendered_edit_clocks WHERE episode_id=? AND output_path=?',
                                        (episode_id, episode['output_mp4_path'])).fetchone()
            if timing:
                try:
                    stat = Path(timing['output_path']).stat()
                except OSError as error:
                    raise ValueError('검수한 완성 영상 파일을 열 수 없습니다. 파일 위치를 확인해 주세요.') from error
                if (stat.st_size,stat.st_mtime_ns) != (timing['size_bytes'],timing['modified_ns']):
                    raise ValueError('검수한 영상 파일이 바뀌었습니다. 다시 저장하고 확인해 주세요.')
                connection.execute('INSERT INTO uploaded_edit_clocks VALUES(?,?)', (upload_id, timing['clock_json']))
            row = connection.execute("SELECT * FROM upload_jobs WHERE upload_id=?", (upload_id,)).fetchone()
        return dict(row)

    def approved_output_for_upload(self, episode_id: str) -> str:
        """Return the reviewed MP4 only while it is still the file a person approved."""
        with self.connect() as connection:
            episode = connection.execute(
                "SELECT review_status,render_status,output_mp4_path FROM episodes WHERE episode_id=?", (episode_id,)
            ).fetchone()
            if not episode:
                raise KeyError(episode_id)
            if episode["review_status"] != "APPROVED":
                raise ValueError("사람 검수를 승인한 에피소드만 업로드할 수 있습니다.")
            if episode["render_status"] != "COMPLETE" or not episode["output_mp4_path"]:
                raise ValueError("렌더링이 완료된 에피소드만 업로드할 수 있습니다.")
            timing = connection.execute('SELECT * FROM rendered_edit_clocks WHERE episode_id=? AND output_path=?',
                                        (episode_id, episode['output_mp4_path'])).fetchone()
        path = Path(episode["output_mp4_path"])
        try:
            stat = path.stat()
        except OSError as error:
            raise ValueError('검수한 완성 영상 파일을 열 수 없습니다. 파일 위치를 확인해 주세요.') from error
        if timing and (stat.st_size, stat.st_mtime_ns) != (timing['size_bytes'], timing['modified_ns']):
            raise ValueError('검수한 영상 파일이 바뀌었습니다. 다시 저장하고 확인해 주세요.')
        return str(path)

    def create_social_upload(self, episode_id, platform, target_id, caption, publish):
        path = self.approved_output_for_upload(episode_id)
        job_id, timestamp = str(uuid.uuid4()), now()
        with self.connect() as connection:
            connection.execute("""INSERT INTO social_upload_jobs
                (job_id,episode_id,platform,target_id,caption,publish,status,output_path,created_at,updated_at)
                VALUES(?,?,?,?,?,?,'QUEUED',?,?,?)""",
                (job_id, episode_id, platform, target_id, caption, int(bool(publish)), path, timestamp, timestamp))
        return self.get_social_upload(job_id)

    def get_social_upload(self, job_id):
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM social_upload_jobs WHERE job_id=?', (job_id,)).fetchone()
        if not row:
            raise KeyError(job_id)
        return {**dict(row), 'publish': bool(row['publish'])}

    def list_social_uploads(self):
        with self.connect() as connection:
            rows = connection.execute('SELECT * FROM social_upload_jobs ORDER BY created_at DESC').fetchall()
        return [{**dict(row), 'publish': bool(row['publish'])} for row in rows]

    def update_social_upload(self, job_id, **values):
        allowed = {'status', 'uploaded_bytes', 'total_bytes', 'remote_id', 'remote_status', 'error'}
        if not values or set(values) - allowed:
            raise ValueError('업로드 상태 변경 항목이 올바르지 않습니다.')
        assignments = ','.join(f'{key}=?' for key in values)
        with self.connect() as connection:
            result = connection.execute(f'UPDATE social_upload_jobs SET {assignments},updated_at=? WHERE job_id=?',
                                        (*values.values(), now(), job_id))
            if not result.rowcount:
                raise KeyError(job_id)

    def recover_social_uploads(self):
        """A process that stopped mid-upload leaves no resumable session; mark it for retry."""
        with self.connect() as connection:
            connection.execute("""UPDATE social_upload_jobs SET status='FAILED',
                error='앱이 업로드 도중 종료되었습니다. 플랫폼에서 게시 여부를 확인한 뒤 다시 시도하세요.',updated_at=?
                WHERE status='UPLOADING'""", (now(),))

    def uploaded_edit_clock(self, episode_id, video_id):
        with self.connect() as connection:
            row = connection.execute("""SELECT c.clock_json FROM uploaded_edit_clocks c JOIN upload_jobs u USING(upload_id)
                WHERE u.episode_id=? AND u.youtube_video_id=? AND u.status='COMPLETE'""", (episode_id,video_id)).fetchone()
        return json.loads(row[0]) if row else None

    def list_uploads(
        self, status: str | None = None, *, include_resume_state: bool = False,
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            if status:
                rows = connection.execute(
                    """SELECT u.*,e.output_mp4_path,e.thumbnail_path,e.metadata_json FROM upload_jobs u
                    JOIN episodes e USING(episode_id) WHERE u.status=? ORDER BY u.created_at""", (status,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """SELECT u.*,e.output_mp4_path,e.thumbnail_path,e.metadata_json FROM upload_jobs u
                    JOIN episodes e USING(episode_id) ORDER BY u.created_at DESC"""
                ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["metadata"] = json.loads(item.pop("metadata_json"))
            if not include_resume_state:
                item.pop("upload_session_url", None)
                item.pop("uploaded_bytes", None)
            result.append(item)
        return result

    def set_upload_status(
        self, upload_id: str, status: str, *, youtube_video_id: str | None = None,
        retry_at: str | None = None, error_message: str | None = None,
    ) -> dict[str, Any]:
        allowed = {"QUEUED", "UPLOADING", "RETRY_QUEUED", "COMPLETE", "FAILED"}
        if status not in allowed:
            raise ValueError(f"지원하지 않는 업로드 상태입니다: {status}")
        with self.connect() as connection:
            if status == 'UPLOADING':
                connection.execute('BEGIN IMMEDIATE')
                current = connection.execute('''SELECT u.status,e.review_status,e.render_status,e.output_mp4_path
                    FROM upload_jobs u JOIN episodes e USING(episode_id) WHERE u.upload_id=?''', (upload_id,)).fetchone()
                if current is None:
                    raise KeyError(upload_id)
                if (current['status'] not in ('QUEUED','RETRY_QUEUED') or current['review_status'] != 'APPROVED'
                        or current['render_status'] != 'COMPLETE' or not current['output_mp4_path']):
                    raise ValueError('현재 완성본의 검수 승인과 업로드 대기 상태를 다시 확인하세요.')
            result = connection.execute(
                """UPDATE upload_jobs SET status=?,youtube_video_id=COALESCE(?,youtube_video_id),
                retry_at=?,error_message=?,attempt_count=attempt_count+CASE WHEN ?='UPLOADING' THEN 1 ELSE 0 END,
                updated_at=? WHERE upload_id=?""",
                (status, youtube_video_id, retry_at, error_message, status, now(), upload_id),
            )
            if not result.rowcount:
                raise KeyError(upload_id)
            row = connection.execute("SELECT * FROM upload_jobs WHERE upload_id=?", (upload_id,)).fetchone()
        return dict(row)

    def upload_for_worker(self, upload_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                """SELECT u.*,e.output_mp4_path,e.metadata_json,json_extract(c.clock_json,'$.file_identity') AS file_identity
                FROM upload_jobs u JOIN episodes e USING(episode_id) LEFT JOIN uploaded_edit_clocks c USING(upload_id)
                WHERE u.upload_id=?""", (upload_id,),
            ).fetchone()
        if row is None:
            raise KeyError(upload_id)
        job = dict(row)
        job['metadata'] = json.loads(job.pop('metadata_json'))
        if job['file_identity']:
            job['file_identity'] = json.loads(job['file_identity'])
        return job

    def set_upload_progress(self, upload_id: str, session_url: str | None, uploaded_bytes: int) -> dict[str, Any]:
        if uploaded_bytes < 0 or (uploaded_bytes and not session_url):
            raise ValueError("업로드 진행률에는 세션 URL과 0 이상의 바이트가 필요합니다.")
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE upload_jobs SET upload_session_url=?,uploaded_bytes=?,updated_at=?
                WHERE upload_id=?""",
                (session_url, uploaded_bytes, now(), upload_id),
            )
            if not result.rowcount:
                raise KeyError(upload_id)
            row = connection.execute("SELECT * FROM upload_jobs WHERE upload_id=?", (upload_id,)).fetchone()
        return dict(row)

    def recover_interrupted_uploads(self) -> list[str]:
        """Requeue abandoned uploads, preserving a live sender and its checkpoints."""
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT upload_id FROM upload_jobs WHERE status='UPLOADING' ORDER BY created_at"
            ).fetchall()
        recovered = []
        for row in rows:
            upload_id = row['upload_id']
            if self.upload_locks.active(upload_id):
                continue
            lease = self.upload_locks.try_acquire(upload_id)
            if lease is not None:
                with closing(lease), self.connect() as connection:
                    result = connection.execute(
                        """UPDATE upload_jobs SET status='RETRY_QUEUED',retry_at=NULL,
                        error_message='이전 프로세스에서 중단된 업로드를 복구했습니다.',updated_at=?
                        WHERE upload_id=? AND status='UPLOADING'""", (now(), upload_id),
                    )
                    if result.rowcount:
                        recovered.append(upload_id)
        return recovered

    def record_upload_publication(
        self, upload_id: str, publication_status: str, scheduled_publish_at: str | None = None,
    ) -> dict[str, Any]:
        if publication_status not in {"PRIVATE", "UNLISTED", "PUBLIC", "SCHEDULED"}:
            raise ValueError("지원하지 않는 YouTube 공개 상태입니다.")
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE upload_jobs SET publication_status=?,scheduled_publish_at=?,updated_at=?
                WHERE upload_id=? AND status='COMPLETE'""",
                (publication_status, scheduled_publish_at, now(), upload_id),
            )
            if not result.rowcount:
                raise ValueError("완료된 업로드만 공개 상태를 변경할 수 있습니다.")
            row = connection.execute("SELECT * FROM upload_jobs WHERE upload_id=?", (upload_id,)).fetchone()
        return dict(row)

    def record_thumbnail_uploaded(self, upload_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE upload_jobs SET thumbnail_uploaded_at=?,updated_at=?
                WHERE upload_id=? AND status='COMPLETE'""", (now(), now(), upload_id),
            )
            if not result.rowcount:
                raise ValueError("완료된 업로드에만 썸네일을 적용할 수 있습니다.")
            row = connection.execute("SELECT * FROM upload_jobs WHERE upload_id=?", (upload_id,)).fetchone()
        return dict(row)

    def schedule_analytics_snapshots(
        self, episode_id: str, youtube_video_id: str, published_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        origin = published_at or datetime.now(timezone.utc)
        if origin.tzinfo is None:
            raise ValueError("published_at은 timezone-aware datetime이어야 합니다.")
        schedules = (("24H", timedelta(hours=24)), ("7D", timedelta(days=7)), ("30D", timedelta(days=30)))
        timestamp = now()
        with self.connect() as connection:
            if not connection.execute("SELECT 1 FROM episodes WHERE episode_id=?", (episode_id,)).fetchone():
                raise KeyError(episode_id)
            for label, delay in schedules:
                connection.execute(
                    """INSERT OR IGNORE INTO analytics_collection_jobs
                    (collection_id,episode_id,youtube_video_id,snapshot_label,due_at,status,created_at,updated_at)
                    VALUES(?,?,?,?,?,'QUEUED',?,?)""",
                    (str(uuid.uuid4()), episode_id, youtube_video_id, label,
                     (origin + delay).astimezone(timezone.utc).isoformat(), timestamp, timestamp),
                )
            rows = connection.execute(
                "SELECT * FROM analytics_collection_jobs WHERE episode_id=? ORDER BY due_at", (episode_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def due_analytics_collections(self, at: datetime | None = None) -> list[dict[str, Any]]:
        moment = (at or datetime.now(timezone.utc))
        if moment.tzinfo is None:
            raise ValueError("at은 timezone-aware datetime이어야 합니다.")
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT j.*,e.planned_duration_sec FROM analytics_collection_jobs j
                JOIN episodes e USING(episode_id) WHERE j.status IN ('QUEUED','FAILED') AND j.due_at<=?
                ORDER BY j.due_at""", (moment.astimezone(timezone.utc).isoformat(),),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_analytics_collection_status(
        self, collection_id: str, status: str, error_message: str | None = None,
    ) -> dict[str, Any]:
        if status not in {"QUEUED", "RUNNING", "COMPLETE", "FAILED"}:
            raise ValueError("지원하지 않는 Analytics 수집 상태입니다.")
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE analytics_collection_jobs SET status=?,error_message=?,updated_at=?,
                attempt_count=attempt_count+CASE WHEN ?='RUNNING' THEN 1 ELSE 0 END WHERE collection_id=?""",
                (status, error_message, now(), status, collection_id),
            )
            if not result.rowcount:
                raise KeyError(collection_id)
            row = connection.execute(
                "SELECT * FROM analytics_collection_jobs WHERE collection_id=?", (collection_id,),
            ).fetchone()
        return dict(row)

    def save_calibration(
        self, channel_ref: str, name: str, params: dict[str, Any], eval_score: float
    ) -> dict[str, Any]:
        profile_id = str(uuid.uuid4())
        timestamp = now()
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO calibration_profiles VALUES(?,?,?,?,?,?)",
                (profile_id, channel_ref, name, json.dumps(params, ensure_ascii=False), timestamp, eval_score),
            )
            row = connection.execute("SELECT * FROM calibration_profiles WHERE profile_id=?", (profile_id,)).fetchone()
        value = dict(row)
        value["params"] = json.loads(value.pop("params_json"))
        return value

    def list_calibrations(self, channel_ref: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as connection:
            if channel_ref:
                rows = connection.execute(
                    "SELECT * FROM calibration_profiles WHERE channel_ref=? ORDER BY measured_at DESC", (channel_ref,),
                ).fetchall()
            else:
                rows = connection.execute("SELECT * FROM calibration_profiles ORDER BY measured_at DESC").fetchall()
        result = []
        for row in rows:
            value = dict(row)
            value["params"] = json.loads(value.pop("params_json"))
            result.append(value)
        return result

    def get_calibration(self, profile_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM calibration_profiles WHERE profile_id=?", (profile_id,),
            ).fetchone()
        if not row:
            raise KeyError(profile_id)
        value = dict(row)
        value["params"] = json.loads(value.pop("params_json"))
        return value

    def save_source_output_pair(
        self, source_ref: str, output_ref: str, analysis: dict[str, Any], project_id: str | None = None,
        *, connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        pair_id = str(uuid.uuid4())
        from contextlib import nullcontext
        with (nullcontext(connection) if connection is not None else self.connect()) as connection:
            connection.execute(
                "INSERT INTO source_output_pairs VALUES(?,?,?,?,?,?)",
                (pair_id, project_id, source_ref, output_ref, json.dumps(analysis, ensure_ascii=False), now()),
            )
            row = connection.execute("SELECT * FROM source_output_pairs WHERE pair_id=?", (pair_id,)).fetchone()
        value = dict(row)
        value["selection_analysis"] = json.loads(value.pop("selection_analysis_json"))
        return value

    def save_youtube_reference(self, reference: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            reference_id = self.write_youtube_reference(connection, reference)
        return self.get_youtube_reference(reference_id)

    @staticmethod
    def write_youtube_reference(connection, reference, *, append=False):
        timestamp = now()
        existing = connection.execute("SELECT reference_id FROM youtube_references WHERE video_id=?",
                                      (reference["video_id"],)).fetchone()
        reference_id = existing["reference_id"] if existing else reference["reference_id"]
        if not (append and existing):
            connection.execute(
                """INSERT INTO youtube_references
                (reference_id,video_id,channel_ref,metadata_json,public_metrics_json,media_discarded,analyzed_at)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(video_id) DO UPDATE SET channel_ref=excluded.channel_ref,
                metadata_json=excluded.metadata_json,public_metrics_json=excluded.public_metrics_json,
                media_discarded=excluded.media_discarded,analyzed_at=excluded.analyzed_at""",
                (reference_id, reference["video_id"], reference.get("channel_ref"),
                 json.dumps(reference["metadata"], ensure_ascii=False),
                 json.dumps(reference["public_metrics"], ensure_ascii=False),
                 int(reference["media_discarded"]), timestamp),
            )
            connection.execute("DELETE FROM production_patterns WHERE reference_id=?", (reference_id,))
        connection.executemany(
            """INSERT INTO production_patterns
            (pattern_id,reference_id,kind,title,description,confidence,evidence_json,created_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            [(item["pattern_id"], reference_id, item["kind"], item["title"], item["description"],
              item["confidence"], json.dumps(item["evidence"], ensure_ascii=False), timestamp)
             for item in reference["patterns"]],
        )
        return reference_id

    def get_youtube_reference(self, reference_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM youtube_references WHERE reference_id=?", (reference_id,),
            ).fetchone()
            patterns = connection.execute(
                "SELECT * FROM production_patterns WHERE reference_id=? ORDER BY confidence DESC,created_at",
                (reference_id,),
            ).fetchall()
        if not row:
            raise KeyError(reference_id)
        value = self._decode(self._decode(dict(row), "metadata_json"), "public_metrics_json")
        value["media_discarded"] = bool(value["media_discarded"])
        value["patterns"] = [self._decode(dict(item), "evidence_json") for item in patterns]
        return value

    def list_youtube_references(self, channel_ref: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as connection:
            if channel_ref:
                rows = connection.execute(
                    "SELECT reference_id FROM youtube_references WHERE channel_ref=? ORDER BY analyzed_at DESC",
                    (channel_ref,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT reference_id FROM youtube_references ORDER BY analyzed_at DESC",
                ).fetchall()
        return [self.get_youtube_reference(row["reference_id"]) for row in rows]

    def list_production_patterns(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as connection:
            if kind:
                rows = connection.execute(
                    "SELECT * FROM production_patterns WHERE kind=? ORDER BY confidence DESC,created_at DESC", (kind,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM production_patterns ORDER BY confidence DESC,created_at DESC",
                ).fetchall()
        return [self._decode(dict(row), "evidence_json") for row in rows]

    def list_source_output_pairs(self, project_id: str | None = None, *, connection=None) -> list[dict[str, Any]]:
        with nullcontext(connection) if connection is not None else self.connect() as connection:
            if project_id:
                rows = connection.execute(
                    "SELECT * FROM source_output_pairs WHERE project_id=? ORDER BY created_at DESC", (project_id,),
                ).fetchall()
            else:
                rows = connection.execute("SELECT * FROM source_output_pairs ORDER BY created_at DESC").fetchall()
        result = []
        for row in rows:
            value = dict(row)
            value["selection_analysis"] = json.loads(value.pop("selection_analysis_json"))
            result.append(value)
        return result

    def save_performance(self, episode_id: str, metrics: dict[str, Any]) -> dict[str, Any]:
        performance_id = str(uuid.uuid4())
        with self.connect() as connection:
            if not connection.execute("SELECT 1 FROM episodes WHERE episode_id=?", (episode_id,)).fetchone():
                raise KeyError(episode_id)
            connection.execute(
                "INSERT INTO performance_snapshots VALUES(?,?,?,?)",
                (performance_id, episode_id, json.dumps(metrics, ensure_ascii=False), now()),
            )
            row = connection.execute(
                "SELECT * FROM performance_snapshots WHERE performance_id=?", (performance_id,),
            ).fetchone()
        value = dict(row)
        value["metrics"] = json.loads(value.pop("metrics_json"))
        return value

    def list_performance(self, episode_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM performance_snapshots WHERE episode_id=? ORDER BY collected_at DESC", (episode_id,),
            ).fetchall()
        result = []
        for row in rows:
            value = dict(row)
            value["metrics"] = json.loads(value.pop("metrics_json"))
            result.append(value)
        return result

    def list_channel_performance(self, channel_ref: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT s.* FROM performance_snapshots s JOIN episodes e USING(episode_id)
                JOIN projects p USING(project_id) WHERE p.channel_ref=? ORDER BY s.collected_at""",
                (channel_ref,),
            ).fetchall()
        result = []
        for row in rows:
            value = dict(row)
            value["metrics"] = json.loads(value.pop("metrics_json"))
            result.append(value)
        return result

    def save_strategy_version(self, channel_ref: str, strategy: dict[str, Any]) -> dict[str, Any]:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            version = connection.execute(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM strategy_versions WHERE channel_ref=?",
                (channel_ref,),
            ).fetchone()[0]
            strategy_id = str(uuid.uuid4())
            connection.execute(
                """INSERT INTO strategy_versions
                (strategy_version_id,channel_ref,version_number,status,strategy_json,created_at)
                VALUES(?,?,?,'DRAFT',?,?)""",
                (strategy_id, channel_ref, version, json.dumps(strategy, ensure_ascii=False), now()),
            )
            row = connection.execute(
                "SELECT * FROM strategy_versions WHERE strategy_version_id=?", (strategy_id,),
            ).fetchone()
        return self._decode(dict(row), "strategy_json")

    def activate_strategy_version(self, strategy_version_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            target = connection.execute(
                "SELECT channel_ref FROM strategy_versions WHERE strategy_version_id=?", (strategy_version_id,),
            ).fetchone()
            if not target:
                raise KeyError(strategy_version_id)
            connection.execute(
                "UPDATE strategy_versions SET status='ROLLED_BACK' WHERE channel_ref=? AND status='ACTIVE'",
                (target["channel_ref"],),
            )
            connection.execute(
                "UPDATE strategy_versions SET status='ACTIVE' WHERE strategy_version_id=?", (strategy_version_id,),
            )
            row = connection.execute(
                "SELECT * FROM strategy_versions WHERE strategy_version_id=?", (strategy_version_id,),
            ).fetchone()
        return self._decode(dict(row), "strategy_json")

    def list_strategy_versions(self, channel_ref: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM strategy_versions WHERE channel_ref=? ORDER BY version_number DESC", (channel_ref,),
            ).fetchall()
        return [self._decode(dict(row), "strategy_json") for row in rows]

    def deactivate_strategy_version(self, strategy_version_id):
        with self.connect() as connection:
            changed = connection.execute("""UPDATE strategy_versions SET status='ROLLED_BACK'
                WHERE strategy_version_id=? AND status='ACTIVE'""", (strategy_version_id,))
            if not changed.rowcount:
                raise ValueError('현재 사용 중인 전략이 바뀌었습니다. 목록을 다시 확인해 주세요.')
        return {'strategy_version_id':strategy_version_id, 'status':'ROLLED_BACK'}

    def active_strategy(self, channel_ref: str | None) -> dict[str, Any] | None:
        if not channel_ref:
            return None
        with self.connect() as connection:
            row = connection.execute(
                """SELECT * FROM strategy_versions WHERE channel_ref=? AND status='ACTIVE'
                ORDER BY version_number DESC LIMIT 1""", (channel_ref,),
            ).fetchone()
        return self._decode(dict(row), "strategy_json") if row else None

    def replace_scan_windows(self, project_id: str, windows: list[dict[str, Any]]) -> int:
        with self.connect() as connection:
            if not connection.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
                raise KeyError(project_id)
            connection.execute("DELETE FROM scan_windows WHERE project_id=?", (project_id,))
            connection.executemany(
                """INSERT INTO scan_windows(project_id,pass_kind,start_sec,end_sec,reason)
                VALUES(?,?,?,?,?)""",
                [(project_id, item["pass_kind"], item["start_sec"], item["end_sec"], item.get("reason")) for item in windows],
            )
        return len(windows)

    def imported_transcript(self, project_id, *, connection=None):
        with (nullcontext(connection) if connection is not None else self.connect()) as db:
            row = db.execute("SELECT metadata_json FROM source_artifacts WHERE project_id=? AND kind='imported_transcript'",
                             (project_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def replace_transcript(self, project_id: str, segments: list[dict[str, Any]], *, source_identity=None,
                           imported_source=None, expected_import=_NO_TRANSCRIPT_GUARD) -> int:
        with self.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if not connection.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
                raise KeyError(project_id)
            if (expected_import is not _NO_TRANSCRIPT_GUARD
                    and self.imported_transcript(project_id, connection=connection) != expected_import):
                raise ValueError('음성 인식 중 새 대사가 입력되어 입력한 대사를 보존했습니다. 분석을 재개해 주세요.')
            connection.execute("DELETE FROM transcript_segments WHERE project_id=?", (project_id,))
            # Provenance belongs to the transcript, not just the project. Any
            # replacement without a verified source clears the previous link.
            connection.execute("DELETE FROM source_artifacts WHERE project_id=? AND kind IN ('transcript_source_identity','imported_transcript')",
                               (project_id,))
            if imported_source is not None:
                # This binds a user's supplied transcript to their project file;
                # only measured STT can establish transcript_source_identity for learning.
                marker = {'revision':uuid.uuid4().hex, 'source':imported_source}
                connection.execute("INSERT INTO source_artifacts(project_id,kind,path,metadata_json,created_at) VALUES(?,?,?,?,?)",
                    (project_id, 'imported_transcript', imported_source['path'],
                     json.dumps(marker, ensure_ascii=False, allow_nan=False), now()))
            connection.executemany(
                """INSERT INTO transcript_segments
                (project_id,track_index,start_sec,end_sec,speaker_tag,text,confidence,words_json)
                VALUES(?,?,?,?,?,?,?,?)""",
                [(project_id, item["track_index"], item["start_sec"], item["end_sec"], item["speaker_tag"],
                  item["text"], item["confidence"], json.dumps(item["words"], ensure_ascii=False)) for item in segments],
            )
            if source_identity is not None:
                if (not isinstance(source_identity,dict) or source_identity.get('exists') is not True
                        or not isinstance(source_identity.get('path'),str)):
                    raise ValueError('대사의 원본 파일 식별 정보가 올바르지 않습니다.')
                connection.execute("INSERT INTO source_artifacts(project_id,kind,path,metadata_json,created_at) VALUES(?,?,?,?,?)",
                    (project_id,'transcript_source_identity',source_identity['path'],
                     json.dumps(source_identity,ensure_ascii=False,allow_nan=False),now()))
            self._log(connection, project_id, "UNDERSTANDING", f"단어 타임스탬프 자막 {len(segments)}개 저장")
        return len(segments)

    def transcript_source_identity(self, project_id: str):
        with self.connect() as connection:
            row=connection.execute("SELECT metadata_json FROM source_artifacts WHERE project_id=? AND kind=?",
                                   (project_id,'transcript_source_identity')).fetchone()
        if not row:return None
        try:
            value=json.loads(row[0])
            return value if isinstance(value,dict) else None
        except (TypeError,ValueError):
            return None

    def add_artifacts(self, project_id: str, artifacts: list[dict[str, Any]]) -> int:
        with self.connect() as connection:
            connection.executemany(
                """INSERT OR REPLACE INTO source_artifacts(project_id,kind,path,metadata_json,created_at)
                VALUES(?,?,?,?,?)""",
                [(project_id, item["kind"], item["path"], json.dumps(item.get("metadata", {}), ensure_ascii=False), now()) for item in artifacts],
            )
        return len(artifacts)

    def logs(self, project_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as connection:
            if project_id:
                rows = connection.execute("SELECT * FROM job_logs WHERE project_id=? ORDER BY log_id DESC", (project_id,)).fetchall()
            else:
                rows = connection.execute("SELECT * FROM job_logs ORDER BY log_id DESC LIMIT 200").fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _decode(data: dict[str, Any], key: str) -> dict[str, Any]:
        data[key.removesuffix("_json")] = json.loads(data.pop(key))
        return data

    @staticmethod
    def _log(connection: sqlite3.Connection, project_id: str, stage: str, message: str) -> None:
        connection.execute(
            "INSERT INTO job_logs(project_id,stage,level,message,created_at) VALUES(?,?,?,?,?)",
            (project_id, stage, "INFO", message, now()),
        )
