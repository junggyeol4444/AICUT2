from __future__ import annotations

import json
import os
import hashlib
import math
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, Callable

from .database import Database
from .discovery import run_content_discovery
from .audio import run_audio_analyzer
from .audio_provenance import audio_observation_fingerprint, builtin_audio_settings
from .media import check_disk_capacity, probe_media, source_file_identity
from .activity import sample_times as activity_sample_times
from .motion_focus import VERSION as MOTION_FOCUS_VERSION, MotionFocusError, measure_motion_focus, motion_focus_request
from .speakers import apply_speaker_tags, assign_speakers, speaker_model_identity, speaker_request
from .framing import apply_focus, framing_model_identity, framing_request, measure_framing
from .model_identity import get_local_model_digest
from .longterm import run_window_understanding
from .learned_subtitle_style import apply_subtitle_observations, caption_review_rows, subtitle_observation_catalog
from .multimodal import analyze_audio_tracks, analyze_precision_ranges, analyze_video
from .package import build_episode_package, run_packaging_model
from .producer import run_producer
from .retrieval import run_scene_retrieval, scene_retrieval_input
from .render import LoudnessTarget, RenderPlan, render
from .processes import ProcessSupervisor
from .planning import run_dynamic_planner, dynamic_planning_input, dynamic_planning_existing_guard
from .pacing import run_smart_pacing
from .stt import transcribe_range, transcribe_tracks
from .subtitles import build_output_cues, write_ass_subtitles, align_for_subtitles, default_subtitle_style
from .understanding import PreprocessPlan, build_scan_plan, execute_preprocess, select_precision_ranges
from .vision import run_vision_analyzer


def _matching_artifact(path, expected_digest):
    if not isinstance(path, str) or not isinstance(expected_digest, str):
        return False
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest() == expected_digest
    except OSError:
        return False


def _local_producer_model_cache_identity(command):
    """Keep planning checkpoints tied to weights, or make them run-specific."""
    result = {}
    for option, required in (('--ollama-model', True), ('--vision-model', False)):
        positions = [i for i, value in enumerate(command) if value == option]
        if not positions and not required:
            continue
        if len(positions) != 1 or positions[0] + 1 >= len(command):
            return {'uncacheable_run': uuid.uuid4().hex}
        model = command[positions[0] + 1]
        digest = get_local_model_digest(model)
        if not digest:
            return {'uncacheable_run': uuid.uuid4().hex}
        result[option] = {'model': model, 'digest': digest}
    return result


def _local_analysis_model_cache_identity(command, option):
    """Identify built-in vision/understanding weights without affecting other stages."""
    if not command or not any(str(arg).replace('\\', '/').endswith('backend/local_ai.py') for arg in command):
        return None
    positions = [i for i, value in enumerate(command) if value == option]
    if len(positions) != 1 or positions[0] + 1 >= len(command):
        return {'uncacheable_run': uuid.uuid4().hex}
    model = command[positions[0] + 1]
    digest = get_local_model_digest(model)
    return {'model': model, 'digest': digest} if digest else {'uncacheable_run': uuid.uuid4().hex}


def _understanding_window_timeline(timeline, window, vision_enabled, audio_enabled=True, *,
                                   exclude_all_vision=False):
    """Use only observations enabled for this run without deleting saved evidence."""
    return [item for item in timeline
            if item['end_sec'] > window['start_sec'] and item['start_sec'] < window['end_sec']
            and (item.get('modality') != 'AUDIO' or
                 (audio_enabled and not str(item.get('kind','')).startswith('PRECISION_')))
            and (not exclude_all_vision or item.get('modality') != 'VISION')
            and (vision_enabled or item.get('modality') != 'VISION'
                 or item.get('kind') != 'SAMPLED_VISIBLE_STATE')]


def _current_audio_discovery_observations(observations, audio_analysis, precision_ran):
    """Do not attach stale DB audio from a source analysis that did not run."""
    return [item for item in observations if isinstance(item,dict) and item.get('modality')=='AUDIO'
            and (precision_ran if str(item.get('kind','')).startswith('PRECISION_') else audio_analysis)]


def _verified_compose_audio(database, project, options, observations):
    """Reuse coarse sound only when its source, settings and checkpoints agree."""
    provenance=database.audio_source_identity(project['project_id'])
    if not isinstance(provenance,dict):return []
    command=options.get('audio_executable') or []
    identity=_broadcast_audio_model_identity(command)
    settings=builtin_audio_settings(options,identity)
    if not settings or provenance.get('settings')!=settings:return []
    try:
        current=source_file_identity(project['file_path'])
        if not current.get('exists') or current!=provenance.get('source_identity'):return []
        coarse=[item for item in observations if item.get('modality')=='AUDIO'
                and not str(item.get('kind','')).startswith('PRECISION_')]
        if audio_observation_fingerprint(coarse)!=provenance.get('observation_hash'):return []
        expected=provenance.get('steps')
        if not isinstance(expected,dict) or not expected:return []
        current_steps={item['step']:item for item in database.pipeline_steps(project['project_id'])}
        if any(not isinstance(name,str) or not name.startswith('AUDIO_ANALYSIS')
               or not isinstance(signature,str) or name not in current_steps
               or current_steps[name].get('status')!='COMPLETE'
               or current_steps[name].get('input_hash')!=signature for name,signature in expected.items()):return []
        return coarse
    except (OSError,ValueError,TypeError,KeyError):
        return []


def _broadcast_audio_model_identity(command):
    """Identify installed local CLAP files without downloading or changing them."""
    if not command or not any(str(arg).replace('\\','/').endswith('/backend/broadcast_audio_worker.py')
                              for arg in command):
        return None
    try:
        index=command.index('--model-directory')
        root=Path(command[index+1]).expanduser()
        model=root/'clap-htsat-unfused'
        if not (model/'config.json').is_file():
            cache=root/'.cache'/'huggingface'/'hub'/'models--laion--clap-htsat-unfused'
            revision=(cache/'refs'/'main').read_text(encoding='utf-8').strip()
            if not revision or any(char not in '0123456789abcdefABCDEF' for char in revision):return None
            model=cache/'snapshots'/revision
        files=sorted(path for path in model.iterdir() if path.is_file() and
                     path.suffix.lower() in ('.json','.safetensors','.txt','.model','.vocab','.merges'))
        if not (model/'config.json').is_file() or not any(path.suffix.lower()=='.safetensors' for path in files):
            return None
        return [source_file_identity(path) for path in files]
    except (OSError,ValueError,IndexError,TypeError):
        return None


def _project_artifact_root(project_id, options):
    """Keep each project's intermediate files under its chosen workspace."""
    explicit=options.get('output_directory')
    if explicit:
        return Path(explicit).expanduser().resolve()
    workspace=options.get('analysis_workspace_directory')
    if workspace:
        if not isinstance(workspace,str):
            raise ValueError('분석 작업 폴더는 절대 경로여야 합니다.')
        root=Path(workspace).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise ValueError('존재하는 절대 경로의 분석 작업 폴더를 선택하세요.')
        return root.resolve()/'AICUT-작업'/project_id
    return Path(os.environ.get('AICUT_ARTIFACT_DIR','artifacts'))/project_id


class PipelineCancelled(RuntimeError):
    pass


