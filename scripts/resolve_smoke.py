"""Invoke inside Resolve in the dedicated integration test project only."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.editor_export import export_editor_bundle
from backend.resolve_import import import_csv

project = resolve.GetProjectManager().GetCurrentProject()
assert project.GetName().startswith("AICUT2 Integration Test"), "Open the dedicated test project first"
source = ROOT / '.build/environment-smoke/검증 영상.mp4'
output = ROOT / '.build/resolve-smoke'
output.mkdir(parents=True, exist_ok=True)
try:
    if project.GetTimelineCount() == 0:
        assert project.SetSetting('timelineFrameRate', '24')
    bundle = export_editor_bundle(str(source), [
        dict(source_start_sec=1, source_end_sec=1.5, pacing_mode='KEEP'),
        dict(source_start_sec=0, source_end_sec=.5, pacing_mode='KEEP'),
    ], output, fps=24)
    result = import_csv(resolve, bundle['csv'])
    timeline = project.GetCurrentTimeline()
    result['audio_clips'] = len(timeline.GetItemListInTrack('audio', 1) or [])
    result['video_offsets'] = [c.GetLeftOffset() for c in timeline.GetItemListInTrack('video', 1)]
    assert result['audio_clips'] == 2, result
    assert result['video_offsets'] == [24, 0], result
    result['saved'] = resolve.GetProjectManager().SaveProject()
except Exception as exc:
    result = {'status': 'FAILED', 'error': str(exc)}
(output / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
print('AICUT2 integration test:', result)
