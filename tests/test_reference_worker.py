import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from backend import reference_worker as worker
from backend.content_intelligence import validate_reference


VIDEO = 'abcdefghijk'
STREAM = 'https://r1---sn-a.googlevideo.com/videoplayback?sig=private-signature'


def metadata(**changes):
    return {'id': VIDEO, 'availability': 'public', 'live_status': 'not_live', 'url': STREAM, 'protocol': 'https',
            'vcodec': 'avc1', 'duration': 15, 'title': '화면 연출', 'channel_id': 'channel',
            'view_count': 70, 'thumbnail': 'https://i.ytimg.com/vi/abcdefghijk/default.jpg?sig=other-secret',
            'http_headers': {'Cookie': 'private-cookie', 'User-Agent': 'YouTube test client'},
            'audienceRetention': 0.5, **changes}


class ReferenceWorkerTest(unittest.TestCase):
    def test_requires_public_finished_video_and_direct_youtube_video_stream(self):
        cases = [{'availability': 'unlisted'}, {'availability': None}, {'id': 'anotherid12'},
                 {'live_status': 'post_live'}, {'live_status': 'is_live'}, {'duration': float('inf')},
                 {'url': 'https://googlevideo.com.example.com/signed'}, {'url': 'https://name@googlevideo.com/a'},
                 {'vcodec': 'none'}, {'url': 'file:///tmp/file'}, {'protocol': 'm3u8_native'}]
        for change in cases:
            with self.subTest(change=change), self.assertRaises(worker.ReferenceAnalysisError):
                worker.public_video(metadata(**change), VIDEO)
        self.assertEqual(worker.public_video(metadata(live_status='was_live'), VIDEO), (STREAM, 15))

    def test_extracts_a_frame_to_memory_and_reads_its_decoded_timestamp(self):
        info = metadata()
        log = (b'[Parsed_showinfo_2 @ ...] config in time_base: 1/30000, frame_rate: 30000/1001\n'
               b'[Parsed_showinfo_2 @ ...] n:   0 pts:  150150 pts_time:5.005 fmt:yuv420p\n')
        with patch.object(worker.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'jpeg', log)) as call:
            self.assertEqual(worker.read_frame('ffmpeg', STREAM, 5, info), (5.005, b'jpeg'))
            argv = call.call_args.args[0]
        self.assertEqual(argv[-1], 'pipe:1')
        self.assertIn('-copyts', argv)
        self.assertIn('YouTube test client', argv)
        self.assertNotIn('private-cookie', repr(argv))

    def test_every_sample_is_considered_and_each_pattern_cites_decoded_frame(self):
        analyzed = []
        def model_reply(model, prompt, data, **kwargs):
            if model == 'vision':
                self.assertEqual(kwargs['images'], [b'jpeg'])
                return {'visible': '자막이 보입니다.' + ' 글자' * 32}
            samples = data['samples']
            analyzed.extend(s['sample_id'] for s in samples)
            return {'patterns': [{'kind': 'SUBTITLE', 'title': '텍스트 강조', 'description': '대사의 주제를 표시',
                                  'sample_ids': [samples[-1]['sample_id']], 'confidence': .6}]}
        def frame(ffmpeg, stream, at, info):
            return at + .005, b'jpeg'
        with patch.object(worker, 'youtube_info', return_value=metadata()), patch.object(worker, 'read_frame', side_effect=frame), \
                patch.object(worker, 'chat', side_effect=model_reply):
            out = worker.analyze(VIDEO, 'text', 'vision', 'ffmpeg', 5, 'tool-dir', packet_characters=230)
        valid = validate_reference(out)
        self.assertEqual(analyzed, ['s0', 's1', 's2'])
        self.assertEqual(valid['public_metrics'], {'views': 70})
        self.assertEqual([r['evidence'][0]['at_sec'] for r in valid['patterns']], [.005, 5.005, 10.005])
        self.assertTrue(valid['media_discarded'])
        self.assertNotIn('sig=', json.dumps(out))
        self.assertNotIn('private-cookie', json.dumps(out))
        self.assertNotIn('audienceRetention', json.dumps(out))

    def test_invalid_citations_fail_and_no_pattern_is_a_valid_result(self):
        samples = [{'sample_id': 's0', 'at_sec': 0, 'observation': '글자가 보입니다'}]
        for kind, ids in [('FRAMING', ['s9']), ('VISUAL_SEQUENCE', ['s0', 's0']), ('MUSIC', ['s0'])]:
            reply = {'patterns': [{'kind': kind, 'sample_ids': ids, 'title': '편집', 'description': '주제 표시',
                                   'confidence': 1}]}
            with patch.object(worker, 'chat', return_value=reply), self.assertRaises(worker.ReferenceAnalysisError):
                worker.infer_patterns('local', samples)
        with patch.object(worker, 'chat', return_value={'patterns': []}):
            self.assertEqual(worker.infer_patterns('local', samples), [])

    def test_expired_stream_refresh_and_repeated_or_missing_frames_do_not_create_evidence(self):
        refreshed = STREAM.replace('private-signature', 'replacement')
        reads = [worker.ReferenceAnalysisError('재생 실패'), (5., b'frame'), (5., b'frame'), None]
        with patch.object(worker, 'youtube_info', side_effect=[metadata(), metadata(url=refreshed)]), \
                patch.object(worker, 'read_frame', side_effect=reads) as read, \
                patch.object(worker, 'observe', return_value='') as observe, patch.object(worker, 'infer_patterns') as infer:
            result = worker.analyze(VIDEO, 'text', 'vision', 'ffmpeg', 5, 'tool-dir')
        self.assertEqual([c.args[1] for c in read.call_args_list], [STREAM, refreshed, refreshed, refreshed])
        observe.assert_called_once_with('vision', b'frame', 5.)
        infer.assert_not_called()
        stats = result['metadata']
        self.assertEqual((stats['sample_target_count'], stats['sample_count'], stats['duplicate_frame_count'],
                          stats['missed_sample_count'], stats['pattern_packet_count']), (3, 1, 1, 1, 0))
        self.assertEqual(result['patterns'], [])

    def test_input_rejects_untrusted_urls_and_cli_error_never_leaks_signed_url(self):
        with patch.object(worker.subprocess, 'run') as run, self.assertRaises(worker.ReferenceAnalysisError):
            worker.youtube_info(STREAM, 'tool-dir')
        run.assert_not_called()
        argv = ['worker', '--video-id', VIDEO, '--vision-model', 'vision', '--model', 'text', '--ffmpeg', 'tool',
                '--interval', '7.5', '--youtube-tools', 'folder']
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(worker.sys, 'argv', argv), patch.object(worker, 'analyze', side_effect=RuntimeError(STREAM)), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(worker.main(), 1)
        self.assertEqual(stdout.getvalue(), '')
        self.assertTrue(stderr.getvalue().startswith('AICUT: '))
        self.assertNotIn(STREAM, stderr.getvalue())
