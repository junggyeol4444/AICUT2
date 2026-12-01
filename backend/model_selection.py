"""Local model inventory, measured selection, and explicit resumable downloads."""
import copy
import json
import os
import re
import urllib.request
from pathlib import Path
import shutil
import subprocess
import threading
import time

from .environment import probe
from .model_worker import ollama
from .processes import ProcessSupervisor

CATALOG = [
    {'id': 'kresnik/wav2vec2-large-xlsr-korean', 'kind': 'alignment', 'size_gb': 1.27,
     'roles': ['alignment'], 'source': 'https://huggingface.co/kresnik/wav2vec2-large-xlsr-korean'},
    {'id': 'qwen3.5:9b', 'kind': 'ollama', 'size_gb': 6.6, 'roles': ['text', 'vision'], 'source': 'https://ollama.com/library/qwen3.5:9b'},
    {'id': 'qwen3.5:4b', 'kind': 'ollama', 'size_gb': 3.4, 'roles': ['text', 'vision'], 'source': 'https://ollama.com/library/qwen3.5:4b'},
    {'id': 'qwen3.5:2b', 'kind': 'ollama', 'size_gb': 2.7, 'roles': ['text', 'vision'], 'source': 'https://ollama.com/library/qwen3.5:2b'},
    {'id': 'Systran/faster-whisper-large-v3', 'kind': 'speech', 'size_gb': 3.1, 'roles': ['speech'], 'source': 'https://huggingface.co/Systran/faster-whisper-large-v3'},
]
CATALOG += [
    {'id': 'Systran/faster-whisper-' + name, 'kind': 'speech', 'size_gb': None,
     'roles': ['speech'], 'source': 'https://huggingface.co/Systran/faster-whisper-' + name}
    for name in ('tiny', 'base', 'small', 'medium', 'large-v1', 'large-v2')
]


def download_item(name):
    known = next((dict(x) for x in CATALOG if x['id'] == name), None)
    if known:
        return known
    if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9][a-z0-9_.-]*:[a-z0-9][a-z0-9_.-]*', name) or '..' in name or 'cloud' in name:
        raise ValueError('로컬 Ollama 모델 이름:태그를 입력하세요. 예: gemma3:4b')
    return {'id': name, 'kind': 'ollama', 'roles': [], 'size_gb': None,
            'source': 'https://ollama.com/library/' + name}


def official_catalog():
    # Fetch model names only. This action never downloads weights or runs models.
    with urllib.request.urlopen('https://ollama.com/library', timeout=20) as response:
        html = response.read(4_000_000).decode('utf-8')
    names = sorted(set(re.findall(r'href=[\"\']/library/([a-z0-9][a-z0-9_.-]*)[\"\']', html)))
    if not names:
        raise ValueError('공식 목록을 읽지 못했습니다. 모델 이름:태그를 직접 입력할 수 있습니다.')
    return {'models': [download_item(name + ':latest') for name in names],
            'source': 'https://ollama.com/library'}


def best_result(rows, role):
    valid = [row for row in rows if row['role'] == role and not row.get('error')]
    if role == 'speech':
        return min(valid, key=lambda row: (row['cer'], row['seconds']), default=None)
    # The automatic mode requires all basic correctness checks to pass.
    # These are test assertions, not an unmeasured model-quality threshold.
    valid = [r for r in valid if r.get('total', 0) > 0 and r['passed'] == r['total']]
    return min(valid, key=lambda row: row['seconds'], default=None)


