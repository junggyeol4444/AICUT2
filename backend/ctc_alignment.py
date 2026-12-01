"""Offline CTC alignment primitives; importing this module never loads a model."""
from __future__ import annotations

import math


class AlignmentError(ValueError):
    pass


class NoAlignmentPathError(AlignmentError):
    """Valid inputs, but speech cannot be aligned within the supplied evidence."""
    pass


def speech_onset(probabilities, window_start, step, word_start, word_end):
    """Most likely silence→speech change point inside an ASR word interval.

    Compare the model's speech/non-speech likelihoods, without a guessed delay
    or a hand-picked probability cutoff. All-silence evidence changes nothing.
    This estimates speech activity, not the identity of the spoken word.
    """
    import numpy as np
    values = np.asarray(probabilities, dtype=float)
    if values.ndim != 1 or not np.isfinite(values).all() or np.any((values < 0) | (values > 1)):
        raise AlignmentError('유효한 발화 확률이 필요합니다.')
    if step <= 0 or word_end <= word_start:
        raise AlignmentError('발화 시각 범위가 올바르지 않습니다.')
    first = max(0, int(math.floor((word_start-window_start)/step)))
    last = min(len(values), int(math.ceil((word_end-window_start)/step)))
    if first >= last:
        return None
    values = np.clip(values[first:last], np.finfo(float).eps, 1-np.finfo(float).eps)
    silence = np.r_[0., np.cumsum(np.log1p(-values))]
    speech = np.r_[np.cumsum(np.log(values)[::-1])[::-1], 0.]
    scores = silence+speech
    split = int(np.argmax(scores))
    if split == 0 or split == len(values):
        return None
    baseline = max(scores[0], scores[-1])
    # Floating-point summation can break an exact tie (e.g. every p == .5).
    # This is rounding-error tolerance, not an acoustic acceptance threshold.
    if scores[split]-baseline <= abs(np.spacing(baseline))*len(values):
        return None
    onset = max(word_start, window_start+(first+split)*step)
    return onset if word_start < onset < word_end else None


def acoustically_supported(log_probabilities, tokens, frames):
    """A forced path alone is not evidence: each token needs a winning frame.

    This is a conservative consistency check, not a confidence threshold or
    a claim that accepted word boundaries are perceptually verified.
    """
    import numpy as np
    emissions = np.asarray(log_probabilities)
    # Only frames belonging to this token contribute to its evidence. Taking
    # argmax over the entire recording for every word repeatedly scans the
    # same large matrix without changing the result.
    return all(np.any(emissions[f['start_frame']:f['end_frame']].argmax(axis=-1) == token)
               for token, f in zip(tokens, frames))


def contextual_onset_support(log_probabilities, tokens, frames, groups, blank_id, separator_id):
    """Speech timing evidence between recognized neighbors, not word identity.

    A forced token inside silence is never evidence. Require both adjacent
    words' first syllables to match the recognizer and a nonblank speech frame
    at this word's proposed onset. No delay or probability cutoff is invented.
    """
    import numpy as np
    winners = np.asarray(log_probabilities).argmax(axis=-1)
    supported = [acoustically_supported(log_probabilities, tokens[a:a+1], frames[a:a+1])
                 for _, a, b in groups]
    result = [False] * len(groups)
    for i in range(1, len(groups)-1):
        _, a, b = groups[i]
        onset = frames[a]['start_frame']
        if (not supported[i] and supported[i-1] and supported[i+1]
                and int(winners[onset]) not in (blank_id, separator_id)):
            result[i] = True
    return result


