import unittest
from unittest.mock import patch
from backend.style_worker import aligned_audio_range, audio_comparison, audio_sample, audio_windows, audio_model_window_limit


class StyleAudioComparisonTest(unittest.TestCase):
    def test_model_window_covers_output_and_speed_changed_source_without_random_truncation(self):
        from types import SimpleNamespace
        processor=SimpleNamespace(feature_extractor=SimpleNamespace(nb_max_samples=48000*4,sampling_rate=48000))
        limit=audio_model_window_limit(processor)
        matches=[{'output_start_sec':0,'output_end_sec':6,'source_start_sec':100,'source_end_sec':112}]
        windows=audio_windows(12,12,matches,model_window_sec=limit)
        self.assertEqual(windows,[(0,2),(2,4),(4,6),(6,9),(9,12)])
        self.assertEqual(windows[0][0],0)
        self.assertEqual(windows[-1][1],12)
        for start,end in windows:
            self.assertLessEqual(end-start,limit)
            source=aligned_audio_range(matches,start,end)
            if source:self.assertLessEqual(source[1]-source[0],limit)
        with self.assertRaises(ValueError):
            audio_model_window_limit(SimpleNamespace(feature_extractor=SimpleNamespace(
                nb_max_samples=0,sampling_rate=48000)))
    def test_windows_split_at_edit_boundaries_and_map_nonlinear_source(self):
        matches=[{'output_start_sec':0,'output_end_sec':3,'source_start_sec':100,'source_end_sec':106},
                 {'output_start_sec':3,'output_end_sec':7,'source_start_sec':10,'source_end_sec':14}]
        windows=audio_windows(7,5,matches)
        self.assertEqual(windows,[(0,3),(3,5),(5,7)])
        self.assertEqual([aligned_audio_range(matches,*w) for w in windows],[(100,106),(10,12),(12,14)])
        self.assertIsNone(aligned_audio_range(matches,2,4))
        self.assertIsNone(aligned_audio_range(matches+[matches[0]],0,2))
        self.assertIsNone(aligned_audio_range([{**matches[0],'alternative_count':2}],0,2))
        self.assertEqual(aligned_audio_range(matches,3,5,include_match=True),((10,12),matches[1]))

    def test_score_delta_does_not_claim_added_effects(self):
        source={'ranked_labels':[{'label':'게임 소리','score':8},{'label':'음악','score':2}],'rms_dbfs':-20}
        output={'ranked_labels':[{'label':'음악','score':9},{'label':'게임 소리','score':3}],'rms_dbfs':-10}
        comparison=audio_comparison(source,output,(10,12),1)
        self.assertEqual(comparison['label_score_deltas'][0]['output_minus_source'],7)
        self.assertEqual(comparison['editing_origin'],'unknown')
        self.assertEqual(comparison['source_audio_track_index'],1)
        match={'output_start_sec':0,'output_end_sec':2,'source_start_sec':10,'source_end_sec':12}
        with_match=audio_comparison(source,output,(10,12),1,match)
        self.assertEqual(with_match['status'],'draft')
        self.assertEqual(with_match['match'],match)

    def test_source_comparison_reads_selected_source_track(self):
        request={'source':'source.mkv','output':'edited.mp4','ffmpeg':'ffmpeg','source_audio_track_index':2,'audio_track_index':1}
        with patch('backend.style_worker.run',return_value=b'audio') as run:
            audio_sample(request,10,12,source=True)
        command=run.call_args.args[0]
        self.assertEqual(command[command.index('-i')+1],'source.mkv')
        self.assertEqual(command[command.index('-map')+1],'0:a:2')
