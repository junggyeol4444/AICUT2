"""Validate encoded audio timing without decoding the video frames."""
from fractions import Fraction


def verify_audio_clock(stream, packets):
    if not packets:
        raise ValueError('오디오 패킷이 없습니다.')
    time_base = Fraction(stream['time_base'])
    sample_rate = int(stream['sample_rate'])
    if time_base <= 0 or sample_rate <= 0:
        raise ValueError('오디오 시간 단위가 올바르지 않습니다.')
    aac_lc = stream.get('codec_name') == 'aac' and stream.get('profile') == 'LC'
    for index, (current, following) in enumerate(zip(packets, packets[1:])):
        delta = int(following['pts']) - int(current['pts'])
        if delta <= 0:
            raise ValueError(f'오디오 재생 시간이 역전되거나 중복됩니다: 패킷 {index}')
        if aac_lc:
            # AAC-LC frames contain 1024 samples. Allow one sample of muxer
            # rounding; the final residual packet has no following packet.
            samples = delta * time_base * sample_rate
            if abs(samples - 1024) > 1:
                raise ValueError(f'오디오 시간표가 불규칙합니다: 패킷 {index}, {float(samples)}샘플')
    return {'sample_rate': sample_rate, 'packets': len(packets), 'verified': True}
