import sys
import unittest

from backend.motion_worker import stream_frames


class MotionStreamTest(unittest.TestCase):
    def command(self, payload, exit_code=0):
        return [sys.executable, '-c',
                f'import sys; sys.stdout.buffer.write({payload!r}); sys.stdout.flush(); sys.exit({exit_code})']

    def test_bgr_conversion_and_only_selected_frame_retained(self):
        result = stream_frames(self.command(bytes([1, 2, 3, 4, 5, 6])), (1, 1, 3), 2, {1: 8})
        self.assertEqual(list(result), [8])
        self.assertEqual(result[8].tolist(), [[[6, 5, 4]]])

    def test_truncated_extra_and_failed_streams_are_not_accepted(self):
        for payload, count, code in [(b'12', 1, 0), (b'123', 2, 0),
                                     (b'1234', 1, 0), (b'123', 1, 7)]:
            with self.subTest(payload=payload, count=count, code=code):
                with self.assertRaises(RuntimeError):
                    stream_frames(self.command(payload, code), (1, 1, 3), count, {0: 0})
