import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from backend.environment import SettingsStore
from backend.tool_install import ToolInstaller, extract_binaries


class Response(io.BytesIO):
    @property
    def headers(self):
        return {'Content-Length': str(len(self.getvalue()))}


class ToolInstallTest(unittest.TestCase):
    def archive(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr('release/bin/ffmpeg.exe', b'ffmpeg')
            archive.writestr('release/bin/ffprobe.exe', b'ffprobe')
            archive.writestr('../../outside.txt', b'unsafe')
        return data.getvalue()

    def test_verified_install_updates_settings_and_ignores_other_archive_paths(self):
        data = self.archive()
        checksum = hashlib.sha256(data).hexdigest().encode()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = SettingsStore(root / 'settings.json')
            installer = ToolInstaller(store)
            with patch('backend.tool_install.urllib.request.urlopen', side_effect=lambda url, **kwargs: Response(checksum if url.endswith('.sha256') else data)), patch('backend.tool_install.probe', return_value={'ok': True}):
                installer.run()
            self.assertEqual(installer.status()['status'], 'COMPLETE')
            target = Path(store.load()['ffmpeg_directory'])
            self.assertEqual((target / 'ffmpeg.exe').read_bytes(), b'ffmpeg')
            self.assertFalse((root / 'outside.txt').exists())
            self.assertEqual(list((root / 'tools').glob('ffmpeg-install-*')), [])

    def test_checksum_failure_never_executes_or_changes_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / 'settings.json')
            installer = ToolInstaller(store)
            with patch('backend.tool_install.urllib.request.urlopen', side_effect=lambda url, **kwargs: Response(b'0'*64 if url.endswith('.sha256') else b'bad')), patch('backend.tool_install.probe') as execute:
                installer.run()
            execute.assert_not_called()
            self.assertEqual(installer.status()['status'], 'FAILED')
            self.assertEqual(store.load()['ffmpeg_directory'], '')

    def test_duplicate_binaries_are_rejected(self):
        data = io.BytesIO(self.archive())
        with zipfile.ZipFile(data, 'a') as archive:
            archive.writestr('other/bin/ffmpeg.exe', b'other')
        data.seek(0)
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            extract_binaries(data, Path(directory) / 'bin')
