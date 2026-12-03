"""Audio samples for faster-whisper that also work with PyAV 19.

faster-whisper 1.2.1 (the newest on PyPI, 2026-12-03) opens files with
``av.open(..., metadata_errors="ignore")`` and accepts any ``av>=11``. PyAV 19.0.0 removed that
argument, so a new install fails before recognising anything with
``TypeError: open() got an unexpected keyword argument 'metadata_errors'`` (checked: PyAV 18.1.1
and older decode, 19.0.0 and 19.0.2 fail). When that happens the same decoding is done here without
the argument: every audio frame of the first track (unreadable frames skipped), resampled by PyAV to
16 kHz mono 16-bit and scaled to float32 like faster-whisper does. Any other error is raised as is.
"""
from __future__ import annotations

import gc

SAMPLE_RATE = 16000
GROUP_SAMPLES = 500000


def _frames(container):
    import av
    iterator = iter(container.decode(audio=0))
    while True:
        try:
            yield next(iterator)
        except StopIteration:
            return
        except av.error.InvalidDataError:
            continue


def _grouped(frames):
    import av
    fifo = av.audio.fifo.AudioFifo()
    for frame in frames:
        frame.pts = None
        fifo.write(frame)
        if fifo.samples >= GROUP_SAMPLES:
            yield fifo.read()
    if fifo.samples > 0:
        yield fifo.read()


def decode_with_pyav(path):
    """faster-whisper's decoding (16 kHz mono, float32 in -1..1) without ``metadata_errors``."""
    import av
    import numpy as np
    resampler = av.audio.resampler.AudioResampler(format='s16', layout='mono', rate=SAMPLE_RATE)
    parts = []
    with av.open(str(path), mode='r') as container:
        for group in _grouped(_frames(container)):
            parts.extend(frame.to_ndarray().reshape(-1) for frame in resampler.resample(group))
        parts.extend(frame.to_ndarray().reshape(-1) for frame in resampler.resample(None))
    # faster-whisper frees the resampler the same way (its issue 390).
    del resampler
    gc.collect()
    samples = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
    return samples.astype(np.float32) / 32768.0


def is_metadata_errors_type_error(error):
    return isinstance(error, TypeError) and 'metadata_errors' in str(error)


def decode_speech_audio(path, decode=None):
    """16 kHz mono float32 samples: faster-whisper's own decoder, or the same decoding without the
    argument PyAV 19 removed. Returns (samples, 'faster_whisper' or 'pyav_without_metadata_errors')."""
    if decode is None:
        from faster_whisper.audio import decode_audio as decode
    try:
        return decode(str(path)), 'faster_whisper'
    except TypeError as error:
        if not is_metadata_errors_type_error(error):
            raise
    return decode_with_pyav(path), 'pyav_without_metadata_errors'
