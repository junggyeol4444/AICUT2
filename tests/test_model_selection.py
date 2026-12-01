import io
import os
import sys
import time
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch
from types import SimpleNamespace

from backend.environment import SettingsStore
from backend.model_selection import ModelSelection, best_result, download_item, official_catalog
from backend.model_worker import character_error_rate, main as model_worker_main


class ModelSelectionTests(unittest.TestCase):
    def test_download_cache_follows_destination(self):
        folder = Path(self.temp.name) / 'selected' / 'model'
        def snapshot_download(**kwargs):
            cache = folder.parent / '.cache' / 'huggingface'
            self.assertEqual(os.environ['HF_HOME'], str(cache))
            self.assertEqual(os.environ['HF_HUB_CACHE'], str(cache / 'hub'))
            self.assertEqual(os.environ['HF_XET_CACHE'], str(cache / 'xet'))
            self.assertEqual(kwargs['local_dir'], str(folder))
            return str(folder)
        with patch.dict(os.environ, {'HF_HOME': 'old-cache'}), patch.dict(sys.modules, {'huggingface_hub': SimpleNamespace(snapshot_download=snapshot_download)}), patch.object(sys, 'argv', ['worker', 'download', 'repo/model', '--destination', str(folder)]), patch('builtins.print'):
            model_worker_main()

    def test_download_requires_explicit_folder(self):
        with patch.object(self.manager, 'worker') as worker:
            with self.assertRaisesRegex(ValueError, '저장 폴더'):
                self.manager._download({'id': 'Systran/faster-whisper-large-v3'})
            worker.assert_not_called()

    def test_download_uses_selected_folder(self):
        folder = Path(self.temp.name) / 'chosen-models'
        self.store.save({**self.store.load(), 'model_download_directory': str(folder)})
        def download(*args, **kwargs):
            destination = Path(args[3])
            self.assertEqual(destination, folder / 'faster-whisper-large-v3')
            destination.mkdir()
            for name in ('model.bin', 'config.json', 'tokenizer.json'):
                (destination / name).write_text('test')
        with patch.object(self.manager, 'worker', side_effect=download):
            self.manager._download({'id': 'Systran/faster-whisper-large-v3'})

    def test_selected_models_only_and_unknown_selection_rejected(self):
        models = {'models': [{'id': x, 'roles': ['text']} for x in ['a', 'b']]}
        with patch.object(self.manager, 'inventory', return_value=models), patch.object(self.manager, 'worker', return_value={'passed': 5, 'total': 5, 'seconds': 1}) as worker:
            self.manager._run('compare', {'model_ids': ['b']})
            worker.assert_called_once_with('text', 'b')
        with patch.object(self.manager, 'inventory', return_value=models):
            self.manager._run('compare', {'model_ids': ['missing']})
        self.assertEqual(self.manager.status()['status'], 'FAILED')

    def test_download_queue_continues_failure_without_applying_models(self):
        with patch.object(self.manager, '_download', side_effect=[ValueError('missing'), None]) as download:
            self.manager._run('download', {'ids': ['gemma3:4b', 'qwen3:8b']})
        self.assertEqual(download.call_count, 2)
        self.assertEqual([x['status'] for x in self.manager.status()['downloads']], ['FAILED', 'COMPLETE'])
        self.assertEqual(self.store.load()['ollama_model'], 'manual')

    def test_official_catalog_and_custom_tags(self):
        html = b'<a href="/library/gemma3">x</a><a href="/library/qwen3">y</a><a href="https://evil.invalid/library/evil">z</a>'
        with patch('backend.model_selection.urllib.request.urlopen', return_value=io.BytesIO(html)):
            self.assertEqual([m['id'] for m in official_catalog()['models']], ['gemma3:latest', 'qwen3:latest'])
        self.assertEqual(download_item('gemma3:4b')['kind'], 'ollama')
        for name in ['../bad', 'https://evil/x', 'model:cloud', 'x:../y', '', None]:
            with self.assertRaises(ValueError):
                download_item(name)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SettingsStore(Path(self.temp.name) / 'settings.json')
        self.store.save({'ollama_model': 'manual', 'vision_model': 'manual-vision'})
        self.manager = ModelSelection(self.store)
        self.addCleanup(self.manager.shutdown)

    def test_quality_before_speed_and_no_winner_if_checks_fail(self):
        rows = [dict(model='fast', role='text', passed=4, total=5, seconds=1),
                dict(model='accurate', role='text', passed=5, total=5, seconds=10),
                dict(model='broken', role='text', error='OOM', seconds=0)]
        self.assertEqual(best_result(rows, 'text')['model'], 'accurate')
        self.assertIsNone(best_result(rows[:1], 'text'))
        self.assertIsNone(best_result([], 'vision'))

    def test_speech_uses_error_rate_before_latency(self):
        rows = [dict(model='fast', role='speech', cer=.5, seconds=1),
                dict(model='accurate', role='speech', cer=.1, seconds=10)]
        self.assertEqual(best_result(rows, 'speech')['model'], 'accurate')
        self.assertEqual(character_error_rate('안녕, 세상!', '안녕 세상'), 0)
        self.assertEqual(character_error_rate('가나다', '가라다'), 1/3)
        with self.assertRaises(ValueError):
            character_error_rate('?!', '내용')

    def test_apply_verified_winner_and_preserve_untested_roles(self):
        inventory = {'models': [{'id': 'good', 'roles': ['text'], 'digest': 'abc'}, {'id': '/speech', 'roles': ['speech']}]}
        with patch.object(self.manager, 'inventory', return_value=inventory), patch.object(self.manager, 'worker', return_value={'passed': 5, 'total': 5, 'seconds': 2}):
            self.manager._run('compare', {})
        self.assertEqual(self.store.load()['ollama_model'], 'good')
        self.assertEqual(self.store.load()['vision_model'], 'manual-vision')
        self.assertEqual(self.store.load()['local_model_path'], '')
        self.assertEqual(ModelSelection(self.store).status()['selected'], {'text': 'good'})

    def test_all_models_fail_keeps_manual_models(self):
        with patch.object(self.manager, 'inventory', return_value={'models': [{'id': 'bad', 'roles': ['text']}]}), patch.object(self.manager, 'worker', side_effect=ValueError('OOM')):
            self.manager._run('compare', {})
        self.assertEqual(self.store.load()['ollama_model'], 'manual')
        self.assertEqual(self.manager.status()['selected'], {})
        self.assertIn('OOM', self.manager.status()['results'][0]['error'])

    def test_cancel_then_manual_cannot_be_overwritten_by_comparison(self):
        started, release = threading.Event(), threading.Event()
        def worker(*args):
            started.set()
            release.wait(3)
            return {'passed': 5, 'total': 5, 'seconds': 1}
        with patch.object(self.manager, 'inventory', return_value={'models': [{'id': 'auto', 'roles': ['text']}]}), patch.object(self.manager, 'worker', side_effect=worker):
            self.manager.start('compare', {})
            self.assertTrue(started.wait(2))
            with self.assertRaises(ValueError):
                self.manager.start('compare', {})
            self.manager.manual()
            release.set()
            self.manager.thread.join(3)
        self.assertEqual(self.store.load()['model_selection'], 'manual')
        self.assertEqual(self.store.load()['ollama_model'], 'manual')
        self.assertEqual(self.manager.status()['status'], 'CANCELLED')

    def test_download_allowlist_and_missing_speech_reference(self):
        with self.assertRaises(ValueError):
            self.manager.start('download', {'id': '../../arbitrary'})
        with self.assertRaises(ValueError):
            self.manager.start('compare', {'audio': 'missing.wav'})
        with self.assertRaises(ValueError):
            self.manager.start('compare', {'audio': 'missing.wav', 'reference': '대사'})

    @unittest.skipUnless(os.name == 'nt', 'Windows process tree regression')
    def test_cancel_stops_owned_python_children(self):
        marker = Path(self.temp.name)/'child-started'
        script = f"from pathlib import Path; import time; Path({str(marker)!r}).write_text('ready'); time.sleep(60)"
        command = [sys.executable, '-c', f'import subprocess,sys; subprocess.run([sys.executable,"-c",{script!r}])']
        worker = threading.Thread(target=lambda: self.manager.processes.runner('model-selection', self.manager.cancelled)(command,capture_output=True,text=True), daemon=True)
        worker.start()
        deadline = time.monotonic()+5
        while not marker.exists() and time.monotonic()<deadline:
            time.sleep(.02)
        try:
            self.assertTrue(marker.exists())
            self.manager.cancel()
            worker.join(3)
            self.assertFalse(worker.is_alive(), 'Python descendant retained the output pipe after cancellation')
        finally:
            self.manager.cancel()

    def test_download_failure_never_changes_selection(self):
        response = io.BytesIO(b'{"error":"download failed"}\n')
        with patch('backend.model_selection.ollama', return_value=response):
            self.manager._run('download', {'id': 'qwen3.5:9b', 'compare_after': True})
        self.assertEqual(self.manager.status()['status'], 'FAILED')
        self.assertEqual(self.store.load()['ollama_model'], 'manual')

    def test_successful_download_then_comparison_and_no_automatic_download_during_compare(self):
        with patch.object(self.manager, '_download') as download, patch.object(self.manager, '_compare') as compare:
            self.manager._run('download', {'id': 'qwen3.5:9b', 'compare_after': True})
            download.assert_called_once()
            compare.assert_called_once()
            download.reset_mock()
            self.manager._run('compare', {})
            download.assert_not_called()

    def test_inventory_excludes_cloud_and_deduplicates_identical_weights(self):
        tags = {'models': [{'name': 'local', 'digest': 'one'}, {'name': 'alias', 'digest': 'one'}, {'name': 'remote', 'digest': 'two'}]}
        def response(path, payload=None, **kwargs):
            value = tags if path == 'tags' else {'capabilities': ['completion', 'vision']}
            if payload and payload['model'] == 'remote':
                value['remote_host'] = 'https://cloud.example'
            return io.BytesIO(json.dumps(value).encode())
        with patch('backend.model_selection.ollama', side_effect=response):
            models = self.manager.inventory()['models']
        self.assertEqual([m['id'] for m in models if 'text' in m['roles']], ['local'])

    def test_model_api_requires_auth_and_blocks_conflicting_work(self):
        from backend.server import create_runtime, create_server
        runtime = create_runtime({'AICUT_DB': str(Path(self.temp.name)/'api.db'), 'AICUT_API_KEY': 'test-only'})
        server = create_server('127.0.0.1', 0, runtime)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def request(path, payload=None, authenticated=True):
            req = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/api/runtime/models'+path,
                data=json.dumps(payload).encode() if payload is not None else None,
                headers={'Content-Type':'application/json', **({'Authorization':'Bearer test-only'} if authenticated else {})})
            try:
                with urllib.request.urlopen(req) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as error:
                return error.code, json.load(error)
        try:
            self.assertEqual(request('/status', authenticated=False)[0], 401)
            self.assertEqual(request('/status')[1]['status'], 'IDLE')
            self.assertEqual(request('/download', {'id': 'unknown'})[0], 400)
            with patch.object(runtime.pipeline, 'has_running_jobs', return_value=True):
                self.assertEqual(request('/compare', {})[0], 409)
            self.assertEqual(request('/manual', {})[1]['model_selection'], 'manual')
        finally:
            server.shutdown()
            thread.join(2)
            server.server_close()
            runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