class ModelSelection:
    def __init__(self, store):
        self.store = store
        self.root = store.path.parent / 'model-comparison'
        self.report_path = self.root / 'report.json'
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.processes = ProcessSupervisor()
        self.thread = None
        self.state = {'status': 'IDLE', 'message': '', 'results': [], 'selected': {}}
        if self.report_path.is_file():
            try:
                self.state.update(json.loads(self.report_path.read_text(encoding='utf-8')))
                if self.state['status'] in ('COMPARING', 'DOWNLOADING'):
                    self.state.update(status='INTERRUPTED', message='중단된 비교는 다시 실행하세요.')
            except (ValueError, OSError):
                pass

    def status(self):
        with self.lock:
            return copy.deepcopy(self.state)

    def busy(self):
        with self.lock:
            return bool(self.thread and self.thread.is_alive())

    def update(self, **values):
        with self.lock:
            self.state.update(values)

    def save_report(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock:
            temporary = self.report_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temporary, self.report_path)

    def inventory(self):
        settings = self.store.load()
        models, errors = [], []
        try:
            with ollama('tags', timeout=5) as response:
                tags = json.load(response)['models']
            seen = set()
            for tag in tags:
                # Never evaluate cloud-backed models in the local workflow.
                name = tag['name']
                try:
                    with ollama('show', {'model': name}, timeout=5) as response:
                        detail = json.load(response)
                except Exception as error:
                    errors.append(f'{name} 설치 정보 확인 실패: {error}')
                    continue
                if detail.get('remote_host') or detail.get('remote_model') or 'cloud' in name.lower():
                    continue
                if tag['digest'] in seen:
                    continue
                seen.add(tag['digest'])
                caps = detail.get('capabilities', [])
                roles = (['text'] if 'completion' in caps else []) + (['vision'] if 'vision' in caps else [])
                if roles:
                    models.append({'id': name, 'digest': tag['digest'], 'size_bytes': tag.get('size', 0), 'roles': roles})
        except Exception as error:
            errors.append('Ollama 설치 모델 확인 실패: ' + str(error))
        paths = [Path(settings['local_model_path'])] if settings['local_model_path'] else []
        cache = Path(os.environ.get('HF_HUB_CACHE', str(Path(os.environ.get('HF_HOME', str(Path.home()/'.cache/huggingface'))) / 'hub')))
        paths += list(cache.glob('models--*faster-whisper*/snapshots/*'))
        paths += list((self.store.path.parent / 'models').glob('*'))
        if settings.get('model_download_directory'):
            root = Path(settings['model_download_directory'])
            paths += list(root.glob('*'))
            paths += list((root / '.cache/huggingface/hub').glob('models--*/snapshots/*'))
        paths += list(cache.glob('models--kresnik--wav2vec2-large-xlsr-korean/snapshots/*'))
        if settings.get('subtitle_alignment_model'):
            paths.append(Path(settings['subtitle_alignment_model']))
        seen_paths = set()
        for path in paths:
            key = str(path.resolve())
            if key not in seen_paths and all((path / name).is_file() for name in ('model.safetensors', 'config.json', 'vocab.json', 'preprocessor_config.json')):
                seen_paths.add(key)
                models.append({'id': key, 'roles': ['alignment'], 'size_bytes': (path/'model.safetensors').stat().st_size})
                continue
            if key in seen_paths or not all((path / name).is_file() for name in ('model.bin', 'config.json', 'tokenizer.json')):
                continue
            seen_paths.add(key)
            models.append({'id': key, 'roles': ['speech'], 'size_bytes': (path/'model.bin').stat().st_size})
        gpu = shutil.which('nvidia-smi')
        hardware = probe([gpu, '--query-gpu=name,memory.total,memory.free', '--format=csv,noheader']) if gpu else {'ok': False, 'detail': 'NVIDIA GPU 없음 또는 확인 불가'}
        installed = {m['id'] for m in models}
        downloads = [{**item, 'installed': item['id'] in installed or (item['kind'] in ('speech', 'alignment') and any(
            ('models--' + item['id'].replace('/', '--') + os.sep) in m['id'] or Path(m['id']).name == item['id'].split('/')[-1]
            for m in models if item['kind'] in m['roles']))} for item in CATALOG]
        return {'models': models, 'downloads': downloads, 'errors': errors, 'hardware': hardware,
                'selection': settings['model_selection'], 'current': {k: settings[k] for k in ('ollama_model', 'vision_model', 'local_model_path')},
                'note': '다운로드 용량은 대략적인 파일 크기이며 실행 메모리와 다릅니다. 설치 후 실제 비교를 통과해야 자동 적용합니다.'}

    def start(self, action, payload):
        if action not in ('compare', 'download'):
            raise ValueError('지원하지 않는 모델 작업입니다.')
        if action == 'download':
            ids = payload.get('ids', [payload.get('id')])
            if not isinstance(ids, list) or not ids:
                raise ValueError('다운로드할 모델을 선택하세요.')
            for name in ids:
                download_item(name)
            payload = {**payload, 'ids': list(dict.fromkeys(ids))}
        if 'model_ids' in payload and (not isinstance(payload['model_ids'], list) or not payload['model_ids'] or any(not isinstance(x, str) for x in payload['model_ids'])):
            raise ValueError('비교할 설치 모델을 하나 이상 선택하세요.')
        if action == 'compare' or payload.get('compare_after'):
            if payload.get('alignment_reference') is not None:
                from .alignment_benchmark import AlignmentBenchmarkError, validate_reference
                audio = payload.get('alignment_audio', '')
                if not isinstance(audio, str) or not Path(audio).is_file():
                    raise ValueError('단어 경계 비교에 사용할 음성 파일을 확인하세요.')
                try:
                    payload = {**payload, 'alignment_reference': validate_reference(payload['alignment_reference'])}
                except AlignmentBenchmarkError as error:
                    raise ValueError(str(error)) from None
            audio, reference = payload.get('audio', ''), payload.get('reference', '')
            if bool(audio) != bool(reference):
                raise ValueError('음성 비교에는 파일과 정답 대사가 모두 필요합니다.')
            if audio and (not Path(audio).is_file() or not isinstance(reference, str) or len(reference) > 20000):
                raise ValueError('음성 파일 또는 정답 대사를 확인하세요.')
        with self.lock:
            if self.busy():
                raise ValueError('이미 모델 비교 또는 다운로드가 진행 중입니다.')
            self.cancelled.clear()
            self.state = {'status': 'COMPARING' if action == 'compare' else 'DOWNLOADING', 'message': '준비 중', 'results': [], 'selected': {}}
            self.save_report()
            self.thread = threading.Thread(target=self._run, args=(action, copy.deepcopy(payload)), daemon=True)
            self.thread.start()
        return self.status()

    def check_cancel(self):
        if self.cancelled.is_set():
            raise InterruptedError('작업을 취소했습니다. 기존 설정을 유지합니다.')

    def worker(self, role, model, *args, timeout=1800):
        python = self.store.load()['python_executable'] or shutil.which('python')
        if not python:
            raise ValueError('실행 환경에서 모델 실행용 Python을 지정하세요.')
        result = self.processes.runner('model-selection', self.cancelled)(
            [python, '-X', 'utf8', str(Path(__file__).with_name('model_worker.py')), role, model, *args],
            capture_output=True, text=True, timeout=timeout)
        self.check_cancel()
        if result.returncode:
            raise ValueError((result.stderr or '모델 실행 실패')[-1600:])
        return json.loads(result.stdout.strip().splitlines()[-1])

    def _compare(self, payload):
        inventory = self.inventory()
        if 'model_ids' in payload:
            requested = set(payload['model_ids'])
            if requested - {m['id'] for m in inventory['models']}:
                raise ValueError('선택한 모델이 설치되어 있지 않습니다. 목록을 새로고침하세요.')
            inventory['models'] = [m for m in inventory['models'] if m['id'] in requested]
        self.check_cancel()
        self.root.mkdir(parents=True, exist_ok=True)
        sample = self.root / 'sample.json'
        if payload.get('audio'):
            sample.write_text(json.dumps({'audio': payload['audio'], 'reference': payload['reference']}, ensure_ascii=False), encoding='utf-8')
        alignment_sample = self.root / 'alignment-sample.json'
        if payload.get('alignment_reference'):
            directory = self.store.load().get('ffmpeg_directory')
            ffmpeg = shutil.which('ffmpeg', path=str(Path(directory).resolve()) if directory else None)
            if not ffmpeg:
                raise ValueError('단어 경계 비교에 필요한 FFmpeg를 실행 환경에서 확인하세요.')
            alignment_sample.write_text(json.dumps({'audio': payload['alignment_audio'], 'ffmpeg': ffmpeg,
                'alignment_reference': payload['alignment_reference'],
                'track_index': int(payload.get('alignment_track_index', 0))}, ensure_ascii=False), encoding='utf-8')
        rows = []
        try:
            for model in inventory['models']:
                for role in model['roles']:
                    self.check_cancel()
                    if role == 'alignment' and not payload.get('alignment_reference'):
                        continue  # Only human-marked word boundaries measure alignment quality.
                    if role == 'speech' and not payload.get('audio'):
                        continue
                    role_name = {'text': '내용 분석', 'vision': '화면 분석', 'speech': '음성 인식',
                                 'alignment': '자막 단어 경계'}[role]
                    self.update(message=f"{model['id']} · {role_name} 비교 중")
                    row = {'model': model['id'], 'digest': model.get('digest'), 'role': role}
                    try:
                        arguments = (['--sample', str(sample), '--device', self.store.load()['device']] if role == 'speech' else
                                     ['--sample', str(alignment_sample), '--device', self.store.load()['device']]
                                     if role == 'alignment' else [])
                        row.update(self.worker(role, model['id'], *arguments))
                    except InterruptedError:
                        raise
                    except Exception as error:
                        row['error'] = str(error)
                    rows.append(row)
                    self.update(results=copy.deepcopy(rows))
            from .alignment_benchmark import best_alignment
            selected = {role: best_result(rows, role) for role in ('text', 'vision', 'speech')}
            selected['alignment'] = best_alignment(rows) if payload.get('alignment_reference') else None
            self.check_cancel()
            changes = {'model_selection': 'auto'}
            for role, key in [('text', 'ollama_model'), ('vision', 'vision_model'), ('speech', 'local_model_path'),
                              ('alignment', 'subtitle_alignment_model')]:
                if selected[role]:
                    changes[key] = selected[role]['model']
            if selected['speech']:
                changes.update(stt_backend='faster-whisper', stt_enabled=True)
            # Cancellation and final application are serialized against manual mode.
            with self.lock:
                self.check_cancel()
                self.store.update(changes)
                self.state.update(status='COMPLETE', selected={role: value['model'] for role, value in selected.items() if value},
                    message=('기본 비교를 통과한 모델 중 빠른 모델을 적용했습니다. 통과 모델이 없는 항목은 기존 설정을 유지합니다.' if any(selected.values()) else '적용할 통과 모델이 없습니다. 기존 설정을 유지합니다. 설치 목록과 실패 사유를 확인하세요.'),
                    speech_note='' if payload.get('audio') else '정답 음성이 없어 음성 모델은 변경하지 않았습니다.',
                    alignment_note=('사람이 표시한 단어 경계와의 차이로 비교했습니다. 모든 단어를 정렬한 모델 중 평균 오차가 가장 작은 모델을 적용합니다.'
                                    if payload.get('alignment_reference') else
                                    '단어 경계 기준이 없어 자막 정렬 모델은 변경하지 않았습니다.'),
                    measured_at=time.strftime('%Y-%m-%d %H:%M:%S'), scope='기본 기능 비교이며 실제 영상 편집 품질의 종합 순위가 아닙니다.')
        finally:
            sample.unlink(missing_ok=True)
            alignment_sample.unlink(missing_ok=True)

    def _download(self, payload):
        item = download_item(payload['id'])
        self.update(message=item['id'] + ' 다운로드 중', model=item['id'])
        if item['kind'] == 'ollama':
            with ollama('pull', {'model': item['id'], 'stream': True}, timeout=30) as response:
                success = False
                for line in response:
                    self.check_cancel()
                    value = json.loads(line)
                    if value.get('error'):
                        raise ValueError(value['error'])
                    self.update(message=value.get('status', '다운로드 중'), downloaded_bytes=value.get('completed'), total_bytes=value.get('total'))
                    success = value.get('status') == 'success'
                if not success:
                    raise ValueError('다운로드가 완료되지 않았습니다. 다시 시도하면 이어받습니다.')
            with ollama('show', {'model': item['id']}, timeout=10) as response:
                if not json.load(response).get('capabilities'):
                    raise ValueError('설치 모델 확인에 실패했습니다.')
        else:
            folder = self.store.load().get('model_download_directory', '').strip()
            if not folder or not Path(folder).is_absolute():
                raise ValueError('실행 환경에서 모델 저장 폴더의 절대 경로를 지정하고 설정을 저장하세요.')
            destination = Path(folder) / item['id'].split('/')[-1]
            destination.parent.mkdir(parents=True, exist_ok=True)
            if item['size_gb'] and shutil.disk_usage(destination.parent).free < item['size_gb'] * 1e9:
                raise ValueError('음성 모델을 저장할 디스크 공간이 부족합니다.')
            extra = ['--alignment'] if item['kind'] == 'alignment' else []
            self.worker('download', item['id'], '--destination', str(destination), *extra, timeout=7200)
            required = ('model.safetensors', 'config.json', 'vocab.json', 'preprocessor_config.json') if item['kind'] == 'alignment' else ('model.bin', 'config.json', 'tokenizer.json')
            if not all((destination / n).is_file() for n in required):
                raise ValueError('모델 파일이 모두 다운로드되지 않았습니다.')
        self.check_cancel()
        # Never apply untested weights just because a download succeeded.
        self.update(message='다운로드 완료. 자동 비교를 실행하면 기존 모델과 비교한 뒤 선택합니다.')

    def _run(self, action, payload):
        try:
            if action == 'compare':
                self._compare(payload)
            else:
                ids = payload.get('ids', [payload.get('id')])
                downloads = []
                for index, name in enumerate(ids):
                    self.check_cancel()
                    self.update(status='DOWNLOADING', queue_index=index+1, queue_total=len(ids),
                                downloaded_bytes=0, total_bytes=None)
                    try:
                        self._download({**payload, 'id': name})
                        downloads.append({'id': name, 'status': 'COMPLETE'})
                    except InterruptedError:
                        raise
                    except Exception as error:
                        downloads.append({'id': name, 'status': 'FAILED', 'error': str(error)})
                    self.update(status='DOWNLOADING', downloads=copy.deepcopy(downloads))
                    self.save_report()
                failures = [d for d in downloads if d['status'] == 'FAILED']
                self.update(status='FAILED' if failures else 'COMPLETE', message=(
                    '일부 다운로드에 실패했습니다. 항목별 사유를 확인하세요.' if failures else
                    '선택한 모델 다운로드 완료. 비교할 모델을 선택해 비교를 실행하세요.'))
                if failures:
                    return
            if action == 'download' and payload.get('compare_after'):
                self.check_cancel()
                self.update(status='COMPARING', message='다운로드한 모델을 기존 모델과 비교합니다.')
                self._compare(payload)
        except InterruptedError as error:
            self.update(status='CANCELLED', message=str(error))
        except Exception as error:
            self.update(status='FAILED', message=str(error))
        finally:
            self.save_report()

    def cancel(self):
        with self.lock:
            self.cancelled.set()
            if self.busy():
                self.state['message'] = '취소 요청 중입니다. 기존 모델 설정을 유지합니다.'
        # A Windows venv python.exe is a launcher for another python process.
        # Stop the owned process tree, otherwise its child can keep stdout open.
        if os.name == 'nt':
            for pid in self.processes.pids('model-selection'):
                try:
                    subprocess.run([str(Path(os.environ.get('SystemRoot', r'C:\Windows'))/'System32/taskkill.exe'),
                                    '/PID', str(pid), '/T', '/F'], stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        self.processes.cancel('model-selection')
        return self.status()

    def manual(self):
        self.cancel()
        self.store.update({'model_selection': 'manual'})
        return self.store.load()

    def shutdown(self):
        self.cancel()
        if self.thread:
            self.thread.join(5)
