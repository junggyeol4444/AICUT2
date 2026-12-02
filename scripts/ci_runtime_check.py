"""Start the packaged runtime (aicut-runtime.exe), ask it for its health and shut it down (CI check).

Usage: python scripts/ci_runtime_check.py <path to aicut-runtime.exe>
The database goes to a temporary folder so no real data is touched. Exit code 0 when /api/health
answers {"status": "ok"} or readiness details; any start-up error prints the runtime's output.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path


def main(executable):
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, 'AICUT_DB': str(Path(folder) / 'aicut.db'), 'AICUT_BACKUP_DIR': str(Path(folder) / 'backup')}
        process = subprocess.Popen([executable], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env=env, text=True, encoding='utf-8', errors='replace')
        lines = []
        found = threading.Event()

        def read():
            for line in process.stdout:
                lines.append(line.rstrip())
                if line.lstrip().startswith('{"port"'):
                    found.set()
        threading.Thread(target=read, daemon=True).start()
        if not found.wait(180):
            process.kill()
            print('\n'.join(lines[-80:]))
            raise SystemExit('runtime did not report its port within 180 s')
        port = json.loads(next(line for line in lines if line.lstrip().startswith('{"port"')))['port']
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f'http://127.0.0.1:{port}/api/health', timeout=60) as response:
            health = json.load(response)
        print('health:', json.dumps(health, ensure_ascii=False)[:2000])
        process.stdin.write('shutdown\n')
        process.stdin.flush()
        try:
            process.wait(60)
        except subprocess.TimeoutExpired:
            process.kill()
            raise SystemExit('runtime did not stop after shutdown')
        if health.get('status') != 'ok':
            raise SystemExit(f'health status: {health.get("status")}')
        print('runtime started, answered and stopped')


if __name__ == '__main__':
    main(sys.argv[1])
