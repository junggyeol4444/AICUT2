import unittest
from unittest.mock import patch

from backend.local_ai import build_manifest, connect_mixed_visual_candidates


class LongformChapterBoundariesTest(unittest.TestCase):
    def test_reviewed_cutaway_can_play_between_contiguous_chapters(self):
        transcript = [
            {"start_sec": 10, "end_sec": 12, "text": "왜 고장 났는지부터 볼게요."},
            {"start_sec": 12, "end_sec": 15, "text": "시동이 걸리지 않네요."},
            {"start_sec": 15, "end_sec": 19, "text": "이 배선을 연결하면 됩니다."},
        ]
        spans = [{"first": i, "last": i, "reason": row["text"]} for i, row in enumerate(transcript)]
        story = {"summary": "고장의 원인과 해결", "reason": "고장을 확인하고 배선을 수리한다.",
                 "independence_score": 0.8, "composition_mode": "longform", "ranges": spans,
                 "chapter_plan": [{"ranges": spans[:2]}, {"ranges": spans[2:]}]}
        manifest = build_manifest([story], transcript)
        episode = manifest["episodes"][0]
        episode["metadata"]["chapter_plan"] = story["chapter_plan"]
        frames = [{"source_time_sec": time, "visible": "빠진 전선", "uncertain": "움직임 미확인"}
                  for time in (80, 82)]
        visual = {"events": [{"event_id": "wire", "mentions": [{"start_sec": 80}, {"start_sec": 82}]}],
                  "candidates": [{"candidate_id": "view", "summary": "전선 상태", "event_ids": ["wire"],
                                  "decision": "HOLD", "decision_reason": "검토 대기"}]}
        manifest["candidates"].extend(visual["candidates"])

        def editor(_model, _instruction, data, **_kwargs):
            if "placements" in data:
                return {"decision": "APPROVE", "reason": "원인 설명 뒤에 실제 전선 상태를 제시한다."}
            self.assertEqual([(c["start_sec"], c["end_sec"]) for c in data["existing_speech_cuts"]],
                             [(10, 15), (15, 19)])
            return {"placements": [{"candidate_id": "view", "start_frame": "0", "end_frame": "1",
                                     "before_cut": 1, "role": "전선 상태", "connection": "수리 설명에 앞서 보여 준다."}]}

        with patch("backend.local_ai.chat", side_effect=editor):
            connect_mixed_visual_candidates("model", manifest, frames, transcript, visual)
        self.assertEqual([(c["source_start_sec"], c["source_end_sec"]) for c in episode["timeline"]],
                         [(10, 15), (80, 82), (15, 19)])
        self.assertEqual(episode["metadata"]["mixed_visual_review"]["decision"], "APPROVE")