class PipelineManager:
    """Checkpointed orchestration for the local, long-running analysis stages."""

    def __init__(
        self, database: Database, max_workers: int = 1, *,
        probe: Callable = probe_media, preprocess: Callable = execute_preprocess,
        check_disk: Callable = check_disk_capacity,
        transcribe: Callable = transcribe_tracks,
        transcribe_chunk: Callable = transcribe_range,
        analyze_audio: Callable = analyze_audio_tracks,
        analyze_external_audio: Callable = run_audio_analyzer,
        analyze_vision: Callable = analyze_video,
        analyze_precision: Callable = analyze_precision_ranges,
        analyze_external_vision: Callable = run_vision_analyzer,
        understand_window: Callable = run_window_understanding,
        discover: Callable = run_content_discovery,
        retrieve: Callable = run_scene_retrieval,
        plan: Callable = run_dynamic_planner,
        pace: Callable = run_smart_pacing,
        render_episode: Callable = render,
        generate_packages: Callable = run_packaging_model,
        package_episode: Callable = build_episode_package,
        produce: Callable = run_producer,
    ):
        self.database = database
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="aicut")
        self.probe = probe
        self.check_disk = check_disk
        self.preprocess = preprocess
        self.transcribe = transcribe
        self.transcribe_chunk = transcribe_chunk
        self.analyze_audio = analyze_audio
        self.analyze_external_audio = analyze_external_audio
        self.analyze_vision = analyze_vision
        self.analyze_precision = analyze_precision
        self.analyze_external_vision = analyze_external_vision
        self.understand_window = understand_window
        self.discover = discover
        self.retrieve = retrieve
        self.plan = plan
        self.pace = pace
        self.render_episode = render_episode
        self.generate_packages = generate_packages
        self.package_episode = package_episode
        self.produce = produce
        self._default_preprocess = preprocess is execute_preprocess
        self._default_transcribe = transcribe is transcribe_tracks
        self._default_transcribe_chunk = transcribe_chunk is transcribe_range
        self._default_audio = analyze_audio is analyze_audio_tracks
        self._default_external_audio = analyze_external_audio is run_audio_analyzer
        self._default_vision = analyze_vision is analyze_video
        self._default_precision = analyze_precision is analyze_precision_ranges
        self._default_external_vision = analyze_external_vision is run_vision_analyzer
        self._default_understand_window = understand_window is run_window_understanding
        self._default_discover = discover is run_content_discovery
        self._default_retrieve = retrieve is run_scene_retrieval
        self._default_plan = plan is run_dynamic_planner
        self._default_pace = pace is run_smart_pacing
        self._default_render = render_episode is render
        self._default_generate_packages = generate_packages is run_packaging_model
        self._default_package_episode = package_episode is build_episode_package
        self._default_producer = produce is run_producer
        self.processes = ProcessSupervisor()
        self._jobs: dict[str, Future] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._hash_context = threading.local()
        self._retry_context = threading.local()
        self.recovered_steps = self.database.recover_interrupted_pipeline_steps()

    def submit(
        self, project_id: str, manifest_path: str | None = None, *,
        options: dict[str, Any] | None = None, resume: bool = True,
    ) -> bool:
        configuration = dict(options or {})
        if manifest_path:
            configuration["manifest_path"] = manifest_path
        with self._lock:
            running = self._jobs.get(project_id)
            if running and not running.done():
                return False
            lease = self.database.project_locks.try_acquire(project_id)
            if lease is None:
                return False
            cancel = threading.Event()
            ready, accepted = threading.Event(), threading.Event()
            def run_after_options_saved():
                ready.wait()
                if accepted.is_set():
                    self._run(project_id, configuration, resume, cancel)
            # Reserve a worker first. If saving options fails, release it without
            # running; a rejected or unscheduled request must not change a style.
            try:
                future = self.executor.submit(run_after_options_saved)
                self.database.recover_claimed_project(project_id)
                self.database.run_options(project_id, configuration)
                self._cancel[project_id] = cancel
                self._jobs[project_id] = future
                accepted.set()
            except BaseException:
                lease.close()
                raise
            finally:
                ready.set()
        # Already-finished futures invoke the callback on this submitting thread.
        # Register outside the lock so immediate failures cannot deadlock the API.
        future.add_done_callback(
            lambda completed: self._forget_job(project_id, completed, lease)
        )
        return True

    def has_running_jobs(self) -> bool:
        with self._lock:
            if any(not future.done() for future in self._jobs.values()):
                return True
        return self.database.project_locks.any_active() is True

    def _forget_job(self, project_id: str, completed: Future, lease) -> None:
        """Release completed futures and cancellation events from the long-lived manager."""
        lease.close()
        with self._lock:
            if self._jobs.get(project_id) is completed:
                self._jobs.pop(project_id, None)
                self._cancel.pop(project_id, None)

    def run_sync(
        self, project_id: str, manifest_path: str | None = None, *,
        options: dict[str, Any] | None = None, resume: bool = True,
    ) -> dict:
        """Run from an editor-host scripting thread without starting the HTTP server."""
        configuration = dict(options or {})
        if manifest_path:
            configuration["manifest_path"] = manifest_path
        # A synchronous editor-host job must occupy the same project slot as an
        # asynchronous HTTP job. Otherwise a second request can overwrite its
        # selected editing style while the first one is still running.
        marker = Future()
        marker.set_running_or_notify_cancel()
        with self._lock:
            running = self._jobs.get(project_id)
            if running and not running.done():
                raise RuntimeError("프로젝트가 이미 실행 중입니다.")
            lease = self.database.project_locks.try_acquire(project_id)
            if lease is None:
                raise RuntimeError("다른 AICUT 창에서 이 프로젝트가 이미 실행 중입니다.")
            cancel = threading.Event()
            self._cancel[project_id] = cancel
            self._jobs[project_id] = marker
        try:
            self.database.recover_claimed_project(project_id)
            self._run(project_id, configuration, resume, cancel)
            state = self.state(project_id)
            state.update(running=False, done=True, can_cancel=False)
        finally:
            with self._lock:
                if self._jobs.get(project_id) is marker:
                    self._jobs.pop(project_id, None)
                    self._cancel.pop(project_id, None)
            marker.set_result(None)
            lease.close()
        return state

    def cancel(self, project_id: str) -> bool:
        with self._lock:
            event = self._cancel.get(project_id)
            future = self._jobs.get(project_id)
            if not event or not future or future.done():
                return False
            event.set()
            self.processes.cancel(project_id)
        # If it is still queued this runs its completion callback immediately.
        future.cancel()
        return True

    def state(self, project_id: str) -> dict:
        with self._lock:
            future = self._jobs.get(project_id)
            cancelling = bool(self._cancel.get(project_id) and self._cancel[project_id].is_set())
        local = bool(future and not future.done())
        external = not local and self.database.project_locks.active(project_id) is True
        running = local or external
        project = self.database.get_project(project_id)
        steps = self.database.pipeline_steps(project_id)
        model_progress = None
        producer_step = next((s['step'] for s in steps if (s['step'] in ('AI_PRODUCER', 'LONGFORM_COMPOSE')
            or s['step'].startswith(('SUBTITLES_', 'RENDER_'))) and s['status'] == 'RUNNING'), None)
        if running and producer_step:
            options = self.database.run_options(project_id)
            # Read progress from the same per-project workspace used by the
            # running producer and subtitle stages, including user selection.
            root = _project_artifact_root(project_id, options)
            try:
                if producer_step.startswith('RENDER_'):
                    progress_path = Path(options.get('render_output_directory') or root/'renders') / ('.'+producer_step[len('RENDER_'):]+'.motion') / 'progress.json'
                elif producer_step.startswith('SUBTITLES_'):
                    base = root / 'subtitles' / producer_step[len('SUBTITLES_'):]
                    candidates = [base.with_suffix('.progress.json')]
                    candidates += [base.with_suffix(suffix) / 'aligned.progress.json'
                                   for suffix in ('.alignment', '.rechecked-alignment')]
                    progress_path = max((p for p in candidates if p.is_file()),
                                        key=lambda p: p.stat().st_mtime_ns)
                else:
                    folder = 'longform' if producer_step == 'LONGFORM_COMPOSE' else 'producer'
                    progress_path = root / folder / 'producer-output.progress.json'
                progress = json.loads(progress_path.read_text(encoding='utf-8'))
                if isinstance(progress, dict) and isinstance(progress.get('message'), str):
                    model_progress = progress['message'][:500]
            except (OSError, ValueError):
                pass
        return {
            'model_progress': model_progress,
            "project_id": project_id, "running": running,
            "external_owner": external, "can_cancel": local,
            "done": not running and bool(steps),
            "failed": project["status"] == "FAILED",
            "cancelling": cancelling, "active_pids": self.processes.pids(project_id),
            "steps": steps,
        }

    def _run(self, project_id: str, options: dict[str, Any], resume: bool, cancel: threading.Event) -> None:
        try:
            if self._default_render and (options.get('render') or options.get('render_only')):
                from .output_destination import output_directory
                output_directory(options.get('render_output_directory'))
            steps = {item['step']:item for item in self.database.pipeline_steps(project_id)}
            completed = {step:item for step,item in steps.items() if item['status']=='COMPLETE'}
            project = self.database.get_project(project_id)
            new_episode_ids=set();reused_episode_ids=set()
            def apply_stage_manifest(step, manifest, signature, *, record_planning_version=False,
                                     planning_validation=None):
                previous=completed.get(step)
                reused=bool(resume and previous and self._checkpoint_usable(step,previous,signature))
                identity=hashlib.sha256(json.dumps(manifest,sort_keys=True,ensure_ascii=False,
                    allow_nan=False,separators=(',',':')).encode('utf-8')).hexdigest()
                result=self.database.import_analysis(project_id,manifest,application_id=identity,
                    preserve_existing=True,legacy_reuse=reused,record_planning_version=record_planning_version,
                    **(planning_validation or {}))
                if result['applied']:new_episode_ids.update(result['episode_ids'])
                elif result['mode']=='already_applied':reused_episode_ids.update(result['episode_ids'])
                return result
            def final_manifest_options(result, manifest, current_options):
                if result['mode']=='legacy_uncertain':
                    self.database.update_status(project_id,'EVALUATING',100,
                        '이전 기획 결과의 적용 여부를 확인할 수 없어 기존 영상과 검토를 보존했습니다. 새 기획은 자동 적용하지 않았습니다.')
                    return None
                if result['mode']=='already_applied' and result['episode_ids']:
                    available={item['episode_id'] for item in self.database.list_episodes(project_id)}
                    present=[value for value in result['episode_ids'] if value in available]
                    if len(present)!=len(result['episode_ids']):
                        self.database.update_status(project_id,'EVALUATING',100,
                            '이전에 삭제된 영상은 다시 만들지 않습니다. 남아 있는 영상만 유지합니다.')
                        if not present:return None
                        result={**result,'episode_ids':present}
                if result['mode']=='already_applied' and not result['episode_ids'] and not manifest.get('episodes'):
                    pending=any(item.get('decision','HOLD')!='REJECT' for item in manifest.get('candidates',[]))
                    existing=bool(self.database.list_episodes(project_id))
                    self.database.update_status(project_id,'EVALUATING' if pending or existing else 'NO_CONTENT',100,
                        '이 기획에서 새 영상은 없으며 기존 영상과 검토를 유지했습니다.' if existing else
                        ('검토할 후보가 남아 있습니다.' if pending else '제작할 콘텐츠가 없습니다.'))
                    return None
                if (result['mode']=='appended' or
                        (result['mode']=='already_applied' and result.get('original_mode')=='appended')):
                    if current_options.get('render') and not result['episode_ids']:
                        self.database.update_status(project_id,'EVALUATING',100,
                            '새 영상 계획이 없어 기존 영상과 검토를 보존했습니다. 새 후보를 확인해 주세요.')
                        return None
                    if current_options.get('render'):
                        current_options={**current_options,'render_episode_ids':result['episode_ids']}
                elif result['mode']=='already_applied' and current_options.get('render') and result['episode_ids']:
                    current_options={**current_options,'render_episode_ids':result['episode_ids']}
                return current_options
            from .editing_styles import selected_style
            stored_options = self.database.run_options(project_id, options)
            # Read style and reviewed examples from one SQLite snapshot for this run.
            with self.database.connect() as connection:
                connection.execute("BEGIN")
                selected_ids=options.get('render_episode_ids')
                version=None
                if options.get('render_only') and isinstance(selected_ids,list) and len(selected_ids)==1:
                    item=connection.execute('SELECT metadata_json FROM episodes WHERE project_id=? AND episode_id=?',
                                            (project_id,selected_ids[0])).fetchone()
                    if item:version=json.loads(item['metadata_json']).get('version_origin')
                if isinstance(version,dict):
                    style,examples=version.get('style'),version.get('examples')
                    if not isinstance(examples,list) or (style is not None and not isinstance(style,dict)):
                        raise ValueError('새 버전에 저장된 편집법을 확인할 수 없습니다.')
                else:
                    style = selected_style(self.database, project_id, connection=connection, options=stored_options)
                    examples = self.database.reviewed_editing_examples(style, connection=connection)
            options = {**options, "_run_editing_context": (style, examples)}
            options = self._calibrated_options(project, options)
            # Channel strategy is editorial input. Stages that consume it
            # hash their own request separately from media, speech and vision.
            input_hash = self._input_hash(project["file_path"], options)
            self._retry_context.value = self._validate_retry_policy(options.get("retry_policy") or {})
            runner = self.processes.runner(project_id, cancel)
            if options.get('render_only'):
                media = json.loads(project['media_info_json'])
                artifact_root = _project_artifact_root(project_id, options)
                if options.get('compose_longform'):
                    command = options.get('producer_executable')
                    if not command:
                        raise ValueError('실행 환경에서 로컬 내용 분석 모델을 설정하세요.')
                    data = {**self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context")),
                            'production_mode': 'longform', 'reuse_discovered_events': True,
                            **self._content_type_input(options)}
                    if any(str(arg).replace('\\', '/').endswith('backend/local_ai.py') for arg in command):
                        # Audio rows alone cannot establish which source produced
                        # them. Use only a verified coarse-audio record; precision
                        # observations have separate provenance and remain excluded.
                        data['audio_discovery_observations'] = _verified_compose_audio(
                            self.database,project,options,data.get('observations',[]))
                        if (options.get('audio_analysis') and not data['audio_discovery_observations']
                                and any(item.get('modality')=='AUDIO' for item in data.get('observations',[])
                                        if isinstance(item,dict))):
                            data['audio_discovery_exclusion_reason']=(
                                '저장된 소리 관찰의 원본·모델·설정 또는 분석 이력을 확인할 수 없어 '
                                '이번 재기획에 사용하지 않았습니다. 소리 분석 설정과 원본을 확인하세요.')
                    produced = self._step(project_id, 'LONGFORM_COMPOSE', 'PLANNING', 70, 94,
                        cancel, False, {}, lambda: self._invoke(self.produce, self._default_producer,
                            runner, command, data, artifact_root / 'longform', float(media['duration_sec'])),
                        input_hash=input_hash)
                    manifest = produced['manifest']
                    self._record_content_type(project_id, manifest)
                    self.database.import_analysis(project_id, manifest, append=True, remap_composed_conflicts=True)
                    if not manifest.get('episodes'):
                        self.database.update_status(project_id, 'EVALUATING', 100,
                            '롱폼을 연결할 근거가 부족합니다. 기존 후보와 영상은 유지했습니다.')
                        return
                    options = {**options, 'render_episode_ids': [e['episode_id'] for e in manifest['episodes']],
                               'ensure_basic_edit': True, 'basic_subtitles': True}
                result = self._render_project(project_id, project, media, options, artifact_root, runner, cancel, False, completed)
                if isinstance(result, dict) and (result.get('no_content') or result.get('review_pending')):
                    return
                if isinstance(result, dict) and result.get('rejected') and not result.get('saved'):
                    self.database.update_status(project_id, 'EVALUATING', 100,
                        '선택한 후보는 독립적인 내용이 부족해 영상을 만들지 않았습니다. 후보의 편집 검토 이유를 확인하세요.')
                    return
                self.database.update_status(project_id, 'REVIEW_PENDING', 100, '영상 생성 완료 · 사람 검수를 기다립니다.')
                return
            media = self._step(project_id, "PROBE", "PARSING", 5, 15, cancel, resume, completed,
                               lambda: self.probe(project["file_path"]).to_dict(), input_hash)
            self.database.set_media_info(project_id, media)

            artifact_root = _project_artifact_root(project_id, options).expanduser().resolve()
            builtin_sound=any(str(arg).replace('\\','/').endswith('/backend/broadcast_audio_worker.py')
                              for arg in (options.get('audio_executable') or []))
            audio_source_before=(self._file_identity(project['file_path'])
                if builtin_sound and options.get('audio_analysis') and options.get('preprocess')
                and not options.get('audio_paths') else None)
            if audio_source_before and not audio_source_before.get('exists'):
                audio_source_before=None
            # Only audio extracted by this run from the project file establishes
            # that the saved transcript belongs to this source. External audio
            # or manually supplied transcripts must not acquire that provenance.
            transcript_source = (self._file_identity(project['file_path'])
                if options.get('stt_executable') and options.get('preprocess') and not options.get('audio_paths') else None)
            if transcript_source and not transcript_source.get('exists'):
                transcript_source = None
            if options.get("disk_check"):
                required = int(options["disk_required_bytes"])
                disk = self._step(
                    project_id, "DISK_CHECK", "PARSING", 16, 17, cancel, resume, completed,
                    lambda: self.check_disk(artifact_root, required, int(options.get("disk_reserve_bytes", 0))),
                )
                if disk["available_bytes"] < required:
                    raise RuntimeError("디스크 용량 검사 결과가 올바르지 않습니다.")
            if options.get("preprocess", False):
                result = self._step(
                    project_id, "PREPROCESS", "PARSING", 18, 35, cancel, resume, completed,
                    lambda: self._invoke(self.preprocess, self._default_preprocess, runner, PreprocessPlan(
                        project["file_path"], str(artifact_root), int(media["audio_tracks"]),
                        None if options.get('preprocess_audio_only') else float(options["frame_interval_sec"]),
                        extract_frames=not options.get('preprocess_audio_only', False),
                    )),
                )
                self.database.add_artifacts(project_id, [
                    {"kind": item["kind"], "path": item["path"], "metadata": {"command": item["command"]}}
                    for item in result["artifacts"]
                ])

            windows = self._step(
                project_id, "SCAN_PLAN", "UNDERSTANDING", 38, 42, cancel, resume, completed,
                lambda: {"windows": [window.__dict__ for window in build_scan_plan(
                    float(media["duration_sec"]), float(options.get("coarse_window_sec", 300)),
                    options.get("precision_ranges"),
                )]},
            )
            self.database.replace_scan_windows(project_id, windows["windows"])

            audio_paths = options.get("audio_paths") or [
                str(artifact_root / f"audio-track-{index:02d}.wav") for index in range(int(media["audio_tracks"]))
            ]
            if not options.get('audio_analysis') or not audio_paths:
                # Old observations remain available for inspection, but this
                # full analysis did not verify them for subsequent planning.
                self.database.clear_audio_source_identity(project_id)
            if options.get('broadcast_audio_analysis') and not audio_paths:
                self.database.update_status(project_id,'UNDERSTANDING',43,
                    '원본에 오디오 트랙이 없어 선택한 방송 소리 모델 분석을 건너뜁니다.')
            if options.get("audio_analysis") and audio_paths:
                audio_observations = []
                audio_executable = options.get("audio_executable")
                builtin_audio=any(str(arg).replace('\\','/').endswith('/backend/broadcast_audio_worker.py')
                                  for arg in (audio_executable or []))
                audio_identity=(_broadcast_audio_model_identity(audio_executable) or {'uncacheable_run':uuid.uuid4().hex}
                                if builtin_audio else None)
                audio_sources=[source_file_identity(path) for path in audio_paths] if builtin_audio else None
                chunks = self._analysis_chunks(
                    float(media["duration_sec"]),
                    options.get('audio_analysis_chunk_sec',options.get("analysis_chunk_sec"))
                    if (self._default_audio or audio_executable) else None,
                )
                audio_step_names=[];consistent_model=None;model_source_verified=True
                for index, chunk in enumerate(chunks):
                    step = "AUDIO_ANALYSIS" if len(chunks) == 1 else f"AUDIO_ANALYSIS_{index:06d}"
                    audio_step_names.append(step)
                    before_model=_broadcast_audio_model_identity(audio_executable) if builtin_audio else None
                    progress = self._chunk_progress(43, 50, index, len(chunks))
                    audio_hash=None
                    if builtin_audio:
                        if isinstance(audio_identity,dict) and 'uncacheable_run' in audio_identity:
                            # A user-approved download may have completed in an
                            # earlier chunk of this run. Use its actual files for
                            # subsequent resumable checkpoints as soon as available.
                            found_identity=_broadcast_audio_model_identity(audio_executable)
                            if found_identity:audio_identity=found_identity
                        signature={'version':'broadcast-audio-v1','command':audio_executable,
                                   'model_identity':audio_identity,'source_audio':audio_sources,
                                   'chunk':chunk,'window':options.get('audio_window_sec',1.0)}
                        audio_hash=hashlib.sha256((self._hash_context.value+json.dumps(
                            signature,sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
                    audio = self._step(
                        project_id, step, "UNDERSTANDING", progress[0], progress[1], cancel, resume, completed,
                        lambda chunk=chunk: self._analyze_audio_chunk(
                            runner, audio_paths, float(media["duration_sec"]), float(options.get("audio_window_sec", 1.0)),
                            chunk, audio_executable, artifact_root / "audio-analysis" / f"chunk-{index:06d}.json",
                        ),
                        input_hash=audio_hash,
                    )
                    if builtin_audio:
                        after_model=_broadcast_audio_model_identity(audio_executable)
                        if before_model is not None and before_model!=after_model:
                            raise ValueError('소리 분석 중 모델 파일이 바뀌어 기존 관찰을 보존했습니다. 다시 분석해 주세요.')
                        if consistent_model is not None and after_model!=consistent_model:
                            raise ValueError('소리 분석 구간마다 모델이 달라 기존 관찰을 보존했습니다. 다시 분석해 주세요.')
                        if after_model is None or (before_model is None and '--allow-download' not in audio_executable):
                            model_source_verified=False
                        if after_model is not None:consistent_model=after_model
                    audio_observations.extend(audio["observations"])
                provenance=None
                if audio_source_before:
                    after_source=self._file_identity(project['file_path'])
                    if after_source!=audio_source_before:
                        raise ValueError('소리 분석 중 원본 영상이 바뀌어 기존 관찰을 보존했습니다. 다시 분석해 주세요.')
                    settings=builtin_audio_settings(options,consistent_model) if model_source_verified else None
                    if settings:
                        current_steps={item['step']:item for item in self.database.pipeline_steps(project_id)}
                        signatures={name:current_steps[name].get('input_hash') for name in audio_step_names
                                    if name in current_steps}
                        if len(signatures)==len(audio_step_names):
                            provenance={'source_identity':audio_source_before,'settings':settings,'steps':signatures}
                if provenance:
                    self.database.replace_observations(project_id,"AUDIO",audio_observations,source_provenance=provenance)
                else:
                    self.database.replace_observations(project_id,"AUDIO",audio_observations)

            activity_leads = []
            if options.get('activity_analysis'):
                from .activity import ActivityError
                try:
                    activity_leads = self._measure_activity(project_id, project, media, options, audio_paths,
                                                            runner, cancel, resume, completed)
                except ActivityError as error:
                    # An auxiliary measurement: the rest of the analysis continues without leads.
                    self.database.clear_activity(project_id)
                    self.database.update_status(project_id, 'UNDERSTANDING', 51,
                        '화면 변화·소리 크기 측정에 실패해 이 단서 없이 계속합니다: ' + str(error)[-300:])
            elif options.get('activity_analysis') is False:
                # Leads from an earlier run would describe a measurement the user turned off.
                self.database.clear_activity(project_id)

            if options.get("vision_analysis"):
                vision_observations = []
                vision_executable = options.get("vision_executable")
                vision_model_identity = _local_analysis_model_cache_identity(vision_executable, '--vision-model')
                chunks = self._analysis_chunks(
                    float(media["duration_sec"]),
                    options.get("analysis_chunk_sec") if (self._default_vision or vision_executable) else None,
                )
                for index, chunk in enumerate(chunks):
                    step = "VISION_ANALYSIS" if len(chunks) == 1 else f"VISION_ANALYSIS_{index:06d}"
                    progress = self._chunk_progress(51, 58, index, len(chunks))
                    vision_signature = {'vision_version':1,'command':vision_executable,'chunk':chunk,
                                        'interval':options.get('vision_interval_sec',5.0)}
                    extra_times = activity_sample_times(activity_leads, chunk,
                        float(options.get('vision_interval_sec', 5.0))) if vision_executable else []
                    if extra_times:
                        vision_signature['activity_samples'] = extra_times
                    if vision_model_identity is not None:
                        vision_signature['model_identity'] = vision_model_identity
                    vision = self._step(
                        project_id, step, "UNDERSTANDING", progress[0], progress[1], cancel, resume, completed,
                        lambda chunk=chunk, extra_times=extra_times: self._analyze_vision_chunk(
                            runner, project["file_path"], float(media["duration_sec"]),
                            float(options.get("vision_interval_sec", 5.0)), chunk, vision_executable,
                            artifact_root / "vision" / f"chunk-{index:06d}.json",
                            **({'extra_times': extra_times} if extra_times else {}),
                        ),
                        input_hash=hashlib.sha256((self._hash_context.value+json.dumps(
                            vision_signature,sort_keys=True)).encode()).hexdigest(),
                    )
                    vision_observations.extend(vision["observations"])
                self.database.replace_observations(project_id, "VISION", vision_observations)

            executable = options.get("stt_executable")
            imported = self.database.imported_transcript(project_id) if executable else None
            if executable and resume and imported and imported['source'] == (transcript_source or self._file_identity(project['file_path'])):
                self.database.update_status(project_id,'UNDERSTANDING',58,'사용자가 입력한 대사를 유지해 다음 분석에 사용합니다.')
                executable = None
            if executable and not audio_paths:
                # A source with no audio is still eligible for visual analysis.
                # Do not erase any transcript the user may have supplied.
                self.database.update_status(project_id,'UNDERSTANDING',58,
                    '원본에 오디오 트랙이 없어 음성 인식을 건너뛰고 다른 분석을 계속합니다.')
                executable = None
            if executable:
                stt_audio_paths = audio_paths
                track = options.get('stt_track_index')
                if track is not None:
                    if type(track) is not int or not 0 <= track < len(audio_paths):
                        raise ValueError('선택한 음성 인식 트랙이 원본에 없습니다.')
                    stt_audio_paths = [audio_paths[track]]
                transcript = []
                chunks = self._analysis_chunks(float(media["duration_sec"]), options.get("stt_chunk_sec"))
                for index, chunk in enumerate(chunks):
                    step = "STT" if len(chunks) == 1 else f"STT_{index:06d}"
                    progress = self._chunk_progress(45, 58, index, len(chunks))
                    stt = self._step(
                        project_id, step, "UNDERSTANDING", progress[0], progress[1], cancel, resume, completed,
                        lambda chunk=chunk, index=index: self._transcribe_chunk(
                            runner, executable, stt_audio_paths, float(media["duration_sec"]),
                            artifact_root / "stt" / f"chunk-{index:06d}", options.get("language"), chunk,
                            len(chunks) > 1,
                        ),
                    )
                    transcript.extend([{**s, 'track_index': track} for s in stt['segments']] if track is not None else stt['segments'])
                transcript.sort(key=lambda item: (item["start_sec"], item["track_index"]))
                speaker_executable = options.get('speaker_executable')
                if speaker_executable and transcript:
                    request = speaker_request(transcript)
                    speaker_identity = (speaker_model_identity(speaker_executable)
                                        or {'uncacheable_run': uuid.uuid4().hex})
                    speaker_signature = {
                        'version': 'speaker-groups-v1', 'command': speaker_executable,
                        'model_identity': speaker_identity, 'segments': request,
                        'source_audio': [source_file_identity(audio_paths[track]) for track in
                                         sorted({item['track_index'] for item in request})]}
                    speaker_hash = hashlib.sha256((self._hash_context.value + json.dumps(
                        speaker_signature, sort_keys=True, ensure_ascii=False, default=str)).encode()).hexdigest()
                    speakers = self._step(
                        project_id, "SPEAKERS", "UNDERSTANDING", 57, 58, cancel, resume, completed,
                        lambda transcript=transcript: assign_speakers(
                            speaker_executable, audio_paths, transcript, artifact_root / "speakers", runner),
                        input_hash=speaker_hash,
                    )
                    transcript = apply_speaker_tags(transcript, speakers['tags'])
                if transcript_source is not None:
                    if self._file_identity(project['file_path']) != transcript_source:
                        raise ValueError('대사 분석 중 원본 영상이 변경되어 결과를 저장할 수 없습니다. 원본을 확인한 뒤 다시 실행하세요.')
                    self.database.replace_transcript(project_id, transcript, source_identity=transcript_source,
                                                     expected_import=imported)
                else:
                    self.database.replace_transcript(project_id, transcript, expected_import=imported)

            understanding_ranges = []
            understanding_executable = options.get("understanding_executable")
            if understanding_executable:
                understanding_model_identity = _local_analysis_model_cache_identity(understanding_executable, '--ollama-model')
                analysis = self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context"))
                coarse = [item for item in analysis["scan_windows"] if item["pass_kind"] == "COARSE"]
                memory, summaries = {}, []
                for index, window in enumerate(coarse):
                    progress = self._chunk_progress(58, 66, index, len(coarse))
                    selected_timeline = _understanding_window_timeline(
                        analysis['timeline'], window, bool(options.get('vision_analysis')),
                        bool(options.get('audio_analysis') and audio_paths),
                        exclude_all_vision=options.get('vision_analysis') is False)
                    understanding_signature={
                        'version':4,'command':understanding_executable,'window':window,
                        'timeline':selected_timeline,'memory':memory}
                    if understanding_model_identity is not None:
                        understanding_signature['model_identity'] = understanding_model_identity
                    understanding_hash=hashlib.sha256((self._hash_context.value+json.dumps(
                        understanding_signature,sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
                    understood = self._step(
                        project_id, f"UNDERSTANDING_{index:06d}", "UNDERSTANDING",
                        progress[0], progress[1], cancel, resume, completed,
                        lambda index=index, window=window, memory=memory, selected_timeline=selected_timeline:
                            self._invoke(
                                self.understand_window, self._default_understand_window, runner,
                                understanding_executable, window, selected_timeline, memory,
                                artifact_root / "understanding" / f"window-{index:06d}.json",
                            ),
                        input_hash=understanding_hash,
                    )
                    memory = understood["memory"]
                    understanding_ranges.extend(understood["precision_ranges"])
                    summaries.append({**window, "summary": understood["summary"], "memory": memory,
                                      "precision_ranges": understood["precision_ranges"]})
                self.database.replace_understanding_windows(project_id, summaries)

            precision_policy = options.get("precision_policy")
            signal_ranges = []
            if precision_policy:
                analysis = self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context"))
                precision_inputs = [item for item in analysis['observations']
                                    if item.get('modality') not in ('AUDIO','VISION') or
                                    (item.get('modality') == 'VISION' and options.get('vision_analysis')
                                     and not str(item.get('kind','')).startswith('PRECISION_'))]
                precision_inputs.extend(_current_audio_discovery_observations(
                    analysis['observations'], bool(options.get('audio_analysis') and audio_paths), False))
                precision_hash = hashlib.sha256((self._hash_context.value + json.dumps(
                    ['precision-plan-current-signals-v2',analysis['transcript'],precision_inputs,precision_policy],
                    sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
                precision = self._step(
                    project_id, "PRECISION_PLAN", "UNDERSTANDING", 67, 69, cancel, resume, completed,
                    lambda: {"ranges": select_precision_ranges(
                        float(media["duration_sec"]), analysis["transcript"], precision_inputs, precision_policy,
                    )},
                    input_hash=precision_hash,
                )
                signal_ranges = precision["ranges"]
            selected_ranges = understanding_ranges + signal_ranges
            combined_ranges = list(options.get("precision_ranges") or []) + selected_ranges
            if combined_ranges:
                self.database.replace_scan_windows(project_id, [window.__dict__ for window in build_scan_plan(
                    float(media["duration_sec"]), float(options.get("coarse_window_sec", 300)), combined_ranges,
                )])
            if options.get("precision_analysis") and selected_ranges:
                detailed = self._step(
                    project_id, "PRECISION_ANALYSIS", "UNDERSTANDING", 70, 75, cancel, resume, completed,
                    lambda: self._invoke(self.analyze_precision, self._default_precision, runner,
                        project["file_path"], [path for path in audio_paths if Path(path).is_file()],
                        float(media["duration_sec"]), selected_ranges,
                        audio_window_sec=float(options["precision_audio_window_sec"]),
                        vision_interval_sec=float(options["precision_vision_interval_sec"]),
                    ),
                )
                self.database.replace_precision_observations(project_id, detailed["observations"])

            discovery_executable = options.get("discovery_executable")
            if discovery_executable:
                from . import discovery_state
                discovery_input, discovery_hash, discovery_guard = discovery_state.discovery_request(
                    self.database,project_id,options.get('_run_editing_context'),self._hash_context.value)
                previous = completed.get('CONTENT_DISCOVERY') or {}
                previous_output = previous.get('output') or {}
                old_manifest = previous_output.get('manifest') or {}
                with self.database.connect() as connection:
                    applied_discovery = discovery_state.read_state(connection,project_id)
                if (not applied_discovery and previous and not previous_output.get('discovery_guard')
                        and (old_manifest.get('events') or old_manifest.get('candidates'))
                        and (discovery_input['events'] or discovery_input['candidates'])):
                    self.database.update_status(project_id,'EVALUATING',100,
                        '이전 버전에서 만든 사건과 후보의 출처를 확인할 수 없어 보존했습니다. '
                        '새 발견 결과가 필요하면 같은 방송을 새 프로젝트로 가져오세요.')
                    return
                same_application = (applied_discovery and applied_discovery.get('input_hash') == discovery_hash
                                    and applied_discovery['result'] == discovery_state.digest(old_manifest))
                discovery_resume = bool(resume and (same_application or old_manifest.get('episodes')
                                        or previous_output.get('discovery_guard') == discovery_guard))
                def discover_current():
                    result = self._invoke(self.discover,self._default_discover,runner,discovery_executable,
                                          discovery_input,artifact_root / 'discovery',float(media['duration_sec']))
                    return {**result,'discovery_guard':discovery_guard}
                discovered = self._step(
                    project_id, "CONTENT_DISCOVERY", "DISCOVERING", 76, 82, cancel, discovery_resume, completed,
                    discover_current,input_hash=discovery_hash,
                )
                discovery_validation = {'discovery_validation':{
                    'source_signature':self._hash_context.value,'input_hash':discovery_hash,
                    'guard':discovered['discovery_guard'],'cached':bool(discovery_resume and previous
                        and self._checkpoint_usable('CONTENT_DISCOVERY',previous,discovery_hash))},
                    'editing_context':options.get('_run_editing_context')}
                # Older injected combined producers can also return episodes.
                # The external discovery interchange only returns events and candidates.
                discovered_result=apply_stage_manifest('CONTENT_DISCOVERY',discovered['manifest'],discovery_hash,
                    planning_validation=discovery_validation if not discovered['manifest'].get('episodes') else None)
                if discovered_result['mode'] in ('legacy_uncertain','discovery_review'):
                    self.database.update_status(project_id,'EVALUATING',100,
                        '새 콘텐츠 발견 결과가 기존 사건·후보 또는 검토한 편집과 겹치거나 달라 자동으로 합칠 수 없습니다. '
                        '기존 프로젝트를 보존했습니다. 같은 방송을 새 프로젝트에서 분석해 새 결과를 사용할 수 있습니다.')
                    return

            # Discovery can legitimately produce no candidates. A separate
            # producer or imported manifest can still find/contain content,
            # so only terminate when neither independent path will run.
            independent_producer = bool(options.get('producer_executable'))
            independent_manifest = bool(options.get('manifest_path') and not options.get('planner_executable'))
            if discovery_executable and not (independent_producer or independent_manifest):
                discovered_input=self.database.analysis_input(project_id,editing_context=options.get('_run_editing_context'))
                if not discovered_input['candidates']:
                    has_material=bool(discovered_input.get('events') or discovered_input.get('episodes'))
                    self.database.update_status(project_id,'EVALUATING' if has_material else 'NO_CONTENT',100,
                        '발견된 후보가 없어 기존 사건과 영상을 보존했습니다. 내용을 확인해 주세요.' if has_material
                        else '제작할 콘텐츠가 없습니다.')
                    return

            retrieval_executable = options.get("retrieval_executable")
            if retrieval_executable:
                retrieval_input = self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context"))
                if not retrieval_input["candidates"]:
                    if not (independent_producer or independent_manifest):
                        raise ValueError("장면 검색을 실행하려면 콘텐츠 후보가 먼저 필요합니다.")
                    self.database.update_status(project_id,'PLANNING',83,
                        '검색할 후보가 없어 장면 검색을 건너뛰고 다음 제작 경로를 계속합니다.')
                else:
                    retrieval_input,retrieval_signature=scene_retrieval_input(retrieval_input,retrieval_executable)
                    retrieval_hash=hashlib.sha256((self._hash_context.value+retrieval_signature).encode()).hexdigest()
                    retrieved = self._step(
                        project_id, "SCENE_RETRIEVAL", "PLANNING", 83, 87, cancel, resume, completed,
                        lambda: self._invoke(
                            self.retrieve, self._default_retrieve, runner,
                            retrieval_executable, retrieval_input, artifact_root / "retrieval",
                            float(media["duration_sec"]),
                        ), input_hash=retrieval_hash,
                    )
                    self.database.replace_retrieved_scenes(project_id,retrieved["scenes"],
                        expected_signature=retrieval_signature,executable=retrieval_executable,
                        editing_context=options.get('_run_editing_context'))

            planner_executable = options.get("planner_executable")
            producer_executable = options.get("producer_executable")
            builtin_producer = bool(producer_executable) and any(
                str(arg).replace('\\', '/').endswith('backend/local_ai.py') for arg in producer_executable)
            if builtin_producer and options.get('vision_analysis') is False:
                # A saved content-model command may still include the previous
                # vision model after the user disables visual analysis. Do not
                # let it inspect more frames or interpret stale saved frames.
                cleaned=[]; skip=False
                for arg in producer_executable:
                    if skip:
                        skip=False
                    elif arg in ('--vision-model','--ffmpeg'):
                        skip=True
                    else:
                        cleaned.append(arg)
                producer_executable=cleaned
            if planner_executable and producer_executable:
                raise ValueError("planner_executable과 producer_executable은 동시에 사용할 수 없습니다.")
            if planner_executable:
                planning_source=self.database.analysis_input(project_id,editing_context=options.get('_run_editing_context'))
                planning_input,planning_signature=dynamic_planning_input(planning_source,planner_executable)
                planning_guard=dynamic_planning_existing_guard(planning_source)
                planning_hash=hashlib.sha256((self._hash_context.value+planning_signature).encode()).hexdigest()
                planned = self._step(
                    project_id, "DYNAMIC_PLANNING", "PLANNING", 88, 94, cancel, resume, completed,
                    lambda: self._invoke(
                        self.plan, self._default_plan, runner,
                        planner_executable, planning_input,
                        artifact_root / "planning", float(media["duration_sec"]),
                    ), input_hash=planning_hash,
                )
                planned_result=apply_stage_manifest('DYNAMIC_PLANNING',planned['manifest'],planning_hash,
                    record_planning_version=True,planning_validation={
                        'expected_planning_signature':planning_signature,
                        'expected_planning_existing_guard':planning_guard,
                        'planning_executable':planner_executable,
                        'editing_context':options.get('_run_editing_context')})
                options=final_manifest_options(planned_result,planned['manifest'],options)
                if options is None:return
            manifest_path = options.get("manifest_path")
            if producer_executable:
                producer_input = self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context"))
                # The category request ('auto' = the producer estimates) and the categories it may use.
                producer_input.update(self._content_type_input(options))
                producer_hash = self._hash_context.value
                if discovery_executable:
                    producer_hash = discovery_state.digest([producer_hash,discovery_hash,discovered['manifest']])
                if builtin_producer:
                    if options.get('vision_analysis') is False:
                        producer_input['observations']=[item for item in producer_input.get('observations',[])
                            if item.get('modality')!='VISION']
                        producer_input['timeline']=[item for item in producer_input.get('timeline',[])
                            if item.get('modality')!='VISION']
                        current_builtin_understanding=bool(understanding_executable) and any(
                            str(arg).replace('\\','/').endswith('backend/local_ai.py')
                            for arg in understanding_executable)
                        if not current_builtin_understanding and producer_input.get('understanding_windows'):
                            # Old summaries do not record which sentences came
                            # from images. Do not guess which parts are safe.
                            producer_input['understanding_windows']=[]
                            producer_input['understanding_context_exclusion']=(
                                '화면 분석을 꺼서 출처를 구분할 수 없는 이전 장기 이해 요약을 사용하지 않았습니다. '
                                '이 요약의 대사·소리 맥락도 함께 제외되며 저장 자료는 유지됩니다.')
                            self.database.update_status(project_id,'PLANNING',88,
                                producer_input['understanding_context_exclusion'])
                    # Source observations remain stored for review, but only
                    # audio from analysis performed for this run is fed into
                    # new event discovery. Old DB rows may belong to an older source.
                    producer_input['audio_discovery_observations']=_current_audio_discovery_observations(
                        producer_input.get('observations',[]),bool(options.get('audio_analysis') and audio_paths),
                        bool(options.get('precision_analysis') and selected_ranges))
                    # Upgrade only planning; completed speech/analysis keeps its original hash.
                    producer_hash = hashlib.sha256((producer_hash + ':longform-edit-v32-joint-order:' +
                        json.dumps([producer_executable, _local_producer_model_cache_identity(producer_executable)],
                                   sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
                    # The new search runs after topic planning and can discover
                    # source dialogue absent from an older producer result.
                    producer_hash=hashlib.sha256((producer_hash+':topic-source-retrieval-v1').encode()).hexdigest()
                    if producer_input['audio_discovery_observations']:
                        if (any(item.get('kind')=='AUDIO_TEXT_SIMILARITY' for item in producer_input['audio_discovery_observations'])
                                and (producer_input.get('transcript') or any(item.get('modality')=='VISION'
                                     for item in producer_input.get('observations',[])))):
                            producer_hash=hashlib.sha256((producer_hash+':sound-source-grounding-v1').encode()).hexdigest()
                        # Only projects with audio observations need the new
                        # contextual discovery; keep unrelated checkpoints.
                        producer_hash=hashlib.sha256((producer_hash+':discovery-audio-context-v1').encode()).hexdigest()
                        if producer_input.get('transcript'):
                            # Only speech editing with current sound evidence
                            # changed; existing STT checkpoints stay valid.
                            producer_hash=hashlib.sha256((producer_hash+':dialogue-audio-context-v1').encode()).hexdigest()
                    if ('--vision-model' in producer_executable and any(
                            item.get('modality')=='VISION' for item in producer_input.get('observations',[]))):
                        if producer_input.get('production_patterns') and not producer_input.get('transcript'):
                            producer_hash=hashlib.sha256((producer_hash+':visual-reference-planning-v1').encode()).hexdigest()
                        # Rebuild visual candidates from the saved model response;
                        # different hypotheses can now share source frames.
                        producer_hash=hashlib.sha256((producer_hash+':visual-shared-hypotheses-v1').encode()).hexdigest()
                        # Compare speech/visual candidate relationships before
                        # topic selection; reuse unaffected analysis checkpoints.
                        producer_hash=hashlib.sha256((producer_hash+':mixed-candidate-association-v1').encode()).hexdigest()
                        # Joint selection needs new planning only when this run
                        # actually has visual input; unrelated speech-only runs
                        # keep their previous producer checkpoints.
                        producer_hash=hashlib.sha256((producer_hash+':joint-speech-visual-selection-v2').encode()).hexdigest()
                        if options.get('vision_analysis') and producer_input['audio_discovery_observations']:
                            # Only joint vision/audio planning changed; don't
                            # invalidate STT or projects without current audio.
                            producer_hash=hashlib.sha256((producer_hash+':joint-audio-context-v1').encode()).hexdigest()
                    selected_effect_style = producer_input.get('editing_style') or {}
                    if selected_effect_style and any(example.get('reviewed_dialogue_reuse')
                            for example in producer_input.get('reviewed_editing_examples', [])):
                        producer_hash=hashlib.sha256((producer_hash+':reviewed-dialogue-reuse-v1').encode()).hexdigest()
                    from .local_ai import has_renderable_style
                    if has_renderable_style(
                            selected_effect_style, producer_input.get('reviewed_editing_examples', [])):
                        # Effect-plan changes invalidate only this producer result, not
                        # transcription or completed output from unrelated styles.
                        from .local_ai import editing_style_signature, source_frame_rate
                        producer_hash = hashlib.sha256((producer_hash + ':effect-plan:' +
                            editing_style_signature(selected_effect_style,
                                producer_input.get('reviewed_editing_examples', []),source_frame_rate(producer_input))).encode()).hexdigest()
                producer_hash = hashlib.sha256((producer_hash + json.dumps({
                    # The source file can be unchanged while a transcript is
                    # corrected in the app. Planning must use the corrected
                    # words and timings rather than a previously saved edit.
                    'project': producer_input.get('project'),
                    'transcript': producer_input.get('transcript', []),
                    'editing_style': producer_input.get('editing_style'),
                    'reviewed_editing_examples': producer_input.get('reviewed_editing_examples', []),
                    'production_patterns': producer_input.get('production_patterns', []),
                    **({'channel_strategy_v1':producer_input['production_strategy']}
                       if producer_input.get('production_strategy') else {}),
                    'understanding_windows': producer_input.get('understanding_windows', []),
                    'observations':producer_input.get('observations',[]),
                    # The stored rows can stay identical while only a different
                    # subset is eligible for the current source-analysis run.
                    # Cache the actual evidence sent to the producer as well.
                    'audio_discovery_observations':producer_input.get('audio_discovery_observations'),
                    'audio_discovery_exclusion_reason':producer_input.get('audio_discovery_exclusion_reason'),
                    'understanding_context_exclusion':producer_input.get('understanding_context_exclusion'),
                    **({'activity_leads':producer_input['activity_leads']} if producer_input.get('activity_leads') else {}),
                    **({'activity_spans':producer_input['activity_spans']} if 'activity_spans' in producer_input else {}),
                    **({'content_type':[producer_input['content_type'],producer_input['content_categories'],
                                        'content-type-v2']}
                       if producer_input.get('content_type') else {}),
                }, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
                produced = self._step(
                    project_id, "AI_PRODUCER", "PLANNING", 88, 94, cancel, resume, completed,
                    lambda: self._invoke(self.produce, self._default_producer, runner,
                                         producer_executable, producer_input,
                                         artifact_root / "producer", float(media["duration_sec"])),
                    input_hash=producer_hash,
                )
                manifest=produced['manifest']
                self._record_content_type(project_id, manifest)
                if producer_input.get('understanding_context_exclusion'):
                    for episode in manifest.get('episodes',[]):
                        episode.setdefault('metadata',{})['understanding_context_exclusion'] = (
                            producer_input['understanding_context_exclusion'])
                applied=apply_stage_manifest('AI_PRODUCER',manifest,producer_hash)
                if (producer_input.get('understanding_context_exclusion') and not manifest.get('episodes')
                        and applied['mode'] != 'legacy_uncertain'):
                    self.database.update_status(project_id,'EVALUATING',100,
                        '새 영상은 없지만 출처를 확인할 수 없는 장기 이해 요약을 제외해 콘텐츠 없음으로 확정하지 않았습니다.')
                    return
                options=final_manifest_options(applied,manifest,options)
                if options is None:return
            elif manifest_path and not planner_executable:
                manifest = self._step(
                    project_id, "ANALYSIS_IMPORT", "DISCOVERING", 88, 94, cancel, resume, completed,
                    lambda: json.loads(Path(manifest_path).expanduser().resolve().read_text(encoding="utf-8")),
                )
                imported=apply_stage_manifest('ANALYSIS_IMPORT',manifest,self._hash_context.value)
                options=final_manifest_options(imported,manifest,options)
                if options is None:return
            elif not planner_executable and not discovery_executable and not retrieval_executable:
                self.database.update_status(
                    project_id, "UNDERSTANDING", 58 if executable else 42,
                    "전처리 파이프라인 완료 · 장기 방송 이해 AI 결과를 기다립니다.",
                )
            pacing_executable = options.get("pacing_executable")
            pacing_input=None;pacing_hash=None
            # If a prior pacing attempt stopped before its atomic application,
            # it is safe to retry only when the full episode input still hashes
            # identically. Any user edit or changed settings keeps it on hold.
            if pacing_executable and not new_episode_ids and reused_episode_ids:
                prior=steps.get('SMART_PACING')
                available={item['episode_id'] for item in self.database.list_episodes(project_id)}
                targets=reused_episode_ids & available
                already=(self.database.pacing_application(project_id,prior.get('input_hash')) if prior else None)
                if prior and targets and already is None:
                    candidate=self.database.analysis_input(project_id,editing_context=options.get('_run_editing_context'))
                    candidate={**candidate,'episodes':[item for item in candidate['episodes'] if item['episode_id'] in targets]}
                    candidate_hash=hashlib.sha256((self._hash_context.value+json.dumps(
                        ['pacing-full-input-v1',pacing_executable,candidate],sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
                    if prior.get('input_hash')==candidate_hash:
                        new_episode_ids=set(targets);pacing_input=candidate;pacing_hash=candidate_hash
            if pacing_executable and new_episode_ids:
                if pacing_input is None:
                    pacing_input=self.database.analysis_input(project_id,editing_context=options.get('_run_editing_context'))
                    pacing_input={**pacing_input,'episodes':[item for item in pacing_input['episodes']
                        if item['episode_id'] in new_episode_ids]}
                    pacing_hash=hashlib.sha256((self._hash_context.value+json.dumps(
                        ['pacing-full-input-v1',pacing_executable,pacing_input],sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
                paced = self._step(
                    project_id, "SMART_PACING", "PLANNING", 95, 97, cancel, resume, completed,
                    lambda: self._invoke(
                        self.pace, self._default_pace, runner,
                        pacing_executable, pacing_input, artifact_root / "pacing",
                    ),
                    input_hash=pacing_hash,
                )
                if any(item.get('episode_id') not in new_episode_ids for item in paced['decisions']):
                    raise ValueError('새 영상 이외의 페이싱 결과는 적용할 수 없습니다. 기존 영상은 보존됩니다.')
                self.database.apply_pacing_decisions(project_id,paced['decisions'],
                    application_hash=pacing_hash,episode_ids=sorted(new_episode_ids),
                    pacing_executable=pacing_executable,expected_episodes=pacing_input['episodes'],
                    expected_input=pacing_input,editing_context=options.get('_run_editing_context'))
            elif pacing_executable:
                existing_status=self.database.get_project(project_id)['status']
                previous_pacing=completed.get('SMART_PACING')
                pacing_applied=(self.database.pacing_application(project_id,previous_pacing.get('input_hash'))
                                if previous_pacing else None)
                available={item['episode_id'] for item in self.database.list_episodes(project_id)}
                current_targets=reused_episode_ids & available
                if (pacing_applied is not None and pacing_applied['executable']==pacing_executable
                        and current_targets and set(pacing_applied['episode_ids']) & available == current_targets):
                    self.database.update_status(project_id,'PLANNING',97,
                        '완료된 페이싱을 확인했습니다. 기존 영상의 편집을 다시 변경하지 않고 계속합니다.')
                else:
                    self.database.update_status(project_id,'NO_CONTENT' if existing_status=='NO_CONTENT' else 'EVALUATING',100,
                        '기존 영상의 페이싱을 변경하지 않았습니다. 이전 페이싱 작업이 완료됐는지 확인할 수 없어 후속 제작을 보류합니다.')
                    return
            if options.get("render"):
                render_result = self._render_project(project_id, project, media, options, artifact_root, runner, cancel, resume, completed)
                if isinstance(render_result, dict) and (render_result.get('no_content') or render_result.get('review_pending')):
                    return
                if isinstance(render_result, dict) and render_result.get('rejected') and not render_result.get('saved'):
                    self.database.update_status(project_id, 'EVALUATING', 100,
                        '기본 편집 검토에서 제작할 내용을 확정하지 못했습니다. 후보별 검토 이유를 확인하세요.')
                    return
            packaging_executable = options.get("packaging_executable")
            if packaging_executable:
                episodes = self.database.list_episodes(project_id)
                missing_outputs = [item["episode_id"] for item in episodes
                                   if not item.get("output_mp4_path") or not Path(item["output_mp4_path"]).is_file()]
                if missing_outputs:
                    raise ValueError("패키징 전에 모든 에피소드 렌더가 필요합니다: " + ", ".join(missing_outputs))
                packaging = self._step(
                    project_id, "PACKAGING_PLAN", "PACKAGED", 98, 99, cancel, resume, completed,
                    lambda: self._invoke(
                        self.generate_packages, self._default_generate_packages, runner,
                        packaging_executable, self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context")), artifact_root / "packaging",
                    ),
                )
                package_root = Path(options.get("package_output_directory") or artifact_root / "packages").resolve()
                for index, item in enumerate(packaging["packages"]):
                    episode_id = item["episode_id"]
                    episode = self.database.get_episode(episode_id)
                    output = package_root / episode_id
                    packaged = self._step(
                        project_id, f"PACKAGE_{episode_id}", "PACKAGED",
                        *self._chunk_progress(99, 100, index, len(packaging["packages"])), cancel, resume, completed,
                        lambda item=item, episode=episode, output=output: self._invoke(
                            self.package_episode, self._default_package_episode, runner,
                            item["metadata"], episode["output_mp4_path"], item["thumbnail_timestamps"], output,
                        ),
                    )
                    thumbnails = packaged.get("thumbnails", [])
                    self.database.set_episode_package(
                        episode_id, item["metadata"], thumbnails[0] if thumbnails else None,
                    )
            if (options.get("render") or packaging_executable) and self.database.list_episodes(project_id):
                self.database.update_status(project_id, "REVIEW_PENDING", 100,
                                            "영상과 패키징 준비 완료 · 사람 검수를 기다립니다.")
        except PipelineCancelled:
            self.database.update_status(project_id, "QUEUED", 0, "사용자 요청으로 분석을 취소했습니다. 재개할 수 있습니다.")
        except Exception as error:
            self.database.fail_project(project_id, str(error))

    def _ensure_basic_edit(self, project_id, episode, transcript, options, root, runner, cancel, frame_rate=None):
        metadata = episode.get('metadata') or {}
        previous=episode.get('output_mp4_path')
        destination=options.get('render_output_directory')
        if (options.get('only_incomplete') and episode.get('render_status')=='COMPLETE'
                and previous and destination and Path(previous).is_file()
                and Path(previous).resolve()==(Path(destination).resolve()/f"{episode['episode_id']}.mp4")):
            return {**episode,'_skip_completed_effect_replan':True}
        from .editing_styles import selected_style, execution_style
        from .local_ai import editing_style_signature, effect_timeline_signature
        if "_run_editing_context" in options:
            style, examples = options["_run_editing_context"]
        else:
            style = selected_style(self.database, project_id)
            examples = self.database.reviewed_editing_examples(style)
        style_matches = (metadata.get('editing_style_signature') == editing_style_signature(style, examples, frame_rate)
            or (not style and not examples and not metadata.get('editing_style_signature') and not metadata.get('style_name')
                and not metadata.get('style_edit_plan')))
        guarded_restyle = False
        effect_cuts = None
        if metadata.get('style_edit_plan'):
            effect_cuts=self.database.get_timeline(episode['episode_id'])
            if metadata.get('style_effect_timeline_signature') != effect_timeline_signature(effect_cuts):
                # A different, explicitly selected style needs the existing
                # restyle workflow, not the old style's effects-only workflow.
                # Allow it only when there is no user output, review or earlier
                # edit history to replace; recheck that state when committing.
                guarded_restyle = (not style_matches and not episode.get('output_mp4_path')
                    and episode.get('render_status') != 'COMPLETE' and episode.get('review_status') == 'PENDING'
                    and 'previous_timeline' not in metadata and not metadata.get('previous_output_mp4_path'))
            if (metadata.get('style_effect_timeline_signature') != effect_timeline_signature(effect_cuts)
                    and not guarded_restyle):
                previous=episode.get('output_mp4_path')
                destination=options.get('render_output_directory')
                if (style_matches and options.get('only_incomplete') and episode.get('render_status')=='COMPLETE'
                        and previous and destination and Path(previous).is_file()
                        and Path(previous).resolve()==(Path(destination).resolve()/f"{episode['episode_id']}.mp4")):
                    # The requested action explicitly leaves completed videos
                    # untouched. Do not make an old plan look newly rendered.
                    return {**episode,'_skip_completed_effect_replan':True}
                if (not style_matches or episode.get('output_mp4_path') or episode.get('render_status')=='COMPLETE'
                        or episode.get('review_status')!='PENDING'):
                    raise ValueError('컷 변경 전의 효과 계획을 확인할 수 없어 제작을 보류합니다. 기존 영상과 검토는 보존됩니다.')
                if not any(cut.get('pacing_mode')!='CUT' for cut in effect_cuts):
                    raise ValueError('남은 컷이 없어 효과를 다시 기획하지 않았습니다. 기존 편집은 보존됩니다.')
                command=options.get('producer_executable') or []
                if '--ollama-model' not in command or command.index('--ollama-model')+1>=len(command):
                    raise ValueError('컷이 변경되어 효과를 다시 기획해야 합니다. 내용 분석 모델을 설정하세요.')
                model=command[command.index('--ollama-model')+1]
                directory=root/'basic-edit'/episode['episode_id'];directory.mkdir(parents=True,exist_ok=True)
                identity=uuid.uuid4().hex
                request=directory/f'.effects-{identity}-input.json';output=directory/f'.effects-{identity}-output.json'
                preserved={'timeline':effect_cuts,'metadata':metadata}
                try:
                    request.write_text(json.dumps({'effects_only_episode':preserved,'transcript':transcript,
                        'editing_style':execution_style(style),'reviewed_editing_examples':examples,
                        'frame_rate':frame_rate},ensure_ascii=False),encoding='utf-8')
                    self.database.update_status(project_id,'PLANNING',96,'변경된 컷에 맞춰 음악과 화면 효과만 다시 기획합니다.')
                    result=runner([command[0],'-X','utf8',str(Path(__file__).with_name('episode_edit_worker.py')),
                        '--input',str(request),'--output',str(output),'--ollama-model',model],
                        capture_output=True,text=True,encoding='utf-8',errors='replace',check=False)
                    self._check_cancel(cancel)
                    if result.returncode or not output.is_file():
                        raise ValueError('효과 재기획을 완료하지 못했습니다. 기존 편집은 보존됩니다. '+(result.stderr or '')[-1500:])
                    edited=json.loads(output.read_text(encoding='utf-8'))
                    replacement=edited.get('episode') if isinstance(edited,dict) else None
                    new_meta=replacement.get('metadata') if isinstance(replacement,dict) else None
                    if (not isinstance(edited,dict) or edited.get('decision')!='EFFECTS_REPLANNED' or not isinstance(new_meta,dict)
                            or new_meta.get('editing_style_signature')!=editing_style_signature(style,examples,frame_rate)
                            or new_meta.get('style_effect_timeline_signature')!=effect_timeline_signature(effect_cuts)):
                        raise ValueError('새 효과 계획의 기준을 확인하지 못했습니다. 기존 편집은 보존됩니다.')
                    self.database.replace_pending_episode_effects(episode['episode_id'],episode,effect_cuts,replacement)
                finally:
                    request.unlink(missing_ok=True);output.unlink(missing_ok=True)
                return self.database.get_episode(episode['episode_id'])
        # Earlier mixed edits predate joint ordering. Revisit only those with
        # recoverable visual evidence, keeping unrelated existing edits intact.
        joint_order_pending = False
        if (metadata.get('mixed_visual_insertions') and not metadata.get('mixed_sequence_review')
                and not (options.get('only_incomplete') and episode.get('render_status') == 'COMPLETE')):
            from .episode_edit_worker import mixed_replan_material
            joint_order_pending = mixed_replan_material(metadata) is not None
        if (not joint_order_pending and metadata.get('basic_edit_version') == 4 and metadata.get('edit_decisions')
                and (metadata.get('editorial_review') or {}).get('decision') == 'APPROVE' and style_matches):
            return episode
        # A style change or a missing edit review can otherwise silently reset
        # an already rendered or reviewed episode. Separate versions are not
        # available yet, so leave the existing result untouched.
        if (episode.get('output_mp4_path') or episode.get('render_status')=='COMPLETE'
                or episode.get('review_status') not in (None,'PENDING')
                or 'previous_timeline' in metadata or metadata.get('previous_output_mp4_path')):
            raise ValueError('기존 영상 또는 검토 이력이 있어 재편집을 보류합니다. 기존 결과를 보존하며 별도 버전 제작은 아직 지원하지 않습니다.')
        guarded_restyle = True
        command = options.get('producer_executable') or []
        if ('--ollama-model' not in command or command.index('--ollama-model') + 1 >= len(command)):
            raise ValueError('이 후보는 기본 편집 전입니다. 실행 환경에서 내용 분석 모델을 선택하세요.')
        model = command[command.index('--ollama-model') + 1]
        cuts = self.database.get_timeline(episode['episode_id'])
        if effect_cuts is not None and cuts != effect_cuts:
            raise ValueError('편집법 적용 중 컷이 변경되어 기존 편집을 보존합니다. 다시 시도하세요.')
        def save_edit(result):
            if guarded_restyle:
                self.database.replace_episode_edit(episode['episode_id'], result,
                    expected_episode=episode, expected_cuts=cuts)
            else:
                self.database.replace_episode_edit(episode['episode_id'], result)
        visual_only=metadata.get('analysis_modality')=='visual_only'
        current_mixed=bool(metadata.get('mixed_visual_insertions') or metadata.get('mixed_timeline'))
        historical_visual=(metadata.get('mixed_style_reapply') or {}).get('reference_visual_evidence')
        mixed=current_mixed or bool(metadata.get('mixed_visual_support')) or bool(historical_visual)
        from .episode_edit_worker import (candidate_context, candidate_chapters, longform_context,
                                          validate_mixed_timeline, validate_mixed_support, mixed_replan_material)
        if current_mixed:
            validate_mixed_timeline(metadata, cuts)
        if metadata.get('mixed_visual_support'):
            validate_mixed_support(metadata, cuts)
        composition = metadata.get('composition_mode') or ('longform' if episode.get('target_type') == 'LONG' else 'highlight')
        replan_mixed = mixed and mixed_replan_material(metadata) is not None
        if mixed and not current_mixed and not replan_mixed:
            raise ValueError('기존 화면의 관찰 근거가 올바르지 않아 재기획할 수 없습니다. 기존 영상은 보존됩니다.')
        speech_cuts = ([cut for cut, source in zip(cuts, metadata['mixed_timeline']) if source['kind']=='speech']
                       if replan_mixed and current_mixed else cuts)
        rows, context_cuts = ((transcript,cuts) if mixed and not replan_mixed else ([],cuts) if visual_only else longform_context(transcript, speech_cuts, metadata) if composition == 'longform'
                              else candidate_context(transcript, cuts))
        chapters = candidate_chapters(metadata, transcript, rows) if composition == 'longform' and not visual_only and (not mixed or replan_mixed) else []
        directory = root / 'basic-edit' / episode['episode_id']
        directory.mkdir(parents=True, exist_ok=True)
        request, output = directory / 'input.json', directory / 'output.json'
        if guarded_restyle:
            identity=uuid.uuid4().hex
            request,output=directory/f'.restyle-{identity}-input.json',directory/f'.restyle-{identity}-output.json'
        preserved_episode = {'timeline':cuts, 'metadata':metadata,
            'target_type':episode.get('target_type') or ('LONG' if composition == 'longform' else 'SHORTS'),
            'planned_duration_sec':sum(cut['source_end_sec']-cut['source_start_sec']
                                       for cut in cuts if cut.get('pacing_mode') != 'CUT')}
        request.write_text(json.dumps({'transcript': rows, 'timeline': context_cuts,
            **({'visual_episode':preserved_episode} if visual_only else {}),
            **({'mixed_episode':preserved_episode} if mixed else {}),
            **({'replan_mixed':True, 'source_transcript':transcript} if replan_mixed else {}),
            'composition_mode': composition, 'chapter_plan': chapters, 'frame_rate':frame_rate,
            'context': (metadata.get('editorial_review') or {}).get('grounded_context') or metadata.get('required_context', ''),
            'editing_style': execution_style(style),
            'reviewed_editing_examples': examples,
            **({'activity_spans': spans} if isinstance(spans := self.database.activity_spans(project_id), dict) else {}),
            'visual_evidence': metadata.get('visual_evidence', []),
            'production_knowledge': metadata.get('production_knowledge',[]),
            'title': episode.get('metadata', {}).get('title', '선택한 사건')}, ensure_ascii=False), encoding='utf-8')
        output.unlink(missing_ok=True)
        self.database.update_status(project_id, 'PLANNING', 96, '선택한 후보의 불필요한 대사를 정리하고 맥락을 검토합니다.')
        if replan_mixed:self.database.update_status(project_id,'PLANNING',96,'선택한 편집법으로 대사·화면 구성과 연결을 다시 검토합니다.')
        elif mixed:self.database.update_status(project_id,'PLANNING',96,'기존 대사·화면 컷을 유지하고 선택한 편집법의 효과를 다시 적용합니다.')
        elif visual_only:self.database.update_status(project_id,'PLANNING',96,'선택한 편집법을 시각 편집 구간에 적용합니다.')
        try:
            result = runner([command[0], '-X', 'utf8', str(Path(__file__).with_name('episode_edit_worker.py')),
                            '--input', str(request), '--output', str(output), '--ollama-model', model],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
            self._check_cancel(cancel)
            if result.returncode or not output.is_file():
                raise ValueError('기본 편집을 완료하지 못했습니다. ' + (result.stderr or '')[-1500:])
            edited = json.loads(output.read_text(encoding='utf-8'))
        finally:
            if guarded_restyle:
                request.unlink(missing_ok=True)
                output.unlink(missing_ok=True)
        if edited.get('decision') == 'NO_CONTENT' and str(edited.get('reason', '')).strip():
            if any(metadata.get(key) for key in ('basic_edit_version','edit_decisions','editorial_review',
                                                  'editing_style_signature','style_edit_plan')):
                raise ValueError('새 편집법으로 영상을 만들 수 없어 기존 편집을 보존합니다. ' + edited['reason'])
            self.database.reject_episode_edit(episode['episode_id'], edited.get('reason', ''),
                expected_episode=episode,expected_cuts=cuts)
            return None
        if edited.get('decision') != 'EDITED' or not isinstance(edited.get('episode'), dict):
            raise ValueError('기본 편집 응답 형식이 올바르지 않습니다. 콘텐츠 없음으로 처리하지 않습니다.')
        timeline = edited['episode'].get('timeline')
        if not isinstance(timeline, list) or not timeline:
            raise ValueError('기본 편집 결과에 실제 편집 구간이 없습니다.')
        if visual_only or (mixed and not replan_mixed):
            if [(c['source_start_sec'],c['source_end_sec']) for c in timeline]!=[(c['source_start_sec'],c['source_end_sec']) for c in cuts]:
                raise ValueError('편집법 적용 중 기존 원본 컷의 경계나 순서가 변경됐습니다.')
            if mixed:
                validate_mixed_timeline(edited['episode'].get('metadata') or {}, timeline)
                if any((a.get('pacing_mode'),a.get('scene_role')) != (b.get('pacing_mode'),b.get('scene_role'))
                       for a,b in zip(timeline,cuts)):
                    raise ValueError('혼합 편집법 적용 중 기존 컷의 역할이나 사용 여부가 변경됐습니다.')
                report=(edited['episode'].get('metadata') or {}).get('mixed_style_reapply')
                if not isinstance(report,dict) or report.get('composition_replanned') is not False:
                    raise ValueError('혼합 편집법 적용 범위를 확인할 수 없습니다.')
            save_edit(edited['episode'])
            return self.database.get_episode(episode['episode_id'])
        if replan_mixed:
            result_metadata=edited['episode'].get('metadata') or {}
            report=result_metadata.get('mixed_style_reapply')
            if not isinstance(report,dict) or report.get('composition_replanned') is not True:
                raise ValueError('혼합 영상의 장면 재기획 및 검토를 확인할 수 없습니다. 기존 영상은 보존됩니다.')
            material=mixed_replan_material(metadata)
            decisions=report.get('visual_decisions')
            review=report.get('independent_review')
            if (not material or not isinstance(decisions,list) or len(decisions)!=len(material)
                    or not isinstance(review,dict) or review.get('decision')!='APPROVE'
                    or not isinstance(review.get('reason'),str) or not review['reason'].strip()):
                raise ValueError('화면 근거의 재기획과 독립 검토를 확인할 수 없습니다. 기존 영상은 보존됩니다.')
            original_by_id={item['id']:item for item in material}
            seen_ids=set(); kept=[]
            for item in decisions:
                if not isinstance(item,dict) or item.get('id') not in original_by_id or item['id'] in seen_ids:
                    raise ValueError('화면 근거 판단이 누락되거나 중복됐습니다. 기존 영상은 보존됩니다.')
                reference=original_by_id[item['id']]
                if (item.get('decision') not in ('KEEP','EXCLUDE') or not isinstance(item.get('reason'),str)
                        or not item['reason'].strip() or any(item.get(key)!=reference[key]
                           for key in ('candidate_id','start_sec','end_sec'))):
                    raise ValueError('화면 유지·제외 판단이 원본 근거와 다릅니다. 기존 영상은 보존됩니다.')
                seen_ids.add(item['id'])
                if item['decision']=='KEEP':kept.append((item['candidate_id'],item['start_sec'],item['end_sec']))
            sequence=result_metadata.get('mixed_timeline') or []
            insertions=result_metadata.get('mixed_visual_insertions') or []
            supports=result_metadata.get('mixed_visual_support') or []
            from collections import Counter
            if (any(not isinstance(item,dict) or any(key not in item for key in ('candidate_id','start_sec','end_sec'))
                    for item in [*insertions,*supports])
                    or Counter(kept)!=Counter((item['candidate_id'],item['start_sec'],item['end_sec'])
                                              for item in [*insertions,*supports])):
                raise ValueError('유지하기로 한 화면 근거와 편집 결과가 다릅니다. 기존 영상은 보존됩니다.')
            if supports:
                validate_mixed_support(result_metadata,timeline)
            if insertions:
                validate_mixed_timeline(result_metadata, timeline)
            elif sequence:
                raise ValueError('화면 삽입이 없는 영상의 구성 기록이 올바르지 않습니다. 기존 영상은 보존됩니다.')
            speech = [cut for cut, item in zip(timeline,sequence) if item.get('kind')=='speech'] if insertions else timeline
            for cut in speech:
                start,end=cut.get('source_start_sec'),cut.get('source_end_sec')
                if (not any(start == row['start_sec'] for row in rows)
                        or not any(end == row['end_sec'] for row in rows)
                        or not any(c['source_start_sec'] <= start < end <= c['source_end_sec'] for c in context_cuts)):
                    raise ValueError('재기획된 대사가 확인한 원본 근거를 벗어났습니다. 기존 영상은 보존됩니다.')
            save_edit(edited['episode'])
            return self.database.get_episode(episode['episode_id'])
        for cut in timeline:
            start, end = cut.get('source_start_sec'), cut.get('source_end_sec')
            if (not any(start == row['start_sec'] for row in rows)
                    or not any(end == row['end_sec'] for row in rows)
                    or not any(c['source_start_sec'] <= start < end <= c['source_end_sec'] for c in context_cuts)):
                raise ValueError('기본 편집 결과가 확인한 대사 근거를 벗어났습니다.')
        save_edit(edited['episode'])
        return self.database.get_episode(episode['episode_id'])

    def _render_project(self, project_id, project, media, options, artifact_root, runner, cancel, resume, completed):
            episodes = self.database.list_episodes(project_id)
            if 'render_episode_ids' in options:
                selected = options['render_episode_ids']
                available = {episode['episode_id'] for episode in episodes}
                if (not isinstance(selected, list) or not selected
                        or any(not isinstance(value, str) or value not in available for value in selected)):
                    raise ValueError('이 프로젝트에서 저장할 영상을 선택해 주세요.')
                episodes = [episode for episode in episodes if episode['episode_id'] in selected]
            if not episodes:
                status = self.database.get_project(project_id)['status']
                if status == 'NO_CONTENT':
                    return {'saved': 0, 'rejected': 0, 'no_content': True}
                if status == 'EVALUATING':
                    return {'saved': 0, 'rejected': 0, 'review_pending': True}
                raise ValueError("렌더링을 실행하려면 기획된 에피소드가 필요합니다.")
            audio_mix = tuple(options.get("render_audio_mix") or ())
            available_tracks = int(media.get("audio_tracks", 0))
            if any(int(item.get("track_index", -1)) >= available_tracks for item in audio_mix):
                raise ValueError("render_audio_mix가 원본에 존재하지 않는 오디오 트랙을 참조합니다.")
            if self._default_render:
                from .output_destination import output_directory
                render_root = output_directory(options.get('render_output_directory'))
            else:
                render_root = Path(options.get("render_output_directory") or artifact_root / "renders").resolve()
            subtitle_paths = dict(options.get("subtitle_paths") or {})
            subtitle_styles = options.get("subtitle_styles") or {}
            if not isinstance(subtitle_styles, dict):
                raise ValueError("subtitle_styles는 에피소드 ID를 키로 갖는 객체여야 합니다.")
            transcript = self.database.analysis_input(project_id, editing_context=options.get("_run_editing_context"))["transcript"]
            alignment = options.get('subtitle_alignment')
            alignment_identity = self._file_identity(str(Path(alignment['model_path'])/'model.safetensors')) if alignment else None
            render_inputs = {
                'source': self._file_identity(project['file_path']), 'destination': str(render_root),
                'alignment': alignment, 'alignment_model': alignment_identity,
                'options': {key: options.get(key) for key in (
                    'render_width', 'render_height', 'video_codec', 'audio_codec', 'render_audio_mix',
                    'render_ducking', 'integrated_lufs', 'true_peak_db', 'loudness_range',
                    'stt_executable', 'stt_track_index', 'language')},
                'external_subtitles': {key:self._file_identity(value) for key,value in subtitle_paths.items()},
            }
            # Resume/action flags and planning settings do not change rendered pixels.
            render_hash = hashlib.sha256(('readable-subtitles-v23-output-inputs:' +
                json.dumps(render_inputs, sort_keys=True)).encode()).hexdigest()
            source_hdr = media.get('hdr')
            if source_hdr is None and self._default_render:
                # Projects analysed before HDR detection: read the colour tags again (ffprobe only).
                try:
                    source_hdr = bool(getattr(self.probe(project['file_path']), 'hdr', False))
                except Exception:
                    source_hdr = False
            source_hdr = bool(source_hdr)
            if source_hdr:
                render_hash = hashlib.sha256((render_hash + ':hdr-tonemap-v1').encode()).hexdigest()
            saved, rejected = 0, 0
            for index, episode in enumerate(episodes):
                episode_options=options
                version=(episode.get('metadata') or {}).get('version_origin')
                if isinstance(version,dict):
                    pinned_style,pinned_examples=version.get('style'),version.get('examples')
                    if not isinstance(pinned_examples,list) or (pinned_style is not None and not isinstance(pinned_style,dict)):
                        raise ValueError('새 버전에 저장된 편집법을 확인할 수 없습니다.')
                    episode_options={**options,'_run_editing_context':(pinned_style,pinned_examples)}
                # Production rendering always enforces editing. A UI flag or a
                # direct API caller must not bypass this stage. Injected test /
                # integration renderers can explicitly request the same policy.
                if self._default_render or options.get('ensure_basic_edit'):
                    episode = self._ensure_basic_edit(project_id, episode, transcript, episode_options, artifact_root, runner, cancel,
                                                      frame_rate=media.get('frame_rate'))
                    if episode is None:
                        rejected += 1
                        continue
                    if episode.get('_skip_completed_effect_replan'):
                        self.database.update_status(project_id,'RENDERING',97,'이미 완성된 영상과 기존 효과 계획은 변경하지 않습니다.')
                        saved += 1
                        continue
                progress = self._chunk_progress(97, 100, index, len(episodes))
                episode_id = episode["episode_id"]
                timeline = self.database.get_timeline(episode_id)
                shorts = episode.get('target_type') == 'SHORTS'
                # Shorts are portrait videos; the long-form size stays the user's render size.
                output_width = int(options.get('shorts_width', 1080) if shorts else options.get('render_width', 1920))
                output_height = int(options.get('shorts_height', 1920) if shorts else options.get('render_height', 1080))
                framing_signature = None
                if options.get('framing_executable') and framing_request(timeline):
                    framing_command = options['framing_executable']
                    framing_signature = {
                        'version': 'subject-framing-v2', 'command': framing_command,
                        'model_identity': framing_model_identity(framing_command) or {'uncacheable_run': uuid.uuid4().hex},
                        'source': self._file_identity(project['file_path']), 'cuts': framing_request(timeline)}
                    framing = self._step(
                        project_id, f'FRAMING_{episode_id}', 'RENDERING', 97, 97, cancel, True, completed,
                        lambda timeline=timeline, episode_id=episode_id: measure_framing(
                            framing_command, project['file_path'], timeline,
                            artifact_root / 'framing' / episode_id, runner),
                        input_hash=hashlib.sha256(json.dumps(framing_signature, sort_keys=True, ensure_ascii=False,
                                                             default=str).encode()).hexdigest())
                    timeline = apply_focus(timeline, framing)
                    framing_signature = framing.get('focus')
                # Cuts without a person: use where the picture moves, for zooms and cropped portrait video.
                motion_cuts = motion_focus_request(timeline, portrait_crop=shorts and
                                                   options.get('shorts_vertical_mode') == 'subject_crop')
                if motion_cuts and media.get('width'):
                    from .environment import find_tool
                    ffmpeg_tool = find_tool('ffmpeg')
                    # Movement inside the user's facecam is a person's camera, not the game action.
                    exclude = options.get('shorts_facecam_region')
                    try:
                        motion = self._step(
                            project_id, f'MOTION_FOCUS_{episode_id}', 'RENDERING', 97, 97, cancel, True, completed,
                            lambda motion_cuts=motion_cuts, exclude=exclude: measure_motion_focus(
                                ffmpeg_tool, project['file_path'], motion_cuts, exclude=exclude, runner=runner),
                            input_hash=hashlib.sha256(json.dumps({
                                'version': MOTION_FOCUS_VERSION, 'source': self._file_identity(project['file_path']),
                                'cuts': motion_cuts, 'exclude': exclude}, sort_keys=True, ensure_ascii=False,
                                default=str).encode()).hexdigest()) if ffmpeg_tool else {}
                    except MotionFocusError as error:
                        # Framing falls back to the centre / blurred fill; the video is still made.
                        motion = {}
                        self.database.update_status(project_id, 'RENDERING', 97,
                            '화면 움직임 위치를 재지 못해 가운데 기준으로 만듭니다: ' + str(error)[-300:])
                    if motion:
                        timeline = apply_focus(timeline, motion)
                        if motion.get('focus'):
                            framing_signature = {**(framing_signature or {}),
                                                 **{f'motion:{key}': value for key, value in motion['focus'].items()}}
                run_style, run_examples = episode_options.get('_run_editing_context') or (None, [])
                subtitle_observations = [item for example in run_examples if isinstance(example, dict)
                    for item in (example.get('style_observations') or []) if isinstance(item, dict)
                    and item.get('kind') == 'subtitle']
                external_subtitle = bool(subtitle_paths.get(episode_id))
                subtitle_style = (subtitle_styles.get(episode_id) or options.get('subtitle_style')
                                  or (run_style or {}).get('subtitle_style'))
                automatic_style = bool(run_style and subtitle_observations and not external_subtitle and not subtitle_style)
                if not subtitle_style and options.get('basic_subtitles',
                        bool(episode.get('metadata', {}).get('basic_edit_version')) or automatic_style):
                    subtitle_style = default_subtitle_style(output_height)
                if episode.get('metadata',{}).get('analysis_modality')=='visual_only' and not transcript:
                    subtitle_style=None  # Never turn frame descriptions into invented spoken subtitles.
                automatic_style = automatic_style and bool(subtitle_style)
                emphasis_style = ((run_style or {}).get('render_settings') or {}).get('subtitle_emphasis')
                emphasis_items = (episode.get('metadata', {}).get('style_edit_plan') or {}).get('subtitle_emphasis') or []
                emphasis = ({**emphasis_style, 'items': emphasis_items}
                            if emphasis_style and emphasis_items and subtitle_style else None)
                # Learned reaction/explanation captions are drawn with the speech captions' file.
                screen_setting = ((run_style or {}).get('learned_from_videos') or {}).get('screen_captions')
                screen_items = (episode.get('metadata', {}).get('style_edit_plan') or {}).get('screen_captions') or []
                screen_captions = ({'style': screen_setting['style'], 'duration_sec': screen_setting['duration_sec'],
                                    'items': screen_items} if screen_setting and screen_items and subtitle_style else None)
                episode_hash = hashlib.sha256((render_hash + json.dumps({
                    'timeline': timeline, 'transcript': transcript,
                    'subtitle_style': subtitle_style,
                    **({'subtitle_layout_version':2} if subtitle_style else {}),
                    # Subtitle offsets use the cumulative output frame clock too.
                    # Reusing an ASS from another FPS breaks that shared clock.
                    'frame_rate': media.get('frame_rate') or None,
                    'style_edit_plan': episode.get('metadata', {}).get('style_edit_plan'),
                    **({'portrait_output': [output_width, output_height, options.get('shorts_vertical_mode', 'auto'),
                                            options.get('shorts_facecam_region')]} if shorts else {}),
                    **({'subject_focus': framing_signature} if framing_signature else {}),
                }, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
                subtitle_hash = episode_hash
                emphasis_signature = (':subtitle-emphasis:' + json.dumps(emphasis, sort_keys=True, ensure_ascii=False)
                                      if emphasis else '')
                if automatic_style:
                    # Output destination, audio mix and visual effects do not alter speech or its clock.
                    timing_cuts = [{key: cut.get(key) for key in ('cut_id', 'sequence_order', 'source_start_sec',
                        'source_end_sec', 'pacing_mode', 'scene_role')} for cut in timeline]
                    subtitle_hash = hashlib.sha256(json.dumps([
                        'prepared-output-caption-cues-v1', render_inputs['source'], render_inputs['alignment_model'],
                        alignment, timing_cuts, transcript, subtitle_style, media.get('frame_rate'),
                        [options.get(key) for key in ('render_width', 'render_height', 'stt_executable',
                                                       'stt_track_index', 'language')],
                        *([[output_width, output_height]] if shorts else []),
                    ], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if emphasis:
                    subtitle_hash = hashlib.sha256((subtitle_hash + emphasis_signature).encode()).hexdigest()
                if screen_captions:
                    subtitle_hash = hashlib.sha256((subtitle_hash + ':screen-captions:' + json.dumps(
                        screen_captions, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
                output_path = render_root / f"{episode_id}.mp4"
                style_plan = episode.get('metadata', {}).get('style_edit_plan') or {}
                style_audio_cues = (style_plan.get('music_cues', []) + style_plan.get('sound_effect_cues', []))
                # A selected sound can be replaced at the same path. Reuse the
                # generated subtitles, but not an MP4 containing its old audio.
                audio_assets = [self._file_identity(cue['path']) for cue in style_audio_cues if cue.get('path')]
                audio_signature = (':style-audio-assets:' + json.dumps(audio_assets, sort_keys=True)
                                   if style_audio_cues else '')
                episode_render_hash = hashlib.sha256((episode_hash + ':render-motion-v5-style-audio-clock:' +
                    str(media.get('frame_rate') or None) + json.dumps(options.get('motion_repair'), sort_keys=True)
                    + audio_signature + (':no-source-audio-v1' if not available_tracks else '')).encode()).hexdigest()
                self._check_cancel(cancel)
                previous_output = episode.get("output_mp4_path")
                if (not automatic_style and not options.get('editor_subtitles') and options.get("only_incomplete") and episode.get("render_status") == "COMPLETE"
                        and previous_output and Path(previous_output).resolve() == output_path
                        and self._checkpoint_usable(f'RENDER_{episode_id}', completed.get(f'RENDER_{episode_id}', {}), episode_render_hash)
                        and output_path.is_file() and output_path.stat().st_size > 0):
                    saved += 1
                    continue
                subtitle_result = None
                learned_application = None
                caption_decisions = []
                if not external_subtitle and subtitle_style:
                    self.database.set_render_status(episode_id, "RUNNING")
                    try:
                        subtitle_step = f"SUBTITLES_{episode_id}"
                        cached_subtitles = completed.get(subtitle_step, {}).get('output')
                        save_output_cues = automatic_style or bool(options.get('editor_subtitles'))
                        can_reuse_subtitles = not save_output_cues or (
                            isinstance(cached_subtitles, dict) and 'output_cues_path' in cached_subtitles)
                        subtitle_result = self._step(
                            project_id, subtitle_step, "RENDERING", 97, 97,
                            cancel, can_reuse_subtitles, completed,
                            lambda episode_id=episode_id, subtitle_style=subtitle_style: self._generate_subtitles(
                                timeline, transcript, subtitle_style,
                                artifact_root / "subtitles" / f"{episode_id}.ass",
                                output_width, output_height,
                                source=project['file_path'], alignment=alignment, runner=runner,
                                save_output_cues=save_output_cues, emphasis=emphasis, screen_captions=screen_captions,
                                frame_rate=media.get('frame_rate') or None,
                                recognition={'executable': options.get('stt_executable'),
                                             'source_track_index': options.get('stt_track_index'),
                                             'language': options.get('language')}),
                            input_hash=subtitle_hash,
                        )
                        if automatic_style:
                            from .subtitle_style_worker import select_subtitle_observations_supervised
                            # Reuse the aligned cues independently of changes to the selected
                            # references, topic or model. Styling cannot change speech times.
                            catalog = subtitle_observation_catalog(run_examples)
                            command = options.get('producer_executable') or []
                            model = ''
                            if command.count('--ollama-model') == 1 and command.index('--ollama-model') + 1 < len(command):
                                model = command[command.index('--ollama-model') + 1]
                            context = {key: episode['metadata'][key] for key in ('title', 'context')
                                       if isinstance((episode.get('metadata') or {}).get(key), str)}
                            identity = None
                            if model and catalog and subtitle_result['cue_count']:
                                identity = get_local_model_digest(model) or uuid.uuid4().hex
                            selection_hash = hashlib.sha256(json.dumps([
                                'visible-caption-selection-v3', subtitle_hash + emphasis_signature,
                                subtitle_result['output_cues_sha256'],
                                catalog, context, model, identity,
                            ], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                            selected = self._step(project_id, f'SUBTITLE_STYLE_{episode_id}', 'RENDERING', 97, 97,
                                cancel, True, completed, lambda: apply_subtitle_observations(
                                    subtitle_result, subtitle_style, output_width,
                                    output_height, model, catalog, context, emphasis=emphasis,
                                    select=partial(select_subtitle_observations_supervised, runner, command,
                                                   artifact_root / 'subtitles'),
                                    check_cancel=lambda: self._check_cancel(cancel)), input_hash=selection_hash)
                            learned_application = selected['application']
                            caption_decisions = caption_review_rows(subtitle_result, selected['choices'], catalog)
                            subtitle_result = {**subtitle_result, 'path': selected['path']}
                            episode_render_hash = hashlib.sha256((episode_render_hash + ':ass:' +
                                selected['ass_sha256']).encode()).hexdigest()
                    except Exception as error:
                        self.database.set_render_status(episode_id,
                            "CANCELLED" if isinstance(error, PipelineCancelled) else "FAILED")
                        raise
                    subtitle_paths[episode_id] = subtitle_result["path"]
                plan = RenderPlan(
                    project["file_path"], str(output_path), tuple(timeline),
                    no_overwrite=isinstance(version,dict),
                    width=output_width, height=output_height,
                    vertical_mode=str(options.get('shorts_vertical_mode', 'auto')) if shorts else 'auto',
                    facecam_region=options.get('shorts_facecam_region') if shorts else None,
                    video_codec=str(options.get("video_codec", "libx264")),
                    audio_codec=str(options.get("audio_codec", "aac")),
                    frame_rate=media.get('frame_rate') or None,
                    motion_repair=options.get('motion_repair'),
                    subtitle_path=subtitle_paths.get(episode_id),
                    audio_mix=audio_mix,
                    source_has_audio=available_tracks > 0,
                    ducking=options.get("render_ducking"),
                    music_cues=tuple({**cue,'clock_basis':'retained_source_cuts'} for cue in
                        ((episode.get('metadata',{}).get('style_edit_plan') or {}).get('music_cues',[])
                        + (episode.get('metadata',{}).get('style_edit_plan') or {}).get('sound_effect_cues',[]))),
                    transitions=tuple((episode.get('metadata',{}).get('style_edit_plan') or {}).get('transitions',[])),
                    monochrome_cuts=tuple(style_plan.get('monochrome_cuts',[])),
                    cross_transitions=tuple(style_plan.get('cross_transitions',[])),
                    source_duration_sec=float(media['duration_sec']) if media.get('duration_sec') else None,
                    hdr_tonemap=source_hdr,
                )
                target = LoudnessTarget(
                    integrated_lufs=float(options.get("integrated_lufs", -14)),
                    true_peak_db=float(options.get("true_peak_db", -1)),
                    loudness_range=float(options.get("loudness_range", 11)),
                )
                self.database.set_render_status(episode_id, "RUNNING")
                try:
                    rendered = self._step(
                        project_id, f"RENDER_{episode_id}", "RENDERING",
                        progress[0], progress[1], cancel, resume, completed,
                        lambda plan=plan, target=target: self._invoke(
                            self.render_episode, self._default_render, runner,
                            plan, loudness_target=target,
                        ),
                        input_hash=episode_render_hash,
                    )
                except Exception as error:
                    self.database.set_render_status(episode_id,
                        "CANCELLED" if isinstance(error, PipelineCancelled) else "FAILED")
                    raise
                warnings = (subtitle_result or {}).get('alignment_review_segments', [])
                metadata = dict(subtitle_source='external' if external_subtitle else 'generated' if subtitle_result else 'none',
                                subtitle_review_required=bool(warnings), subtitle_review_count=len(warnings))
                if options.get('editor_subtitles') and subtitle_result:
                    metadata['editor_subtitle_cues'] = {
                        'path':subtitle_result['output_cues_path'], 'sha256':subtitle_result['output_cues_sha256']}
                if learned_application is not None:
                    if learned_application['applied_phrase_count']:
                        status = 'rendered_with_observations'
                    else:
                        status = 'default_subtitles' if learned_application['phrase_count'] else 'no_subtitle_cues'
                    metadata['subtitle_learning_application'] = {
                        **learned_application, 'status':status, 'observations':len(subtitle_observations)}
                elif subtitle_observations or (run_style or {}).get('subtitle_style'):
                    style_subtitle = (run_style or {}).get('subtitle_style')
                    if external_subtitle:
                        status = 'external_subtitles'
                    elif not style_subtitle or subtitle_style != style_subtitle:
                        status = 'style_not_used'
                    elif subtitle_result and subtitle_result.get('cue_count', 0) > 0:
                        status = 'rendered_with_style'
                    else:
                        status = 'no_subtitle_cues'
                    metadata['subtitle_learning_application'] = {'status':status, 'observations':len(subtitle_observations)}
                if rendered.get('motion_repair'):
                    metadata.update({
                        'motion_review_required': rendered['motion_repair'].get('review_required', False),
                        'motion_repaired_frames': sum(r.get('repaired_frames', 0) for r in rendered['motion_repair'].get('reports', [])),
                    })
                timing = (rendered.get('verified_media') or {}).get('edit_clock')
                self.database.complete_episode_render(episode_id, rendered["output_path"], metadata, caption_decisions,
                    **({'edit_clock':timing} if timing else {}))
                saved += 1
            return {'saved': saved, 'rejected': rejected}

    def _step(self, project_id, step, stage, start, end, cancel, resume, completed, operation, input_hash=None):
        self._check_cancel(cancel)
        input_hash = input_hash or self._hash_context.value
        if resume and step in completed and self._checkpoint_usable(step, completed[step], input_hash):
            self.database.update_status(project_id, stage, end, f"{step} 체크포인트를 재사용합니다.")
            return completed[step]["output"]
        retry = self._retry_context.value.get(step, {"max_attempts": 1, "backoff_sec": 0.0})
        output = None
        for attempt in range(1, retry["max_attempts"] + 1):
            self.database.save_pipeline_step(project_id, step, "RUNNING", start, input_hash=input_hash)
            self.database.update_status(project_id, stage, start, f"{step} 단계를 시작합니다. ({attempt}/{retry['max_attempts']})")
            try:
                output = operation()
                self._check_cancel(cancel)
                break
            except PipelineCancelled:
                self.database.save_pipeline_step(project_id, step, "CANCELLED", start, input_hash=input_hash)
                raise
            except Exception as error:
                if cancel.is_set():
                    self.database.save_pipeline_step(project_id, step, "CANCELLED", start, input_hash=input_hash)
                    raise PipelineCancelled() from error
                self.database.save_pipeline_step(
                    project_id, step, "FAILED", start, error_message=str(error), input_hash=input_hash,
                )
                if attempt >= retry["max_attempts"]:
                    raise
                self.database.update_status(
                    project_id, stage, start,
                    f"{step} 실패 · {retry['backoff_sec']}초 후 {attempt + 1}번째 시도",
                )
                if cancel.wait(retry["backoff_sec"]):
                    self.database.save_pipeline_step(project_id, step, "CANCELLED", start, input_hash=input_hash)
                    raise PipelineCancelled() from error
        self.database.save_pipeline_step(project_id, step, "COMPLETE", end, output=output, input_hash=input_hash)
        self.database.update_status(project_id, stage, end, f"{step} 단계를 완료했습니다.")
        return output

    def _input_hash(self, source: str, options: dict[str, Any], active_strategy: dict | None = None) -> str:
        digest = self.analysis_input_hash(source, options, active_strategy)
        self._hash_context.value = digest
        return digest

    @staticmethod
    def analysis_input_hash(source: str, options: dict[str, Any], active_strategy: dict | None = None) -> str:
        """Compute the existing source-analysis signature without starting a job."""
        analysis_options = dict(options)
        analysis_options.pop("_run_editing_context", None)
        analysis_options.pop("editing_style_id", None)
        analysis_options.pop("editing_style_snapshot", None)
        # Subtitle appearance affects generated subtitles and rendering, not source analysis.
        analysis_options.pop("subtitle_style", None)
        analysis_options.pop("subtitle_styles", None)
        analysis_options.pop('subtitle_alignment', None)
        analysis_options.pop('motion_repair', None)
        analysis_options.pop('compose_longform', None)
        # Voice grouping has its own checkpoint; enabling it must not repeat speech recognition.
        for key in ('speaker_diarization', 'speaker_diarization_download', 'speaker_executable',
                    'speaker_similarity_threshold', 'speaker_max_count'):
            analysis_options.pop(key, None)
        audio_command=options.get('audio_executable') or []
        custom_audio=bool(audio_command) and not any(str(arg).replace('\\','/').endswith('/backend/broadcast_audio_worker.py')
                                                     for arg in audio_command)
        if 'broadcast_audio_analysis' in options and not custom_audio:
            # Audio meaning analysis has its own source/model/window checkpoint.
            # Enabling or changing it must not repeat completed speech recognition.
            for key in ('broadcast_audio_analysis','broadcast_audio_download','broadcast_audio_window_sec','broadcast_audio_labels',
                        'audio_analysis','audio_executable','audio_window_sec','audio_analysis_chunk_sec'):
                analysis_options.pop(key,None)
        vision_command=options.get('vision_executable') or []
        if any(str(arg).replace('\\', '/').endswith('/backend/local_ai.py') for arg in vision_command):
            # Semantic frame observation has its own cache; preserve completed STT.
            for key in ('vision_executable','vision_analysis','vision_interval_sec'):
                analysis_options.pop(key,None)
        understanding_command=options.get('understanding_executable') or []
        if any(str(arg).replace('\\', '/').endswith('/backend/local_ai.py') for arg in understanding_command):
            # Adding cumulative interpretation must not transcribe the original again.
            # Each understanding window has its own command/evidence/memory signature.
            analysis_options.pop('understanding_executable',None)
        command = options.get('producer_executable') or []
        if any(str(arg).replace('\\', '/').endswith('/backend/local_ai.py') for arg in command):
            if not vision_command and analysis_options.get('vision_analysis') is False:
                analysis_options.pop('vision_analysis',None)
            # Candidate frame review runs after STT. Adding/changing this model must
            # not invalidate hours of already completed transcription or scanning.
            retained, skip = [], False
            for arg in command:
                if skip:
                    skip = False
                    continue
                if arg in ('--vision-model', '--ffmpeg'):
                    skip = True
                    continue
                retained.append(arg)
            analysis_options['producer_executable'] = retained
        files = [source, options.get("manifest_path"), *(options.get("audio_paths") or []),
                 *(options.get("subtitle_paths") or {}).values()]
        payload = {
            "checkpoint_version": 2,
            "options": analysis_options,
            "active_strategy": active_strategy,
            "files": [source_file_identity(value) for value in files if value],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()

    @staticmethod
    def _invoke(function, accepts_runner: bool, runner, *args, **kwargs):
        if accepts_runner:
            kwargs["runner"] = runner
        return function(*args, **kwargs)

    @staticmethod
    def _validate_retry_policy(raw: dict[str, Any]) -> dict[str, dict[str, float | int]]:
        if not isinstance(raw, dict):
            raise ValueError("retry_policy는 단계 이름을 키로 갖는 객체여야 합니다.")
        result = {}
        for step, value in raw.items():
            if not isinstance(value, dict):
                raise ValueError(f"{step} 재시도 정책은 객체여야 합니다.")
            attempts = int(value.get("max_attempts", 1))
            backoff = float(value.get("backoff_sec", 0))
            if attempts < 1 or backoff < 0:
                raise ValueError(f"{step} 재시도 횟수와 대기 시간은 음수가 될 수 없습니다.")
            result[str(step)] = {"max_attempts": attempts, "backoff_sec": backoff}
        return result

    def _calibrated_options(self, project: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        profile_id = project.get("calibration_profile_id")
        if not profile_id:
            return dict(options)
        profile = self.database.get_calibration(profile_id)
        defaults = profile["params"].get("pipeline_options", {})
        if not isinstance(defaults, dict):
            raise ValueError("캘리브레이션 pipeline_options는 객체여야 합니다.")
        return {**defaults, **options, "calibration_profile_version": profile["measured_at"]}

    def _content_type_input(self, options):
        """The category request and the categories the producer may use (all of them for an estimate)."""
        value = options.get('content_type')
        if not value:
            return {}
        if value == 'auto':
            categories = self.database.content_categories()
        else:
            category = self.database.content_category(value)
            if category is None:
                raise ValueError('고른 영상 카테고리가 지워졌습니다. 프로젝트 화면에서 카테고리를 다시 고르세요.')
            categories = [category]
        return {'content_type': value, 'content_categories': [
            {key: item[key] for key in ('category_id', 'name', 'description', 'rules')} for item in categories]}

    def _record_content_type(self, project_id, manifest):
        """Keep the category the producer used (user's choice or its estimate) on the project."""
        content = manifest.pop('content_type', None) if isinstance(manifest, dict) else None
        if isinstance(content, dict) and content.get('kind'):
            self.database.save_content_type(project_id, content)

    def _measure_activity(self, project_id, project, media, options, audio_paths, runner, cancel, resume, completed):
        """Picture-change and loudness leads over the whole source (resumable per chunk)."""
        from .activity import VERSION as ACTIVITY_VERSION, combine, measure
        from .environment import find_tool
        ffmpeg = find_tool('ffmpeg')
        if not ffmpeg:
            raise ValueError('ffmpeg가 없어 화면 변화·소리 크기를 측정할 수 없습니다.')
        extracted = [path for path in audio_paths if Path(path).is_file()]
        audio_sources = ([(path, 0) for path in extracted] if extracted
                         else [(project['file_path'], index) for index in range(int(media.get('audio_tracks') or 0))])
        source = self._file_identity(project['file_path'])
        duration = float(media['duration_sec'])
        chunks = self._analysis_chunks(duration, options.get('analysis_chunk_sec'))
        parts = []
        for index, chunk in enumerate(chunks):
            step = 'ACTIVITY' if len(chunks) == 1 else f'ACTIVITY_{index:06d}'
            progress = self._chunk_progress(50, 51, index, len(chunks))
            signature = {'version': ACTIVITY_VERSION, 'source': source, 'chunk': chunk,
                         'audio': [[source_file_identity(path), stream] for path, stream in audio_sources]}
            parts.append(self._step(
                project_id, step, 'UNDERSTANDING', progress[0], progress[1], cancel, resume, completed,
                lambda chunk=chunk: measure(ffmpeg, project['file_path'], chunk['start_sec'], chunk['end_sec'],
                                            audio_sources=audio_sources, runner=runner),
                input_hash=hashlib.sha256((self._hash_context.value + json.dumps(
                    signature, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()))
        activity = combine(parts, duration)
        self.database.save_activity(project_id, activity, source)
        self.database.update_status(project_id, 'UNDERSTANDING', 51,
            f"화면 변화·소리 크기를 연속으로 재서 살펴볼 시각 {len(activity['leads'])}곳을 찾았습니다.")
        return activity['leads']

    @staticmethod
    def _analysis_chunks(duration_sec: float, chunk_sec: Any) -> list[dict[str, float]]:
        if chunk_sec is None:
            return [{"start_sec": 0.0, "end_sec": duration_sec}]
        size = float(chunk_sec)
        if size <= 0:
            raise ValueError("analysis_chunk_sec은 양수여야 합니다.")
        return [
            {"start_sec": start, "end_sec": min(duration_sec, start + size)}
            for start in (index * size for index in range(math.ceil(duration_sec / size)))
        ]

    @staticmethod
    def _chunk_progress(start: int, end: int, index: int, count: int) -> tuple[int, int]:
        return start + (end - start) * index // count, start + (end - start) * (index + 1) // count

    def _analyze_audio_chunk(self, runner, paths, duration, window, chunk, executable, output_path):
        if executable:
            return self._invoke(
                self.analyze_external_audio, self._default_external_audio,
                runner,
                executable, paths, output_path, duration, start_sec=chunk["start_sec"],
                end_sec=chunk["end_sec"], window_sec=window,
            )
        if self._default_audio:
            return self.analyze_audio(paths, duration, window_sec=window, ranges=[{**chunk, "reason": "chunk"}])
        return self.analyze_audio(paths, duration, window_sec=window)

    def _analyze_vision_chunk(self, runner, source, duration, interval, chunk, executable, output_path,
                              extra_times=None):
        if executable:
            return self._invoke(
                self.analyze_external_vision, self._default_external_vision, runner,
                executable, source, output_path, duration, start_sec=chunk["start_sec"],
                end_sec=chunk["end_sec"], interval_sec=interval,
                **({'extra_times': extra_times} if extra_times else {}),
            )
        if self._default_vision:
            return self.analyze_vision(
                source, duration, frame_interval_sec=interval, start_sec=chunk["start_sec"],
                end_sec=chunk["end_sec"], runner=runner,
            )
        return self.analyze_vision(source, duration, frame_interval_sec=interval)

    def _transcribe_chunk(self, runner, executable, paths, duration, output, language, chunk, ranged):
        if ranged:
            return self._invoke(
                self.transcribe_chunk, self._default_transcribe_chunk, runner,
                executable, paths, duration, output, start_sec=chunk["start_sec"],
                end_sec=chunk["end_sec"], language=language,
            )
        return self._invoke(
            self.transcribe, self._default_transcribe, runner,
            executable, paths, duration, output, language,
        )

    @staticmethod
    def _generate_subtitles(cuts, transcript, style, output_path, width, height, *, source=None, alignment=None, runner=None, recognition=None, frame_rate=None, save_output_cues=False, emphasis=None, screen_captions=None) -> dict[str, Any]:
        progress_path = Path(output_path).with_suffix('.progress.json')
        progress_path.parent.mkdir(parents=True, exist_ok=True)
        # A retry must never display the previous run's completed alignment.
        for suffix in ('.alignment', '.rechecked-alignment'):
            (Path(output_path).with_suffix(suffix) / 'aligned.progress.json').unlink(missing_ok=True)
        def report_progress(message):
            temporary = progress_path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'message': message}, ensure_ascii=False), encoding='utf-8')
            os.replace(temporary, progress_path)
        report_progress('자막 대사 확인 준비')
        repairs = []
        if source and recognition:
            from .subtitle_repair import recheck_subtitle_speech, retain_verified_onsets
            transcript, repairs = recheck_subtitle_speech(cuts, transcript, source, recognition,
                Path(output_path).with_suffix('.recognition'), runner, progress=report_progress)
        if alignment:
            report_progress('자막 음성 정렬 준비')
            context_transcript = transcript
            transcript = align_for_subtitles(cuts, transcript, source, alignment,
                                            Path(output_path).with_suffix('.alignment'), runner)
            # Correct missing/misrecognized speech, not just its timestamps.
            # One bounded recovery pass; never retry a rechecked row forever.
            if source and recognition and any(row.get('alignment_warning') and
                    not row.get('recognition_warning') for row in transcript):
                # Keep original neighboring speech outside the edit. Otherwise
                # recovery clips words at the cut and loses the very context it needs.
                context_transcript = [row for row in context_transcript if not any(
                    cut.get('pacing_mode') != 'CUT' and row['start_sec'] < cut['source_end_sec']
                    and row['end_sec'] > cut['source_start_sec'] for cut in cuts)] + transcript
                recovered, alignment_repairs = recheck_subtitle_speech(cuts, context_transcript,
                    source, recognition, Path(output_path).with_suffix('.alignment-recognition'), runner,
                    progress=report_progress)
                repairs.extend(alignment_repairs)
                if any(item['status'] == 'retranscribed' for item in alignment_repairs):
                    report_progress('재확인한 대사의 자막 정렬 준비')
                    previous_alignment = transcript
                    transcript = align_for_subtitles(cuts, recovered, source, alignment,
                        Path(output_path).with_suffix('.rechecked-alignment'), runner)
                    transcript = retain_verified_onsets(previous_alignment, transcript)
        report_progress('출력 영상용 자막 파일 생성')
        cues, duration = build_output_cues(cuts, transcript, frame_rate=frame_rate,
            max_phrase_characters=style.get('max_phrase_characters',24))
        screen = None
        if screen_captions:
            from .subtitles import screen_caption_cues
            screen = {'style': screen_captions['style'],
                      'cues': screen_caption_cues(cuts, screen_captions['items'], screen_captions['duration_sec'],
                                                  frame_rate=frame_rate)}
        path = write_ass_subtitles(cues, style, output_path, duration, width=width, height=height, emphasis=emphasis,
                                   screen_captions=screen)
        prepared = {}
        if save_output_cues:
            cue_path = Path(output_path).with_suffix('.cues.json')
            data = json.dumps(cues, ensure_ascii=False, allow_nan=False).encode('utf-8')
            cue_path.write_bytes(data)
            prepared = {'output_cues_path':str(cue_path), 'output_cues_sha256':hashlib.sha256(data).hexdigest()}
        evidence_path = None
        if alignment:
            evidence_path = Path(output_path).with_suffix('.aligned-transcript.json')
            evidence_path.write_text(json.dumps({'segments': transcript}, ensure_ascii=False, indent=2), encoding='utf-8')
        # ASS stores centiseconds. A shorter cue can legitimately disappear
        # during serialization and must not be reported as a displayed caption.
        with Path(path).open(encoding='utf-8-sig') as captions:
            cue_count = sum(line.startswith('Dialogue: ') for line in captions)
        return {"path": path, "cue_count": cue_count, "duration_sec": duration, **prepared,
                **({'screen_caption_count': len(screen['cues'])} if screen else {}),
                'aligned_transcript_path': str(evidence_path) if evidence_path else None,
                'recognition_rechecks': repairs,
                'alignment_review_segments': [
                    {'start_sec': row['start_sec'], 'end_sec': row['end_sec'], 'text': row['text'],
                     'reason': ' · '.join(filter(None, (row.get('alignment_warning'), row.get('recognition_warning'))))}
                    for row in transcript if row.get('alignment_warning') or row.get('recognition_warning')]}

    @staticmethod
    def _checkpoint_usable(step: str, checkpoint: dict[str, Any], input_hash: str) -> bool:
        if checkpoint.get("input_hash") != input_hash or checkpoint.get("corrupt_output"):
            return False
        output = checkpoint.get("output")
        if not isinstance(output, dict):
            return False
        if step == "PROBE":
            return isinstance(output.get("duration_sec"), (int, float)) and output["duration_sec"] > 0
        if step == "PREPROCESS":
            artifacts = output.get("artifacts")
            return isinstance(artifacts, list) and all(Path(item.get("path", "")).is_file() for item in artifacts)
        if step == "SCAN_PLAN":
            return isinstance(output.get("windows"), list)
        if step.startswith("STT"):
            return isinstance(output.get("segments"), list)
        if step.startswith("UNDERSTANDING_"):
            return isinstance(output.get("memory"), dict) and isinstance(output.get("precision_ranges"), list)
        if step.startswith(("AUDIO_ANALYSIS", "VISION_ANALYSIS", "PRECISION_ANALYSIS")):
            return isinstance(output.get("observations"), list)
        if step.startswith("SUBTITLES_"):
            if 'output_cues_path' in output and not _matching_artifact(output.get('output_cues_path'), output.get('output_cues_sha256')):
                return False
            return (isinstance(output.get('path'), str) and Path(output['path']).is_file()
                    and type(output.get('cue_count')) is int and output['cue_count'] >= 0
                    and ('output_cues_path' not in output or
                         (type(output.get('duration_sec')) in (int, float) and math.isfinite(output['duration_sec'])
                          and output['duration_sec'] > 0)))
        if step.startswith('SUBTITLE_STYLE_'):
            application = output.get('application')
            if (not isinstance(application, dict) or application.get('decision_status') not in
                    ('model_review_required', 'no_observations', 'no_phrases')):
                return False
            applied, total = application.get('applied_phrase_count'), application.get('phrase_count')
            choices = output.get('choices')
            return (type(applied) is int and type(total) is int and 0 <= applied <= total
                    and application.get('fallback_phrase_count') == 0
                    and isinstance(choices, list) and len(choices) == total
                    and all(isinstance(item, dict) and 'observation_id' in item for item in choices)
                    and sum(item['observation_id'] is not None for item in choices) == applied
                    and _matching_artifact(output.get('path'), output.get('ass_sha256')))
        if step == "PRECISION_PLAN":
            return isinstance(output.get("ranges"), list)
        if step in {"AI_PRODUCER", "ANALYSIS_IMPORT"}:
            manifest = output.get("manifest", output)
            return isinstance(manifest, dict) and all(isinstance(manifest.get(key, []), list) for key in (
                "events", "candidates", "episodes",
            ))
        if step == "CONTENT_DISCOVERY":
            manifest = output.get("manifest")
            return isinstance(manifest, dict) and isinstance(manifest.get("events"), list) and isinstance(
                manifest.get("candidates"), list,
            )
        if step == "SCENE_RETRIEVAL":
            return isinstance(output.get("scenes"), list)
        if step == "DYNAMIC_PLANNING":
            return isinstance(output.get("manifest"), dict) and isinstance(output.get("episodes"), list)
        if step == "SMART_PACING":
            return isinstance(output.get("decisions"), list)
        if step == "PACKAGING_PLAN":
            return isinstance(output.get("packages"), list)
        if step.startswith("PACKAGE_"):
            paths = [output.get("json_path"), output.get("text_path"), *(output.get("thumbnails") or [])]
            return all(path and Path(path).is_file() for path in paths)
        if step.startswith("RENDER_"):
            if not output.get("output_path") or not Path(output["output_path"]).is_file():
                return False
            timing = (output.get('verified_media') or {}).get('edit_clock')
            if timing:
                try:
                    stat = Path(output["output_path"]).stat()
                except OSError:
                    return False
                return timing.get('file_identity') == {'size_bytes':stat.st_size,'modified_ns':stat.st_mtime_ns}
            return True
        return True

    @staticmethod
    def _file_identity(value: str) -> dict[str, Any]:
        return source_file_identity(value)

    @staticmethod
    def _check_cancel(event: threading.Event) -> None:
        if event.is_set():
            raise PipelineCancelled()

    def cancel_all(self) -> int:
        with self._lock:
            active = [
                (project_id, event) for project_id, event in self._cancel.items()
                if self._jobs.get(project_id) and not self._jobs[project_id].done()
            ]
        for project_id, event in active:
            event.set()
            self.processes.cancel(project_id)
        return len(active)

    def shutdown(self, *, cancel_running: bool = True) -> None:
        if cancel_running:
            self.cancel_all()
        self.executor.shutdown(wait=True, cancel_futures=True)

