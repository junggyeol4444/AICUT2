"""말·사람이 없는 실제 영상에서 B1·B2·B5 측정 경로를 그대로 돌려 결과를 JSON으로 남긴다.

모델 없이 FFmpeg만 쓴다. 결과는 '측정이 오류 없이 끝나는지와 무엇을 골랐는지'의 기록이며,
고른 시각·위치가 편집에 맞는지는 사람이 화면을 보고 판단해야 한다.

예: python3 scripts/check_no_speech_media.py --source game.ogv --output out/game
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.activity import combine, measure  # noqa: E402
from backend.environment import find_tool  # noqa: E402
from backend.media import probe_media  # noqa: E402
from backend.motion_focus import measure_motion_focus  # noqa: E402
from backend.thumbnail_design import make_drafts  # noqa: E402

CHUNK_SEC = 300.0
CUT_SEC = 4.0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--font', default='Noto Sans CJK KR')
    parser.add_argument('--even-cuts', type=int, default=6, help='영상 전체에 고르게 놓을 4초 컷 수')
    args = parser.parse_args()
    ffmpeg = find_tool('ffmpeg')
    source = str(Path(args.source).resolve())
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    media = probe_media(source).to_dict()
    duration = float(media['duration_sec'])
    report = {'source': Path(source).name, 'media': {key: media.get(key) for key in
              ('duration_sec', 'width', 'height', 'frame_rate', 'audio_tracks')}}

    started = time.time()
    audio = [(source, index) for index in range(int(media.get('audio_tracks') or 0))]
    parts, start = [], 0.0
    while start < duration:
        end = min(duration, start + CHUNK_SEC)
        parts.append(measure(ffmpeg, source, start, end, audio_sources=audio))
        start = end
    activity = combine(parts, duration)
    report['activity'] = {'seconds': round(time.time() - started, 1), 'summary': activity['summary'],
                          'leads': [{key: lead[key] for key in ('peak_sec', 'kind', 'z', 'value', 'baseline')}
                                    | ({'also': sorted(lead['also'])} if lead.get('also') else {})
                                    for lead in activity['leads']]}

    cuts = []
    for lead in activity['leads']:
        begin = max(0.0, lead['peak_sec'] - CUT_SEC / 2)
        cuts.append({'index': len(cuts), 'start_sec': begin, 'end_sec': min(duration, begin + CUT_SEC),
                     'from': f"lead {lead['kind']} {lead['peak_sec']:.2f}s"})
    for number in range(args.even_cuts):
        begin = duration * (number + 0.5) / args.even_cuts - CUT_SEC / 2
        cuts.append({'index': len(cuts), 'start_sec': max(0.0, begin),
                     'end_sec': min(duration, max(0.0, begin) + CUT_SEC), 'from': 'even'})
    started = time.time()
    focus = measure_motion_focus(ffmpeg, source, cuts)
    report['motion_focus'] = {'seconds': round(time.time() - started, 1), 'cuts': [
        {**detail, 'start_sec': round(cut['start_sec'], 2), 'from': cut['from']}
        for cut, detail in zip(cuts, focus['cuts'])]}

    started = time.time()
    drafts = make_drafts(source, duration, {
        'text': '말 없는 영상\n썸네일 배치 확인', 'highlight': '배치', 'font_name': args.font, 'count': 3,
        'layouts': ['bottom_band', 'left_panel', 'top_title']}, output / 'thumbnails',
        size=(media.get('width'), media.get('height')))
    report['thumbnail'] = {'seconds': round(time.time() - started, 1), 'drafts': [
        {key: draft.get(key) for key in ('time_sec', 'layout', 'layout_adjusted_from', 'moving_point', 'path')}
        for draft in drafts['drafts']]}
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
