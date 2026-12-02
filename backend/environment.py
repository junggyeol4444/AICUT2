"""Persistent local tool configuration; importing this module performs no I/O."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

DEFAULTS = {
    'ffmpeg_directory': '', 'python_executable': '', 'stt_enabled': False,
    'model': 'small', 'device': 'cpu', 'language': 'ko', 'batch_size': 4,
    'chunk_sec': 300, 'allow_model_download': False,
    'stt_backend': 'whisperx', 'local_model_path': '', 'ollama_model': '',
    'stt_track_index': 0,
    'model_selection': 'manual', 'vision_model': 'qwen3.5:4b',
    'subtitle_alignment_model': '',
    'model_download_directory': '',
    'motion_repair_enabled': False, 'rife_executable': '', 'rife_model_path': '',
}


def settings_path():
    database = Path(os.environ.get('AICUT_DB', str(Path(__file__).resolve().parents[1] / 'aicut.db')))
    return Path(os.environ.get('AICUT_SETTINGS_FILE', str(database.parent / 'settings.json')))


class SettingsStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    def load(self):
        if not self.path.exists():
            return dict(DEFAULTS)
        value = json.loads(self.path.read_text(encoding='utf-8'))
        return self.validate(value)

    @staticmethod
    def validate(value):
        if not isinstance(value, dict) or set(value) - set(DEFAULTS):
            raise ValueError('지원하지 않는 환경 설정입니다.')
        result = {**DEFAULTS, **value}
        for name in ('ffmpeg_directory', 'python_executable', 'language', 'local_model_path', 'ollama_model', 'vision_model', 'subtitle_alignment_model', 'model_download_directory', 'rife_executable', 'rife_model_path'):
            if not isinstance(result[name], str) or '\0' in result[name]:
                raise ValueError(f'{name} 설정이 올바르지 않습니다.')
        for name in ('stt_enabled', 'allow_model_download', 'motion_repair_enabled'):
            if not isinstance(result[name], bool):
                raise ValueError(f'{name}은 boolean이어야 합니다.')
        if result['model_selection'] not in ('manual', 'auto'):
            raise ValueError('모델 선택 방식이 올바르지 않습니다.')
        if result['stt_backend'] not in ('whisperx', 'faster-whisper'):
            raise ValueError('지원하지 않는 STT 실행기입니다.')
        if type(result['stt_track_index']) is not int or result['stt_track_index'] < 0:
            raise ValueError('음성 인식 트랙 번호는 0 이상의 정수여야 합니다.')
        if result['model'] not in ('tiny', 'base', 'small', 'medium', 'large-v3'):
            raise ValueError('지원하지 않는 STT 모델입니다.')
        if result['device'] not in ('cpu', 'cuda'):
            raise ValueError('장치는 cpu 또는 cuda여야 합니다.')
        if not isinstance(result['batch_size'], int) or isinstance(result['batch_size'], bool) or not 1 <= result['batch_size'] <= 64:
            raise ValueError('batch_size는 1~64의 정수여야 합니다.')
        chunk = float(result['chunk_sec'])
        if not math.isfinite(chunk) or chunk <= 0:
            raise ValueError('청크 길이는 유한한 양수여야 합니다.')
        result['chunk_sec'] = chunk
        return result

    def save(self, value):
        with self.lock:
            normalized = self.validate(value)
            if normalized['ffmpeg_directory'] and not Path(normalized['ffmpeg_directory']).is_dir():
                raise ValueError('FFmpeg 폴더를 찾을 수 없습니다.')
            if normalized['python_executable'] and not Path(normalized['python_executable']).is_file():
                raise ValueError('Python 실행 파일을 찾을 수 없습니다.')
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, suffix='.tmp')
            try:
                with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                    json.dump(normalized, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            finally:
                Path(temporary).unlink(missing_ok=True)
            return normalized

    def update(self, changes):
        with self.lock:
            return self.save({**self.load(), **changes})


def find_tool(name):
    configured = SettingsStore(settings_path()).load()['ffmpeg_directory']
    if configured and name in ('ffmpeg', 'ffprobe'):
        candidate = Path(configured) / (name + ('.exe' if os.name == 'nt' else ''))
        return str(candidate) if candidate.is_file() else None
    return shutil.which(name)


def probe(command, timeout=10):
    try:
        # The sidecar's stdin is a live shutdown pipe read by another thread.
        # Windows' venv launcher can block when inheriting that busy handle.
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                timeout=timeout, **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
        return {'ok': result.returncode == 0, 'detail': (result.stdout or result.stderr)[:4000].strip()}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'ok': False, 'detail': str(error)}


def inspect_environment(store):
    settings = store.load()
    tools = {}
    for name in ('ffmpeg', 'ffprobe'):
        directory = settings['ffmpeg_directory']
        executable = str(Path(directory) / (name + ('.exe' if os.name == 'nt' else ''))) if directory else shutil.which(name)
        tools[name] = {**(probe([executable, '-version']) if executable else {'ok': False, 'detail': '설치되지 않았습니다.'}), 'path': executable}
    python = settings['python_executable'] or shutil.which('python') or shutil.which('python3')
    code = "import json,sys,importlib.metadata as m\npackages={}\nfor name in ('whisperx','faster-whisper','ctranslate2'):\n try: packages[name]=m.version(name)\n except m.PackageNotFoundError: pass\nprint(json.dumps({'python':sys.version.split()[0], 'packages':packages}))"
    tools['python'] = {**(probe([python, '-X', 'utf8', '-c', code]) if python else {'ok': False, 'detail': '모델 실행용 Python을 지정하세요.'}), 'path': python}
    gpu = shutil.which('nvidia-smi')
    tools['gpu'] = probe([gpu, '--query-gpu=name,memory.total,driver_version', '--format=csv,noheader']) if gpu else {'ok': False, 'detail': 'NVIDIA GPU를 확인하지 못했습니다. CPU를 사용할 수 있습니다.'}
    return {'settings': settings, 'tools': tools, 'model_cache': str(store.path.parent / 'models')}


def subtitle_alignment_options(settings):
    if not settings.get('subtitle_alignment_model', '').strip():
        return None
    python = settings['python_executable'] or shutil.which('python') or shutil.which('python3')
    if not python:
        raise ValueError('자막 정렬용 Python을 먼저 설정하세요.')
    ffmpeg = str(Path(settings['ffmpeg_directory']) / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')) if settings['ffmpeg_directory'] else 'ffmpeg'
    return {'model_path': settings['subtitle_alignment_model'].strip(),
            'python_executable': python, 'device': 'auto', 'ffmpeg': ffmpeg,
            'track_index': settings['stt_track_index']}


def motion_repair_options(settings):
    if not settings.get('motion_repair_enabled'):
        return None
    python = settings.get('python_executable')
    executable, model = settings.get('rife_executable'), settings.get('rife_model_path')
    if not python or not executable or not model:
        raise ValueError('녹화 끊김 보정용 Python·RIFE 실행기·모델 폴더를 설정하세요.')
    if not Path(python).is_file() or not Path(executable).is_file() or not (Path(model)/'flownet.bin').is_file() or not (Path(model)/'flownet.param').is_file():
        raise ValueError('녹화 끊김 보정 실행기 또는 모델 파일을 찾을 수 없습니다.')
    return {'python_executable': python, 'rife_executable': executable, 'model_path': model}


def merge_run_options(saved, current, requested, *, render_only=False, only_incomplete=False):
    current = dict(current)
    for name in ('stt_executable', 'producer_executable', 'understanding_executable', 'vision_executable', 'audio_executable',
                 'speaker_executable', 'framing_executable'):
        old, new = saved.get(name, []), list(current.get(name, []))
        for index, arg in enumerate(new):
            for worker in ('local_ai.py','broadcast_audio_worker.py','speaker_worker.py','framing_worker.py'):
                suffix='/backend/'+worker
                previous=next((str(item) for item in old if str(item).replace('\\','/').endswith(suffix)),None)
                if previous and str(arg).replace('\\','/').endswith(suffix):
                    # Keep checkpoint identity across PyInstaller extraction directories.
                    # current_worker_command resolves the live script at execution.
                    new[index]=previous
                    break
        if new:
            current[name] = new
    if render_only:
        # Rendering can re-edit and re-recognize retained speech. Use the user's
        # current model/track, even though source analysis itself is not rerun.
        keys = {'subtitle_alignment', 'motion_repair', 'producer_executable',
                'stt_executable', 'stt_track_index', 'language', 'framing_executable',
                'shorts_vertical_mode', 'shorts_facecam_region'}
        current = {k: v for k, v in current.items() if k in keys}
    result = {**saved, **current, **requested, 'render_only': render_only,
              'only_incomplete': bool(render_only and only_incomplete)}
    if requested.get('speaker_diarization') is False:
        result.pop('speaker_executable', None)
    if requested.get('framing_detection') is False:
        result.pop('framing_executable', None)
    if (requested.get('broadcast_audio_analysis') is False and
            any(str(arg).replace('\\','/').endswith('/backend/broadcast_audio_worker.py')
                for arg in saved.get('audio_executable',[]))):
        # Disable only the app's own optional model; preserve custom analyzers.
        result['audio_analysis']=False
        for key in ('audio_executable','audio_window_sec','audio_analysis_chunk_sec'):
            result.pop(key,None)
    if (not render_only and not current.get('vision_executable') and 'vision_executable' not in requested
            and any(str(arg).replace('\\','/').endswith('/backend/local_ai.py')
                    for arg in saved.get('vision_executable',[]))):
        result.pop('vision_executable',None)
        if 'vision_analysis' not in requested:result['vision_analysis']=False
    if 'editing_style_id' in requested and 'editing_style_snapshot' not in requested:
        result.pop('editing_style_snapshot', None)
    # A deliberate change of library style supersedes an older project-wide
    # subtitle override. A subtitle supplied in this same request still wins;
    # per-episode overrides are always preserved.
    if ('editing_style_id' in requested and requested['editing_style_id'] != saved.get('editing_style_id')
            and 'subtitle_style' not in requested):
        result.pop('subtitle_style', None)
    result['compose_longform'] = bool(requested.get('compose_longform'))
    # A one-video request must never restrict a subsequent full render or analysis.
    if not render_only or 'render_episode_ids' not in requested:
        result.pop('render_episode_ids', None)
    if not current.get('subtitle_alignment') and 'subtitle_alignment' not in requested:
        result.pop('subtitle_alignment', None)
    if not current.get('motion_repair') and 'motion_repair' not in requested:
        result.pop('motion_repair', None)
    if render_only:
        result['render'] = True
    return result


def stt_options(settings, model_directory):
    if not settings['stt_enabled'] and not settings.get('ollama_model'):
        return {}
    python = settings['python_executable'] or shutil.which('python') or shutil.which('python3')
    if not python:
        raise ValueError('로컬 AI 실행용 Python을 먼저 설정하세요.')
    worker = str(Path(__file__).with_name('local_ai.py'))
    if not settings['stt_enabled']:
        options = {'stt_executable': []}
    elif settings.get('stt_backend') == 'faster-whisper':
        model = Path(settings['local_model_path'])
        if not (model / 'model.bin').is_file():
            raise ValueError('기존 Whisper 모델 폴더(model.bin 포함)를 선택하세요.')
        options = {'preprocess': True, 'preprocess_audio_only': True,
                   'stt_executable': [python, '-X', 'utf8', worker, 'stt', '--model', str(model), '--device', settings['device']],
                   'stt_chunk_sec': settings['chunk_sec'], 'language': settings['language'] or None,
                   'stt_track_index': settings['stt_track_index']}
    else:
        selected_directory = settings.get('model_download_directory', '').strip()
        if selected_directory and not Path(selected_directory).is_absolute():
            raise ValueError('모델 저장 폴더의 절대 경로를 선택하세요.')
        if settings['allow_model_download'] and not selected_directory:
            raise ValueError('Whisper 모델을 다운로드할 폴더를 먼저 선택하세요.')
        command = [python, '-X', 'utf8', '-m', 'whisperx', '--model', settings['model'],
                   '--device', settings['device'], '--compute_type', 'int8' if settings['device'] == 'cpu' else 'float16',
                   '--batch_size', str(settings['batch_size']), '--model_dir', selected_directory or str(model_directory),
                   '--model_cache_only', 'False' if settings['allow_model_download'] else 'True']
        options = {'preprocess': True, 'preprocess_audio_only': True, 'stt_executable': command,
                'stt_chunk_sec': settings['chunk_sec'], 'language': settings['language'] or None,
                'stt_track_index': settings['stt_track_index']}
    if settings['stt_enabled'] and settings.get('subtitle_alignment_model', '').strip():
        options['subtitle_alignment'] = subtitle_alignment_options(settings)
    if settings.get('ollama_model'):
        options['understanding_executable'] = [python, '-X', 'utf8', worker, 'understand', '--ollama-model', settings['ollama_model']]
        options['producer_executable'] = [python, '-X', 'utf8', worker, 'produce', '--ollama-model', settings['ollama_model']]
        if settings.get('vision_model', '').strip():
            ffmpeg = str(Path(settings['ffmpeg_directory']) / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')) if settings['ffmpeg_directory'] else 'ffmpeg'
            options['producer_executable'] += ['--vision-model', settings['vision_model'].strip(), '--ffmpeg', ffmpeg]
            options['vision_analysis'] = True
            options['vision_executable'] = [python, '-X', 'utf8', worker, 'vision',
                '--vision-model', settings['vision_model'].strip(), '--ffmpeg', ffmpeg]
    return options


def broadcast_audio_options(settings, requested):
    """Build a user-selected, local sound-analysis worker without downloading by default."""
    enabled=requested.get('broadcast_audio_analysis',False)
    allow=requested.get('broadcast_audio_download',False)
    if type(enabled) is not bool or type(allow) is not bool:
        raise ValueError('방송 소리 분석과 모델 다운로드 선택값을 확인하세요.')
    if not enabled:return {}
    directory=settings.get('model_download_directory','')
    if not isinstance(directory,str) or not directory.strip() or not Path(directory).is_absolute():
        raise ValueError('방송 소리 분석을 위해 실행 환경에서 모델 저장 폴더를 선택하세요.')
    python=settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
    if not python:raise ValueError('방송 소리 분석에 사용할 Python을 설정하세요.')
    window=requested.get('broadcast_audio_window_sec')
    if type(window) not in (int,float) or not math.isfinite(window) or window<=0:
        raise ValueError('방송 소리 분석 간격은 양수로 입력하세요.')
    labels=requested.get('broadcast_audio_labels',[])
    if (not isinstance(labels,list) or any(not isinstance(label,str) or not label.strip() for label in labels)
            or len({label.strip() for label in labels})!=len(labels)):
        raise ValueError('방송 소리 비교 설명은 중복 없이 입력하세요.')
    worker=str(Path(__file__).with_name('broadcast_audio_worker.py'))
    command=[python,'-X','utf8',worker,'--model-directory',directory,'--device',settings['device']]
    if allow:command.append('--allow-download')
    # Name the default descriptions explicitly so a changed default list gets a new checkpoint.
    from .broadcast_audio_worker import DEFAULT_DESCRIPTIONS
    for label in labels or DEFAULT_DESCRIPTIONS:command.extend(['--label',label.strip()])
    return {'preprocess':True,'preprocess_audio_only':True,'audio_analysis':True,
            'audio_executable':command,'audio_window_sec':window,
            'audio_analysis_chunk_sec':settings['chunk_sec']}


def speaker_diarization_options(settings, requested):
    """Build the optional local voice-grouping worker; it never downloads unless allowed."""
    enabled = requested.get('speaker_diarization', False)
    allow = requested.get('speaker_diarization_download', False)
    if type(enabled) is not bool or type(allow) is not bool:
        raise ValueError('화자 구분과 모델 다운로드 선택값을 확인하세요.')
    if not enabled:
        return {}
    if not settings.get('stt_enabled'):
        raise ValueError('화자 구분은 음성 인식 결과의 대사 구간을 사용합니다. 실행 환경에서 음성 인식을 켜 주세요.')
    directory = settings.get('model_download_directory', '')
    if not isinstance(directory, str) or not directory.strip() or not Path(directory).is_absolute():
        raise ValueError('화자 구분을 위해 실행 환경에서 모델 저장 폴더를 선택하세요.')
    python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
    if not python:
        raise ValueError('화자 구분에 사용할 Python을 설정하세요.')
    threshold = requested.get('speaker_similarity_threshold', 0.90)
    if type(threshold) not in (int, float) or not math.isfinite(threshold) or not 0 < threshold < 1:
        raise ValueError('화자 유사도 기준은 0과 1 사이 숫자로 입력하세요.')
    maximum = requested.get('speaker_max_count')
    if maximum is not None and (type(maximum) is not int or maximum < 1):
        raise ValueError('최대 화자 수는 비우거나 1 이상의 정수로 입력하세요.')
    worker = str(Path(__file__).with_name('speaker_worker.py'))
    command = [python, '-X', 'utf8', worker, '--model-directory', directory, '--device', settings['device'],
               '--threshold', repr(float(threshold))]
    if maximum is not None:
        command.extend(['--max-speakers', str(maximum)])
    if allow:
        command.append('--allow-download')
    return {'speaker_executable': command}


def framing_options(settings, requested):
    """Optional subject framing: a local person detector run on retained cuts at render time."""
    enabled = requested.get('framing_detection', False)
    allow = requested.get('framing_download', False)
    if type(enabled) is not bool or type(allow) is not bool:
        raise ValueError('인물 위치 찾기와 모델 다운로드 선택값을 확인하세요.')
    if not enabled:
        return {}
    directory = settings.get('model_download_directory', '')
    if not isinstance(directory, str) or not directory.strip() or not Path(directory).is_absolute():
        raise ValueError('인물 위치 찾기를 위해 실행 환경에서 모델 저장 폴더를 선택하세요.')
    python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
    if not python:
        raise ValueError('인물 위치 찾기에 사용할 Python을 설정하세요.')
    from .framing_worker import DEFAULT_MIN_SCORE
    score = requested.get('framing_min_score', DEFAULT_MIN_SCORE)
    if type(score) not in (int, float) or not math.isfinite(score) or not 0 < score < 1:
        raise ValueError('인물 검출 기준 점수는 0과 1 사이 숫자로 입력하세요.')
    ffmpeg = (str(Path(settings['ffmpeg_directory']) / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'))
              if settings.get('ffmpeg_directory') else 'ffmpeg')
    command = [python, '-X', 'utf8', str(Path(__file__).with_name('framing_worker.py')),
               '--model-directory', directory, '--device', settings['device'], '--ffmpeg', ffmpeg,
               '--min-score', repr(float(score))]
    if allow:
        command.append('--allow-download')
    return {'framing_executable': command}


def shorts_options(requested):
    """Validate the portrait (Shorts) layout chosen for this run."""
    from .visual_effects import VERTICAL_MODES, VisualEffectError, validate_region
    result = {}
    if 'shorts_vertical_mode' in requested:
        if requested['shorts_vertical_mode'] not in VERTICAL_MODES:
            raise ValueError('Shorts 화면 구성을 확인하세요.')
        result['shorts_vertical_mode'] = requested['shorts_vertical_mode']
    if requested.get('shorts_facecam_region') is not None:
        try:
            result['shorts_facecam_region'] = validate_region(requested['shorts_facecam_region'], '페이스캠 영역')
        except VisualEffectError as error:
            raise ValueError(str(error)) from error
    if result.get('shorts_vertical_mode') == 'split_facecam' and 'shorts_facecam_region' not in result:
        raise ValueError('페이스캠 위아래 구성에는 원본 화면의 페이스캠 영역을 입력하세요.')
    return result


def content_type_options(requested):
    """Video category for the default edit; 'auto' asks the producer to estimate.

    Only the form is checked here; the server checks that the category exists.
    """
    from .content_types import requested_category
    value = requested.get('content_type', 'auto')
    return {'content_type': requested_category(value) or 'auto'}


def activity_options(requested):
    """Continuous picture-change / loudness leads (backend/activity.py); on unless turned off."""
    enabled = requested.get('activity_analysis', True)
    if type(enabled) is not bool:
        raise ValueError('화면 변화·소리 크기 연속 측정 선택값을 확인하세요.')
    return {'activity_analysis': enabled}


def production_options(settings, model_directory, requested, *, render_only=False):
    """Use the same selected local tools for desktop and editor MP4 production."""
    options = stt_options(settings, model_directory)
    options.update(framing_options(settings, requested))
    options.update(shorts_options(requested))
    if not render_only:
        options.update(broadcast_audio_options(settings, requested))
        options.update(speaker_diarization_options(settings, requested))
        options.update(activity_options(requested))
        options.update(content_type_options(requested))
    if 'subtitle_alignment' not in options:
        alignment = subtitle_alignment_options(settings)
        if alignment:
            options['subtitle_alignment'] = alignment
    motion = motion_repair_options(settings)
    if motion:
        options['motion_repair'] = motion
    return options
