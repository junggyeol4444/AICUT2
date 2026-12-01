"""Exercise real pipe decoding with a Korean Windows locale default."""
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from backend.package import PackageError, extract_thumbnails
from backend.stt import SttError, transcribe_range


class MediaToolEncodingTest(unittest.TestCase):
    def test_tool_failures_keep_korean_diagnostics_with_cp949_default(self):
        message = '한글 영상 처리 실패'
        # Include an invalid UTF-8 byte as tools may emit mixed diagnostic bytes.
        script = (
            "import sys; sys.stdout.buffer.write('한글 경로'.encode('utf-8'));"
            f"sys.stderr.buffer.write({message!r}.encode('utf-8') + b'\\xff');"
            "sys.exit(1)"
        )

        def runner(command, **kwargs):
            with patch('subprocess._text_encoding', return_value='cp949'):
                return subprocess.run([sys.executable, '-c', script], **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            with patch('backend.package.find_tool', return_value='ffmpeg'):
                with self.assertRaisesRegex(PackageError, message):
                    extract_thumbnails('원본.mkv', [0], directory, runner)
            with patch('backend.stt.find_tool', return_value='ffmpeg'):
                with self.assertRaisesRegex(SttError, message):
                    transcribe_range(['stt'], ['대사.wav'], 10, directory,
                                     start_sec=1, end_sec=2, runner=runner)


if __name__ == '__main__':
    unittest.main()
