"""Executable entry point used by PyInstaller."""
import sys

if __name__ == '__main__':
    if sys.argv[1:2] == ['--subtitle-style-worker']:
        from backend.subtitle_style_worker import worker_main
        worker_main(*sys.argv[2:])
    else:
        from backend.desktop import main
        main()
