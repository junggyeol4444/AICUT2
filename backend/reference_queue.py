"""Durable, reviewable analysis of individual public YouTube references."""
import json
import math
from pathlib import Path
import shutil
import threading
from urllib.parse import parse_qs, urlparse
import uuid

from .content_intelligence import validate_reference
from .database import now
from .learning_media import learning_input, prepare_youtube
from .processes import ProcessSupervisor
from .reference_signals import SignalAnalysisError, validate_signal_options
from .project_run_locks import ProjectRunLocks


def _models(settings):
    text, vision = (str(settings.get(key) or '').strip() for key in ('ollama_model', 'vision_model'))
    if not text or not vision:
        raise ValueError('실행 환경에서 내용 분석 모델과 화면 분석 모델을 선택하세요.')
    return text, vision


class ReferenceQueue:
    def __init__(self, database, settings):
        self.database = database
        self.settings = settings
        self.locks = ProjectRunLocks(database.path, group='reference')
        self.supervisor = ProcessSupervisor()
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.thread_lock = threading.Lock()
        self.thread = None
        # True while this instance is analysing queued references (keeps the PC awake).
        self.working = False

    def _signal_options(self, options):
        try:
            normalized = validate_signal_options(options)
        except SignalAnalysisError as error:
            raise ValueError(str(error)) from None
        if 'audio_model_directory' in normalized:
            raise ValueError('소리 분석 모델 폴더는 실행 환경 설정에서만 가져옵니다.')
        return normalized

    def enqueue(self, urls, interval, signal_options=None):
        if type(interval) not in (int, float) or not math.isfinite(interval) or interval <= 0:
            raise ValueError('화면을 살펴볼 간격을 초 단위의 양수로 입력하세요.')
        options = self._signal_options(signal_options)
        if not isinstance(urls, list) or not urls:
            raise ValueError('분석할 공개 YouTube 영상 링크를 입력하세요.')
        ids = []
        for url in urls:
            if not isinstance(url, str) or not url.strip().startswith('https://'):
                raise ValueError('개별 공개 YouTube 영상 링크를 입력하세요.')
            ids.append(parse_qs(urlparse(learning_input(url)).query)['v'][0])
        text, vision = _models(self.settings.load())
        added = 0
        with self.database.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for video_id in ids:
                timestamp = now()
                inserted = db.execute("""INSERT INTO reference_analysis_jobs
                    (job_id,video_id,status,sample_interval_sec,model,vision_model,signal_options_json,
                     created_at,updated_at)
                    VALUES(?,?,'QUEUED',?,?,?,?,?,?) ON CONFLICT(video_id) DO NOTHING""",
                    (str(uuid.uuid4()), video_id, interval, text, vision, json.dumps(options, sort_keys=True),
                     timestamp, timestamp))
                added += inserted.rowcount
        self.kick()
        return {'added': added, 'existing': len(ids) - added}

    def listing(self):
        with self.database.connect() as db:
            rows = [dict(row) for row in db.execute("""SELECT job_id,video_id,status,sample_interval_sec,
                model,vision_model,signal_options_json,error,created_at,updated_at,json_extract(result_json,'$.metadata.title') AS title,
                COALESCE(json_array_length(result_json,'$.patterns'),0) AS pattern_count
                FROM reference_analysis_jobs ORDER BY created_at DESC""")]
        for row in rows:
            row['signal_options'] = json.loads(row.pop('signal_options_json') or '{}')
        return rows

    def get(self, job_id):
        with self.database.connect() as db:
            row = db.execute('SELECT * FROM reference_analysis_jobs WHERE job_id=?', (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)
        value = dict(row)
        value['result'] = json.loads(value.pop('result_json') or 'null')
        value['signal_options'] = json.loads(value.pop('signal_options_json', None) or '{}')
        return value

    def review(self, job_id, action, pattern_ids=None):
        if action not in ('approve', 'discard', 'retry'):
            raise ValueError('지원하지 않는 레퍼런스 작업입니다.')
        with self.database.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status,result_json FROM reference_analysis_jobs WHERE job_id=?', (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            status = row['status']
            if action == 'approve' and status == 'READY':
                reference = json.loads(row['result_json'])
                available = {p['pattern_id']: p for p in reference['patterns']}
                if (not isinstance(pattern_ids, list) or not all(isinstance(i, str) and i in available for i in pattern_ids)
                        or len(pattern_ids) != len(set(pattern_ids))):
                    raise ValueError('현재 분석 결과에서 저장할 편집 패턴을 다시 선택하세요.')
                reference['patterns'] = [available[i] for i in pattern_ids]
                self.database.write_youtube_reference(db, reference, append=True)
                db.execute("""UPDATE reference_analysis_jobs SET status='SAVED',result_json=?,updated_at=?
                              WHERE job_id=?""", (json.dumps(reference, ensure_ascii=False), now(), job_id))
            elif action == 'discard' and status in ('READY', 'QUEUED', 'FAILED'):
                db.execute("""UPDATE reference_analysis_jobs SET status='DISCARDED',result_json=NULL,
                           error=NULL,updated_at=? WHERE job_id=?""", (now(), job_id))
            elif action == 'retry' and status in ('FAILED', 'DISCARDED'):
                text, vision = _models(self.settings.load())
                db.execute("""UPDATE reference_analysis_jobs SET status='QUEUED',model=?,vision_model=?,
                           result_json=NULL,error=NULL,updated_at=? WHERE job_id=?""", (text, vision, now(), job_id))
            else:
                raise ValueError('작업 상태가 바뀌었습니다. 목록을 다시 확인하세요.')
        if action == 'retry':
            self.kick()
        return self.get(job_id)

    def kick(self):
        if self.stopping.is_set():
            return
        with self.thread_lock:
            if self.stopping.is_set():
                return
            self.wake.set()
            if not self.thread or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, name='public-reference-analysis', daemon=True)
                self.thread.start()

    def _loop(self):
        while not self.stopping.is_set():
            self.wake.wait()
            self.wake.clear()
            if not self.stopping.is_set():
                self.run_pending()

    def run_pending(self):
        with self.database.connect() as db:
            if not db.execute("SELECT 1 FROM reference_analysis_jobs WHERE status IN ('QUEUED','RUNNING') LIMIT 1").fetchone():
                return
        lease = self.locks.try_acquire('reference-consumer')
        if lease is None:
            return
        self.working = True
        try:
            with self.database.connect() as db:
                db.execute("UPDATE reference_analysis_jobs SET status='QUEUED',updated_at=? WHERE status='RUNNING'", (now(),))
            while not self.stopping.is_set():
                with self.database.connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute("""SELECT * FROM reference_analysis_jobs WHERE status='QUEUED'
                                        ORDER BY created_at,job_id LIMIT 1""").fetchone()
                    if row is None:
                        break
                    db.execute("UPDATE reference_analysis_jobs SET status='RUNNING',updated_at=? WHERE job_id=?",
                               (now(), row['job_id']))
                result = error = None
                try:
                    normalized = validate_reference(self._analyze(dict(row)))
                    if normalized['video_id'] != row['video_id'] or not normalized['media_discarded']:
                        raise ValueError('등록한 공개 영상과 분석 결과가 일치하지 않습니다.')
                    result = json.dumps(normalized, ensure_ascii=False, allow_nan=False)
                    status = 'READY'
                except Exception as exc:
                    status, error = 'FAILED', str(exc)
                if self.stopping.is_set():
                    status, result, error = 'QUEUED', None, None
                with self.database.connect() as db:
                    db.execute("""UPDATE reference_analysis_jobs SET status=?,result_json=?,error=?,updated_at=?
                                  WHERE job_id=? AND status='RUNNING'""", (status, result, error, now(), row['job_id']))
        finally:
            self.working = False
            lease.close()

    def _analyze(self, job):
        settings = self.settings.load()
        python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
        directory = settings.get('ffmpeg_directory')
        ffmpeg = shutil.which('ffmpeg', path=str(Path(directory).resolve()) if directory else None)
        if not python or not ffmpeg:
            raise ValueError('실행 환경에서 Python과 FFmpeg 설치 상태를 확인하세요.')
        runner = self.supervisor.runner('reference-worker', self.stopping)
        tools = self.settings.path.parent / 'tools' / 'youtube'
        prepare_youtube({**settings, 'python_executable': python}, tools, runner, cancel_event=self.stopping)
        worker = Path(__file__).with_name('reference_worker.py')
        command = [python, '-X', 'utf8', str(worker), '--video-id', job['video_id'], '--model', job['model'],
                   '--vision-model', job['vision_model'], '--ffmpeg', ffmpeg, '--interval', str(job['sample_interval_sec']),
                   '--youtube-tools', str(tools)]
        options = json.loads(job.get('signal_options_json') or '{}')
        for key, flag in (('transition_threshold', '--transition-threshold'), ('audio_window_sec', '--audio-window-sec'),
                          ('onset_rise_db', '--onset-rise-db')):
            if options.get(key) is not None:
                command.extend([flag, repr(float(options[key]))])
        if options.get('audio_window_sec') is not None:
            # CLAP descriptions are optional and use only the folder chosen in the
            # runtime settings; without an installed model only loudness is measured.
            folder = str(settings.get('model_download_directory') or '').strip()
            if folder and (Path(folder) / 'clap-htsat-unfused' / 'config.json').is_file():
                command.extend(['--audio-model-directory', folder])
                if settings.get('device') == 'cuda':
                    command.extend(['--audio-device', 'cuda'])
        reply = runner(command, capture_output=True, text=True)
        if reply.returncode:
            # Only the worker-defined user message is suitable for a persistent log.
            message = (reply.stderr or '').strip().splitlines()
            safe = next((line.removeprefix('AICUT: ') for line in reversed(message)
                         if line.startswith('AICUT: ') and '://' not in line), None)
            raise ValueError(safe or '공개 영상 분석에 실패했습니다. 링크와 로컬 모델 실행 상태를 확인하세요.')
        return json.loads(reply.stdout)

    def shutdown(self):
        with self.thread_lock:
            self.stopping.set()
            self.wake.set()
            thread = self.thread
        self.supervisor.cancel('reference-worker')
        if thread:
            thread.join()
