"""Parent-controlled local sidecar; stdin EOF triggers a graceful shutdown."""
import json
import os
import sys
import threading

from .server import create_runtime, create_server


def main():
    runtime = create_runtime()
    server = create_server('127.0.0.1', 0, runtime)
    runtime.start_scheduler(60, 86400)
    worker = threading.Thread(target=server.serve_forever)
    worker.start()
    print(json.dumps({'port': server.server_port}), flush=True)
    try:
        for line in sys.stdin:
            if line.strip() == 'shutdown':
                break
    finally:
        server.shutdown()
        worker.join()
        runtime.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
