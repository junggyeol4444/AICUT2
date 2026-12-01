"""Real input integration check. Technical cuts are not AI recommendations."""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.database import Database
from backend.pipeline import PipelineManager
from backend.media import probe_media
from backend.render import RenderPlan, render


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--settings', required=True)
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    os.environ['AICUT_SETTINGS_FILE'] = str(Path(args.settings).resolve())
    database = Database(output / 'test.sqlite3')
    source = str(Path(args.source).resolve())
    project = database.create_project({'file_path': source, 'name': '실제 원본 기술 검증'})
    manager = PipelineManager(database)
    report = {'source': source, 'scope': 'Full audio preprocessing; short technical render, not AI highlights'}
    try:
        print('FULL_PREPROCESS_STARTED', flush=True)
        report['job'] = manager.run_sync(project['project_id'], options={
            'preprocess': True, 'preprocess_audio_only': True, 'audio_analysis': True,
            'analysis_chunk_sec': 300, 'output_directory': str(output / 'analysis'),
        })
        report['project'] = database.get_project(project['project_id'])
        if report['project']['status'] == 'FAILED':
            raise RuntimeError('Pipeline failed; inspect report')
        print('FULL_PREPROCESS_COMPLETE', flush=True)
        report['render'] = render(RenderPlan(source, str(output / '기능검증_자동선정아님.mp4'), (
            {'source_start_sec': 3, 'source_end_sec': 5, 'pacing_mode': 'KEEP'},
            {'source_start_sec': 0, 'source_end_sec': 2, 'pacing_mode': 'KEEP'},
        )))
        report['output_media'] = probe_media(report['render']['output_path']).to_dict()
        if abs(report['output_media']['duration_sec'] - 4) > .1:
            raise RuntimeError('Unexpected technical render duration')
        report['status'] = 'TECHNICAL_CHECK_PASSED_AI_NOT_TESTED'
        print(report['status'], flush=True)
    except Exception as exc:
        report.update(status='FAILED', error=str(exc))
        raise
    finally:
        manager.shutdown()
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
