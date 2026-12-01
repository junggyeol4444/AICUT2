import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.subtitle_style_worker import select_subtitle_observations_supervised
from backend.subtitles import default_subtitle_style
from backend.processes import ProcessSupervisor


class SubtitleWorkerTest(unittest.TestCase):
    def select(self, folder, runner, check_cancel=lambda: None):
        return select_subtitle_observations_supervised(runner, [], folder, 'local',
            [{'id':'sample', 'parameters':{'color':'#123456'}}],
            [{'phrase_id':'phrase', 'text':'반응'}], default_subtitle_style(), 1920, 1080,
            check_cancel=check_cancel)

    def test_sidecar_worker_mode_returns_a_plan_without_starting_an_app(self):
        with tempfile.TemporaryDirectory() as temp:
            request, result = Path(temp)/'request.json', Path(temp)/'result.json'
            request.write_text(json.dumps({'model':None, 'catalog':[], 'phrases':[], 'default_style':default_subtitle_style(),
                                           'width':1920, 'height':1080}), encoding='utf-8')
            proc = subprocess.run([sys.executable, '-E', '-m', 'scripts.sidecar_entry', '--subtitle-style-worker',
                                   str(request), str(result)], cwd=Path(__file__).resolve().parents[1],
                                  text=True, capture_output=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(result.read_text(encoding='utf-8'))['decision_status'], 'no_phrases')

    def test_initial_failure_or_missing_result_does_not_use_another_runs_choices(self):
        with tempfile.TemporaryDirectory() as temp:
            for i in (0, 1):
                plan = self.select(temp, lambda args, **kw: subprocess.CompletedProcess(args, i, '', '실패'))
                self.assertEqual(plan['decision_status'], 'fallback')
                self.assertEqual(plan['fallback_phrase_count'], 1)
                self.assertEqual(plan['styles'], {})
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_cancel_reaches_active_child_while_it_waits_for_the_model(self):
        class Cancelled(RuntimeError):
            pass

        with tempfile.TemporaryDirectory() as temp:
            ready = Path(temp)/'waiting'
            worker_code = """
import sys, threading
from pathlib import Path
import backend.subtitle_style_model as model
from backend.subtitle_style_worker import worker_main
def waiting(*args, **kwargs):
    Path(sys.argv[1]).touch()
    threading.Event().wait(10)
    raise RuntimeError('wait expired')
model.chat = waiting
worker_main(*sys.argv[2:])
"""
            cancel = threading.Event()
            processes = ProcessSupervisor()
            errors = []
            def check():
                if cancel.is_set():
                    raise Cancelled()
            def run():
                try:
                    self.select(temp, processes.runner('test-project', cancel), check)
                except Exception as error:
                    errors.append(error)
            cmd = [sys.executable, '-E', '-c', worker_code, str(ready)]
            with patch('backend.subtitle_style_worker._worker_command', return_value=cmd):
                thread = threading.Thread(target=run)
                thread.start()
                try:
                    deadline = time.monotonic() + 5
                    while not ready.exists() and thread.is_alive() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue(ready.is_file(), errors)
                finally:
                    cancel.set()
                    processes.cancel('test-project')
                    thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual([type(error) for error in errors], [Cancelled])
            self.assertEqual(processes.pids('test-project'), [])
            self.assertEqual(list(Path(temp).iterdir()), [ready])

    def test_parent_validates_worker_decisions_and_honors_cancellation_before_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            def respond(args, **kwargs):
                source, target = map(Path, args[-2:])
                self.assertEqual(json.loads(source.read_text(encoding='utf-8'))['phrases'][0]['text'], '반응')
                target.write_text(json.dumps({'decision_status':'model_review_required','fallback_phrase_count':0,
                    'choices':[{'phrase_id':'phrase','observation_id':'unknown','reason':'유사함'}]}), encoding='utf-8')
                return subprocess.CompletedProcess(args, 0, '', '')
            self.assertEqual(self.select(temp, respond)['decision_status'], 'fallback')
            class Cancelled(RuntimeError):
                pass
            def interrupted(args, **kwargs):
                return subprocess.CompletedProcess(args, 130, '', 'cancelled')
            check = Mock(side_effect=[None, Cancelled()])
            with self.assertRaises(Cancelled):
                self.select(temp, interrupted, check)
            self.assertEqual(list(Path(temp).iterdir()), [])
