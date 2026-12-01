import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.editor_jobs import launch_editor_job, write_job_state
from backend.environment import stt_options, DEFAULTS
from editor_plugins import run_bridge


class EditorJobsTest(unittest.TestCase):
    def test_bridge_uses_selected_alignment_audio_motion_and_download_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            models = root/'선택한 모델 폴더'
            models.mkdir()
            motion = root/'motion'
            motion.mkdir()
            for name in ('flownet.param','flownet.bin','worker.exe'):
                (motion/name).touch()
            settings = root/'settings.json'
            settings.write_text(json.dumps({'python_executable':sys.executable, 'stt_enabled':True,
                'model_download_directory':str(models), 'subtitle_alignment_model':str(models/'align'),
                'motion_repair_enabled':True, 'rife_executable':str(motion/'worker.exe'),
                'rife_model_path':str(motion)}), encoding='utf-8')
            options = root/'options.json'
            options.write_text(json.dumps({'render':True, 'broadcast_audio_analysis':True,
                'broadcast_audio_window_sec':3, 'render_output_directory':directory}), encoding='utf-8')
            argv = ['bridge','--media',str(root/'video.mkv'),'--workspace',directory,'--studio-settings',str(settings),
                    '--result-file',str(root/'state.json'),'--options-json',str(options)]
            with patch.object(sys,'argv',argv), patch.dict(os.environ,{'AICUT_EDITOR_OPTIONS':''}), \
                    patch.object(run_bridge,'InEditorBridge') as bridge:
                analyze = bridge.return_value.analyze_selected_media
                analyze.return_value = {}
                run_bridge.main()
            selected = analyze.call_args.kwargs['options']
            stt = selected['stt_executable']
            self.assertEqual(stt[stt.index('--model_dir')+1], str(models))
            self.assertEqual(stt[stt.index('--model_cache_only')+1], 'True')
            self.assertEqual(selected['motion_repair']['model_path'], str(motion))
            self.assertEqual(selected['subtitle_alignment']['model_path'], str(models/'align'))
            self.assertIn(str(models), selected['audio_executable'])
            self.assertNotIn('--allow-download', selected['audio_executable'])
            self.assertEqual(selected['render_output_directory'], directory)

    def test_whisperx_download_requires_a_selected_directory(self):
        settings = {**DEFAULTS, 'stt_enabled':True, 'python_executable':sys.executable, 'allow_model_download':True}
        with self.assertRaisesRegex(ValueError, '다운로드할 폴더'):
            stt_options(settings, 'legacy-cache')

    def test_launcher_starts_pollable_job_without_a_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "aicut"
            bridge = root / "editor_plugins" / "run_bridge.py"
            bridge.parent.mkdir(parents=True)
            bridge.write_text("# bridge", encoding="utf-8")
            media = Path(directory) / "live stream.mkv"
            media.write_bytes(b"media")
            workspace = Path(directory) / "workspace"
            with patch("backend.editor_jobs.subprocess.Popen") as popen:
                popen.return_value.pid = 4321
                result = launch_editor_job(root, str(media), workspace, python_executable="python-test", fps=30)
            state = json.loads(Path(result["state_path"]).read_text(encoding="utf-8"))
            self.assertEqual((result["status"], result["pid"]), ("QUEUED", 4321))
            self.assertEqual((state["job_id"], state["status"]), (result["job_id"], "QUEUED"))
            command, kwargs = popen.call_args
            self.assertEqual(command[0][0:2], ["python-test", str(bridge)])
            self.assertNotIn("shell", kwargs)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)

    def test_bridge_records_failure_for_plugin_polling(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "job.json"
            write_job_state(state_path, {"job_id": "job-one", "status": "QUEUED", "log_path": "job.log"})
            result = subprocess.run([
                sys.executable, "editor_plugins/run_bridge.py", "--media", str(Path(directory) / "없는 영상🎬.mkv"),
                "--workspace", directory, "--result-file", str(state_path), "--job-id", "job-one",
            ], cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8",
               env={**os.environ, "PYTHONIOENCODING": "cp949"})
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(state["status"], "FAILED")
            self.assertEqual(state["log_path"], "job.log")
            self.assertIn("찾을 수 없습니다", state["error"])
            self.assertIn(state["error"], result.stderr)
            self.assertIn("started_at", state)
            self.assertIn("completed_at", state)

    def test_atomic_state_writer_replaces_existing_document(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            write_job_state(path, {"status": "QUEUED"})
            write_job_state(path, {"status": "COMPLETE", "result": {"project_id": "one"}})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "COMPLETE")
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
