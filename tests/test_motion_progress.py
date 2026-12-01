import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.motion_worker import atomic_json, publish_progress


class MotionProgressTest(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing semantics')
    def test_real_windows_reader_lock_does_not_abort_progress(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'progress.json'
            path.write_text('{"frame": 1}', encoding='utf-8')
            # A reader that does not grant FILE_SHARE_DELETE prevents replace.
            handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0, None)
            if handle == wintypes.HANDLE(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                publish_progress(path, {'frame': 2})
                self.assertEqual(json.loads(path.read_text()), {'frame': 1})
            finally:
                kernel.CloseHandle(handle)
            publish_progress(path, {'frame': 3})
            self.assertEqual(json.loads(path.read_text()), {'frame': 3})

    def test_transient_windows_reader_lock_is_retried(self):
        import os
        replace = os.replace
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'progress.json'
            path.write_text('{"frame": 1}', encoding='utf-8')
            calls = []
            def locked_once(source, target):
                calls.append(target)
                if len(calls) == 1:
                    raise PermissionError(5, 'Access is denied')
                replace(source, target)
            with patch('backend.motion_worker.os.replace', side_effect=locked_once), \
                 patch('backend.motion_worker.time.sleep'):
                publish_progress(path, {'frame': 2})
            self.assertEqual(json.loads(path.read_text()), {'frame': 2})
            self.assertEqual(len(calls), 2)

    def test_locked_progress_does_not_abort_but_result_failure_does(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'progress.json'
            path.write_text('{"frame": 1}', encoding='utf-8')
            with patch('backend.motion_worker.os.replace', side_effect=PermissionError(5, 'locked')), \
                 patch('backend.motion_worker.time.sleep'):
                publish_progress(path, {'frame': 2})
                self.assertEqual(json.loads(path.read_text()), {'frame': 1})
                with self.assertRaises(PermissionError):
                    atomic_json(Path(folder) / 'result.json', {'complete': True})
            publish_progress(path, {'frame': 3})
            self.assertEqual(json.loads(path.read_text()), {'frame': 3})
