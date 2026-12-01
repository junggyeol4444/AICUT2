import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.audio import AudioAnalyzerError, run_audio_analyzer, _normalize


class AudioAnalyzerTest(unittest.TestCase):
    def test_sound_observation_rejects_nonfinite_times_and_payload(self):
        base={'kind':'similarity','track_index':0,'start_sec':1,'end_sec':2,'payload':{'score':.5}}
        for change in ({'start_sec':float('nan')},{'end_sec':float('inf')},
                       {'track_index':.5},{'payload':{'score':float('nan')}}):
            with self.subTest(change=change),self.assertRaises(AudioAnalyzerError):
                _normalize({**base,**change},1,0,5)
        self.assertEqual(_normalize({**base,'track_index':'0'},1,0,5)['track_index'],0)
    def test_external_audio_events_keep_track_and_source_time(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            mic, call = Path(directory) / "mic.wav", Path(directory) / "call.wav"
            mic.touch()
            call.touch()

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"observations": [{
                    "kind": "LAUGHTER", "track_index": 1, "start_sec": 12, "end_sec": 13,
                    "confidence": .95, "payload": {"embedding": [0.1, 0.2]},
                }]}), encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            result = run_audio_analyzer(
                ["audio-model"], [mic, call], output, 100,
                start_sec=10, end_sec=20, window_sec=.5, runner=runner,
            )
            event = result["observations"][0]
            self.assertEqual((event["modality"], event["track_index"], event["kind"]),
                             ("AUDIO", 1, "LAUGHTER"))
            self.assertEqual(result["command"].count("--audio"), 2)

    def test_external_audio_event_rejects_unknown_track(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            mic = Path(directory) / "mic.wav"
            mic.touch()
            output.write_text('{"observations": []}',encoding='utf-8')

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"observations": [{
                    "kind": "SCREAM", "track_index": 3, "start_sec": 10, "end_sec": 11,
                    "payload": {},
                }]}), encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with self.assertRaises(AudioAnalyzerError):
                run_audio_analyzer(
                    ["audio-model"], [mic], output, 100,
                    start_sec=10, end_sec=20, window_sec=1, runner=runner,
                )
            self.assertEqual(json.loads(output.read_text(encoding='utf-8')),{"observations": []})

    def test_success_without_new_output_does_not_reuse_old_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)/'result.json'; audio=Path(directory)/'audio.wav'
            audio.touch()
            original='{"observations": []}'
            output.write_text(original,encoding='utf-8')
            with self.assertRaises(AudioAnalyzerError):
                run_audio_analyzer(['model'],[audio],output,10,start_sec=0,end_sec=5,window_sec=1,
                    runner=lambda *_args,**_kwargs:SimpleNamespace(returncode=0,stdout='',stderr=''))
            self.assertEqual(output.read_text(encoding='utf-8'),original)


if __name__ == "__main__":
    unittest.main()
