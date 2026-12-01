import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from backend.resolve_import import frame_ranges, import_csv


class ResolveImportTest(unittest.TestCase):
    def test_non_linear_exclusive_endpoints_and_cut(self):
        rows = [dict(source_in_sec=1, source_out_sec=1.5),
                dict(pacing_mode="CUT"), dict(source_in_sec=0, source_out_sec=.5)]
        self.assertEqual(frame_ranges(rows, 24, 48), [(24, 35), (0, 11)])

    def test_rejects_invalid_timing_and_unimplemented_speed(self):
        for start, end in [(0, float('nan')), (-1, 1), (1, 1), (0, 3), (0, .001)]:
            with self.assertRaises(ValueError):
                frame_ranges([dict(source_in_sec=start, source_out_sec=end)], 24, 48)
        with self.assertRaises(ValueError):
            frame_ranges([dict(source_in_sec=0, source_out_sec=1, pacing_mode='SPEED_UP')], 24, 48)

    def test_fractional_fps(self):
        self.assertEqual(frame_ranges([dict(source_in_sec=0, source_out_sec=1)], '29.97', 60), [(0, 29)])

    def test_no_content_does_not_access_resolve(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'empty.csv'
            path.write_text('source_file,source_in_sec,source_out_sec,pacing_mode\nx,0,1,CUT\n')
            resolve = Mock()
            self.assertEqual(import_csv(resolve, path)['status'], 'NO_CONTENT')
            self.assertEqual(resolve.mock_calls, [])

    def test_creates_new_timeline_with_order_and_checks_duration(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / '한국어 영상.mp4'
            source.touch()
            path = Path(folder) / 'edit.csv'
            with path.open('w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(['source_file', 'source_in_sec', 'source_out_sec'])
                writer.writerows([[source, 1, 1.5], [source, 0, .5]])
            resolve = Mock()
            project = resolve.GetProjectManager.return_value.GetCurrentProject.return_value
            pool = project.GetMediaPool.return_value
            item = Mock()
            item.GetClipProperty.return_value = {'FPS': '24', 'Frames': '48'}
            pool.ImportMedia.return_value = [item]
            project.GetSetting.return_value = '24'
            timeline = pool.CreateTimelineFromClips.return_value
            timeline.GetItemListInTrack.return_value = [Mock(GetDuration=lambda: 12), Mock(GetDuration=lambda: 12)]
            self.assertEqual(import_csv(resolve, path)['frames'], 24)
            infos = pool.CreateTimelineFromClips.call_args.args[1]
            self.assertEqual([(i['startFrame'], i['endFrame']) for i in infos], [(24, 35), (0, 11)])
            pool.AppendToTimeline.assert_not_called()
