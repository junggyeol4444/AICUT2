import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import broadcast_frame_cache_path, observe_broadcast_frames


class LocalVisionTest(unittest.TestCase):
    def test_broadcast_frame_cache_follows_model_weights_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'video.mkv'; source.write_bytes(b'video')
            output=Path(directory)/'vision.json'
            with patch('backend.local_ai.get_local_model_digest') as digest, \
                 patch('backend.local_ai.subprocess.run', return_value=SimpleNamespace(returncode=0,stdout=b'frame')), \
                 patch('backend.local_ai.chat', side_effect=[{'visible':str(i),'uncertain':''} for i in range(4)]) as chat:
                def observe(identity):
                    digest.return_value=identity
                    cache=broadcast_frame_cache_path(output,'same-model')
                    return observe_broadcast_frames('same-model','ffmpeg',str(source),0,1,1,cache_path=cache)
                self.assertEqual(observe('weights-a')['observations'][0]['payload']['visible'],'0')
                self.assertEqual(observe('weights-a')['observations'][0]['payload']['visible'],'0')
                self.assertEqual(observe('weights-b')['observations'][0]['payload']['visible'],'1')
                self.assertEqual(observe(None)['observations'][0]['payload']['visible'],'2')
                self.assertEqual(observe(None)['observations'][0]['payload']['visible'],'3')
                self.assertEqual(chat.call_count,4)

    def test_sampled_frames_are_point_evidence_not_continuous_events(self):
        def frames(model,ffmpeg,source,story,rows,**kwargs):
            self.assertEqual(model,'selected-vision')
            self.assertEqual(rows,[{'start_sec':10,'end_sec':14},
                                   {'start_sec':14,'end_sec':18},{'start_sec':18,'end_sec':19}])
            return [{'source_time_sec':(row['start_sec']+row['end_sec'])/2,
                     'visible':'화면 상태','uncertain':'동작 결과 불명','basis':'single_sampled_frame'} for row in rows]
        with patch('backend.local_ai.observe_story_frames',side_effect=frames):
            result=observe_broadcast_frames('selected-vision','ffmpeg','source',10,19,4)
        for row in result['observations']:
            self.assertEqual(row['end_sec'],math.nextafter(row['start_sec'],math.inf))
            self.assertEqual(row['payload']['coverage'],'single_frame_only')
            self.assertEqual(row['payload']['uncertain'],'동작 결과 불명')

    def test_invalid_sampling_ranges_do_not_call_a_model(self):
        for start,end,interval in [(0,10,0),(0,10,float('nan')),(0,float('inf'),1),(-1,2,1),(4,4,1)]:
            with patch('backend.local_ai.observe_story_frames') as call,self.assertRaises(ValueError):
                observe_broadcast_frames('selected','ffmpeg','source',start,end,interval)
            call.assert_not_called()
