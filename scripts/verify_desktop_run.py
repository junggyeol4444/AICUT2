"""Observe a real desktop job, then fully decode its generated videos."""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', required=True)
    parser.add_argument('--project', required=True)
    parser.add_argument('--ffmpeg', required=True)
    parser.add_argument('--report', required=True)
    args = parser.parse_args()
    db = sqlite3.connect(Path(args.db).as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    previous = None
    deadline = time.monotonic() + 7200
    report = {'project_id': args.project, 'checks': []}
    try:
        while time.monotonic() < deadline:
            project = dict(db.execute('SELECT * FROM projects WHERE project_id=?', (args.project,)).fetchone())
            steps = [dict(row) for row in db.execute('SELECT step,status FROM pipeline_steps WHERE project_id=?', (args.project,))]
            state = (project['status'], project['progress'], str(steps))
            if state != previous:
                print(json.dumps({'status': project['status'], 'progress': project['progress'], 'steps': steps}), flush=True)
                previous = state
            if project['status'] in ('FAILED', 'NO_CONTENT', 'REVIEW_PENDING', 'EVALUATING'):
                break
            time.sleep(5)
        else:
            raise RuntimeError('Desktop job exceeded the test observation deadline')
        report['project'] = project
        report['steps'] = steps
        report['options'] = json.loads(db.execute('SELECT options_json FROM project_run_options WHERE project_id=?', (args.project,)).fetchone()[0])
        if project['status'] == 'FAILED':
            raise RuntimeError(project['error_message'])
        episodes = [dict(row) for row in db.execute('SELECT * FROM episodes WHERE project_id=?', (args.project,))]
        report['episode_count'] = len(episodes)
        if not episodes:
            report['result'] = 'NO_RENDERABLE_CONTENT'
            return
        destination = Path(report['options']['render_output_directory']).resolve()
        for episode in episodes:
            path = Path(episode['output_mp4_path']).resolve()
            if path.parent != destination or not path.is_file() or path.stat().st_size == 0:
                raise RuntimeError('Output missing or not in selected folder')
            cuts = list(db.execute('SELECT source_start_sec,source_end_sec FROM edit_timeline WHERE episode_id=? AND pacing_mode<>?', (episode['episode_id'], 'CUT')))
            expected = sum(row[1]-row[0] for row in cuts)
            flags = {'capture_output': True, 'encoding': 'utf-8', 'errors': 'replace', 'stdin': subprocess.DEVNULL}
            probe = subprocess.run([str(Path(args.ffmpeg).with_name('ffprobe.exe')), '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)], check=True, **flags)
            media = json.loads(probe.stdout)
            duration = float(media['format']['duration'])
            if abs(duration-expected) > max(.2, len(cuts)/30):
                raise RuntimeError(f'Output duration {duration} disagrees with plan {expected}')
            if not {'video', 'audio'} <= {s['codec_type'] for s in media['streams']}:
                raise RuntimeError('Output is missing video or audio')
            decoded = subprocess.run([args.ffmpeg, '-nostdin', '-v', 'error', '-i', str(path), '-f', 'null', '-'], **flags)
            if decoded.returncode or decoded.stderr.strip():
                raise RuntimeError(decoded.stderr or 'Full decode failed')
            report['checks'].append({'path': str(path), 'duration_sec': duration, 'planned_duration_sec': expected,
                                     'bytes': path.stat().st_size, 'full_decode': 'PASS', 'human_review': episode['review_status']})
            print('VIDEO_VERIFIED ' + str(path), flush=True)
        report['result'] = 'DESKTOP_PIPELINE_AND_OUTPUT_DECODE_PASSED'
    except Exception as error:
        report.update(result='FAILED', error=str(error))
        raise
    finally:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        db.close()


if __name__ == '__main__':
    main()
