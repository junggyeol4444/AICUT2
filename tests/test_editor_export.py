import csv
import tempfile
import json
from fractions import Fraction
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from backend.editor_export import EditorExportError, editor_frame_rate, export_editor_bundle


class EditorExportTest(unittest.TestCase):
    def test_ntsc_rates_use_exact_frames_and_rational_xml_times_for_long_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'recording.mkv'
            source.touch()
            for label, nominal in [('23.976',24),('29.97',30),('59.94',60)]:
                with self.subTest(rate=label):
                    rate=Fraction(nominal*1000,1001)
                    self.assertEqual(editor_frame_rate(label),rate)
                    self.assertEqual(editor_frame_rate(float(rate)),rate)
                    cuts=[{'source_start_sec':21021,'source_end_sec':21022.001},
                          {'source_start_sec':0,'source_end_sec':1.001}]
                    result=export_editor_bundle(str(source),cuts,directory,fps=label)
                    self.assertEqual(result['frame_cuts'][0]['source_start_frame'],nominal*21000)
                    self.assertEqual(result['frame_cuts'][1]['output_start_frame'],nominal)
                    self.assertEqual(result['frame_rate_fraction'],str(rate))
                    self.assertEqual(result['duration_sec'],2.002)
                    self.assertIn('05:50:00:00',Path(result['edl']).read_text())
                    xml=ET.parse(result['fcpxml'])
                    self.assertEqual(xml.find('.//format').get('frameDuration'),f'1001/{nominal*1000}s')
                    clips=xml.findall('.//asset-clip')
                    self.assertEqual(Fraction(clips[0].get('start')[:-1]),21021)
                    self.assertEqual(Fraction(clips[1].get('offset')[:-1]),Fraction(1001,1000))
                    json.dumps(result)

    def test_fractional_cut_lengths_share_the_render_frame_clock(self):
        from backend.timeline_clock import cut_frame_clock
        cuts=[{'source_start_sec':0,'source_end_sec':.05},
              {'source_start_sec':1,'source_end_sec':1.05}]
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'source.mp4';source.write_bytes(b'fixture')
            result=export_editor_bundle(str(source),cuts,Path(directory)/'out',fps=30)
            clock=result['frame_cuts']
            self.assertEqual([c['frame_count'] for c in clock],cut_frame_clock(cuts,30)[1])
            self.assertEqual([c['frame_count'] for c in clock],[2,1])
            self.assertEqual([c['output_start_frame'] for c in clock],[0,2])
            xml=ET.parse(result['fcpxml'])
            self.assertEqual(xml.find('.//sequence').attrib['duration'],'3/30s')
            self.assertEqual([c.attrib['duration'] for c in xml.findall('.//asset-clip')],['2/30s','1/30s'])
            self.assertIn('00:00:01:00 00:00:01:01 00:00:00:02 00:00:00:03',Path(result['edl']).read_text())
            self.assertEqual(result['duration_sec'],.1)

    def test_exports_non_linear_active_cuts_to_fcpxml_edl_and_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "live show.mp4"
            source.write_bytes(b"video")
            result = export_editor_bundle(str(source), [
                {"cut_id": "ending", "source_start_sec": 50, "source_end_sec": 55,
                 "pacing_mode": "KEEP", "scene_role": "PAYOFF"},
                {"cut_id": "removed", "source_start_sec": 20, "source_end_sec": 30,
                 "pacing_mode": "CUT"},
                {"cut_id": "hook", "source_start_sec": 5, "source_end_sec": 8,
                 "pacing_mode": "TRIM", "pacing_reason": "fast hook"},
            ], Path(directory) / "exports", fps=30)
            clips = ET.parse(result["fcpxml"]).findall(".//asset-clip")
            with open(result["csv"], encoding="utf-8-sig") as stream:
                rows = list(csv.DictReader(stream))
            edl = Path(result["edl"]).read_text()
        self.assertEqual([clip.attrib["name"] for clip in clips], ["ending", "hook"])
        self.assertEqual([row["cut_id"] for row in rows], ["ending", "hook"])
        self.assertIn("00:00:50:00 00:00:55:00", edl)
        self.assertEqual((result["active_cut_count"], result["duration_sec"]), (2, 8))

    def test_rejects_missing_source_invalid_fps_and_empty_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            source.write_bytes(b"video")
            with self.assertRaises(EditorExportError):
                export_editor_bundle("missing.mp4", [], directory)
            with self.assertRaises(EditorExportError):
                export_editor_bundle(str(source), [], directory)
            with self.assertRaises(EditorExportError):
                export_editor_bundle(str(source), [{
                    "source_start_sec": 0, "source_end_sec": 1, "pacing_mode": "KEEP",
                }], directory, fps=29)


if __name__ == "__main__":
    unittest.main()
