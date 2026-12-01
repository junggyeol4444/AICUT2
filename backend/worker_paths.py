"""Resolve packaged worker scripts again after a PyInstaller restart."""
from pathlib import Path
import re


def current_worker_command(command):
    result = list(command)
    for index, value in enumerate(result):
        normalized = str(value).replace('\\', '/')
        matched=re.search(r'/_MEI[^/]+/backend/(local_ai|broadcast_audio_worker|speaker_worker|framing_worker)\.py$', normalized)
        if matched:
            result[index] = str(Path(__file__).with_name(matched.group(1)+'.py'))
    return result
