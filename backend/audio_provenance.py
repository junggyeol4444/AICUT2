"""Evidence identity for safely reusing saved broadcast-audio observations."""
from __future__ import annotations

import hashlib
import json


def audio_observation_fingerprint(observations):
    """Hash the exact stored coarse audio values independently of row order."""
    values=[]
    for item in observations:
        if str(item.get('kind','')).startswith('PRECISION_'):
            continue
        values.append(json.dumps({
            'kind':item['kind'], 'track_index':item.get('track_index'),
            'start_sec':float(item['start_sec']), 'end_sec':float(item['end_sec']),
            'confidence':None if item.get('confidence') is None else float(item['confidence']),
            'payload':item.get('payload',{}),
        },sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')))
    digest=hashlib.sha256()
    for value in sorted(values):
        encoded=value.encode('utf-8');digest.update(len(encoded).to_bytes(8,'big'));digest.update(encoded)
    return digest.hexdigest()


def builtin_audio_settings(options, model_identity):
    """Return only a provable built-in model configuration, never a guess."""
    command=options.get('audio_executable') or []
    if (not options.get('audio_analysis') or not options.get('preprocess')
            or options.get('audio_paths') or not isinstance(command,list)
            or not any(str(arg).replace('\\','/').endswith('/backend/broadcast_audio_worker.py') for arg in command)
            or not model_identity):
        return None
    return {'command':command,'window_sec':options.get('audio_window_sec',1.0),
            'chunk_sec':options.get('audio_analysis_chunk_sec',options.get('analysis_chunk_sec')),
            'model_identity':model_identity}