def align_tokens(log_probabilities, tokens, blank_id, token_frame_ranges=None):
    """Return each target token's [first, exclusive-last] acoustic frame interval.

    Standard CTC state transitions retain blanks and require a blank between
    repeated tokens. Scores are evidence for review, not calibrated confidence.
    No threshold or guessed subtitle delay is applied.
    """
    import numpy as np

    emissions = np.asarray(log_probabilities, dtype=np.float64)
    if emissions.ndim != 2 or not emissions.shape[0] or not emissions.shape[1]:
        raise AlignmentError('음성 프레임별 모델 출력이 필요합니다.')
    if np.isnan(emissions).any() or np.isposinf(emissions).any():
        raise AlignmentError('음성 모델 출력에 유효하지 않은 값이 있습니다.')
    if not tokens or type(blank_id) is not int or not 0 <= blank_id < emissions.shape[1]:
        raise AlignmentError('정렬할 대사와 CTC blank 번호가 필요합니다.')
    if any(type(t) is not int or t == blank_id or not 0 <= t < emissions.shape[1] for t in tokens):
        raise AlignmentError('대사에 모델이 지원하지 않는 토큰이 있습니다.')
    minimum = len(tokens) + sum(a == b for a, b in zip(tokens, tokens[1:]))
    if minimum > emissions.shape[0]:
        raise NoAlignmentPathError('대사를 정렬하기에 음성 프레임이 부족합니다.')
    states = np.full(2 * len(tokens) + 1, blank_id, dtype=np.int64)
    states[1::2] = tokens
    allowed = np.ones((len(emissions), len(states)), dtype=bool)
    if token_frame_ranges is not None:
        if len(token_frame_ranges) != len(tokens):
            raise AlignmentError('토큰별 정렬 범위가 일치하지 않습니다.')
        for index, bounds in enumerate(token_frame_ranges):
            if bounds is None:
                continue
            first, last = bounds
            if type(first) is not int or type(last) is not int or not 0 <= first < last <= len(emissions):
                raise AlignmentError('토큰 정렬 범위가 음성을 벗어났습니다.')
            allowed[:first, 2*index+1] = False
            allowed[last:, 2*index+1] = False
    skip_allowed = np.zeros(len(states), dtype=bool)
    skip_allowed[2:] = (states[2:] != blank_id) & (states[2:] != states[:-2])
    previous = np.full(len(states), -np.inf)
    previous[0] = emissions[0, blank_id]
    previous[1] = emissions[0, tokens[0]]
    previous[~allowed[0]] = -np.inf
    trace = np.zeros((len(emissions), len(states)), dtype=np.uint8)
    for frame in range(1, len(emissions)):
        advance = np.r_[-np.inf, previous[:-1]]
        skip = np.r_[-np.inf, -np.inf, previous[:-2]]
        skip[~skip_allowed] = -np.inf
        choices = np.stack((previous, advance, skip))
        trace[frame] = choices.argmax(axis=0)
        previous = choices.max(axis=0) + emissions[frame, states]
        previous[~allowed[frame]] = -np.inf
    state = len(states) - 1 if previous[-1] >= previous[-2] else len(states) - 2
    if not math.isfinite(float(previous[state])):
        raise NoAlignmentPathError('대사와 음성을 연결하는 유효한 정렬 경로가 없습니다.')
    positions = [[] for _ in tokens]
    for frame in range(len(emissions) - 1, -1, -1):
        if state % 2:
            positions[state // 2].append(frame)
        if frame:
            state -= int(trace[frame, state])
    if any(not indexes for indexes in positions):
        raise AlignmentError('일부 대사 토큰에 대응하는 음성 프레임이 없습니다.')
    return [{'start_frame': indexes[-1], 'end_frame': indexes[0] + 1,
             'mean_log_probability': float(emissions[indexes, token].mean())}
            for token, indexes in zip(tokens, positions)]


def frame_intervals_to_seconds(intervals, *, sample_rate, stride_samples, source_start_sec, source_end_sec):
    """Map acoustic frames using the model's actual convolution stride, not clip length."""
    values = (sample_rate, stride_samples, source_start_sec, source_end_sec)
    if (not all(math.isfinite(float(v)) for v in values) or sample_rate <= 0 or stride_samples <= 0
            or source_start_sec < 0 or source_end_sec <= source_start_sec):
        raise AlignmentError('정렬 시각 변환 설정이 올바르지 않습니다.')
    step = stride_samples / sample_rate
    result = []
    previous_end = 0
    for item in intervals:
        start, end = item['start_frame'], item['end_frame']
        if type(start) is not int or type(end) is not int or start < previous_end or end <= start:
            raise AlignmentError('정렬 프레임의 순서 또는 범위가 올바르지 않습니다.')
        first = source_start_sec + start * step
        last = min(source_end_sec, source_start_sec + end * step)
        if first >= last:
            raise AlignmentError('정렬 결과가 원본 구간을 벗어났습니다.')
        result.append({**item, 'start_sec': first, 'end_sec': last})
        previous_end = end
    return result
