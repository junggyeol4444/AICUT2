"""Conservative, per-cut calibration for short held-frame runs.

Pixel thresholds come from the supplied footage, not a particular source file.
The result is a restoration proposal, never a claim of perceptual quality.
"""
import math
import statistics

VERSION = 'held-frame-rife-v5-measured-spacing'


def _quartiles(values):
    ordered = sorted(values)
    if len(ordered) < 2:
        return ordered[0], ordered[0]
    q = statistics.quantiles(ordered, n=4, method='inclusive')
    return q[0], q[2]


def propose_repairs(changes):
    """Return (left, right) frame indices; only their interior may change.

    changes[n] is the measured difference between frames n and n+1.
    Uniform motion, still footage, open-ended holds and long pauses are kept.
    """
    values = [float(v) for v in changes]
    if any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError('Invalid frame difference')
    report = {'version': VERSION, 'spans': [], 'threshold': None}
    if len(values) < 4 or not any(values):
        return report
    # A zero difference is below the smallest observed nonzero difference.
    floor = min(v for v in values if v > 0) / 2
    logs = sorted(math.log(max(v, floor)) for v in values)
    total, total2 = sum(logs), sum(v*v for v in logs)
    partial = partial2 = 0.0
    choices = []
    for i, value in enumerate(logs[:-1], 1):
        partial += value
        partial2 += value * value
        if logs[i] == value:
            continue
        cost = partial2 - partial*partial/i
        cost += total2-partial2-(total-partial)**2/(len(logs)-i)
        choices.append((max(cost, 0), i))
    if not choices:
        return report
    _, split = min(choices)
    low, high = logs[:split], logs[split:]
    def likelihood(samples, populations):
        parameters = [(statistics.mean(p), max(statistics.pvariance(p), 1e-12), len(p)/len(samples))
                      for p in populations]
        total = 0.0
        for value in samples:
            terms = [math.log(weight)-math.log(2*math.pi*variance)/2-(value-mean)**2/(2*variance)
                     for mean, variance, weight in parameters]
            peak = max(terms)
            total += peak + math.log(sum(math.exp(term-peak) for term in terms))
        return total
    # BIC prevents arbitrary subdivision of one noisy but steady population.
    if -2*likelihood(logs, [low, high])+5*math.log(len(logs)) >= -2*likelihood(logs, [logs])+2*math.log(len(logs)):
        return report
    # Overlapping populations do not establish a held/moving distinction.
    if statistics.mean(low) + statistics.pstdev(low) >= statistics.mean(high) - statistics.pstdev(high):
        return report
    threshold = math.exp((logs[split-1] + logs[split]) / 2)
    report['threshold'] = threshold
    runs = []
    i = 0
    while i < len(values):
        if values[i] > threshold:
            i += 1
            continue
        first = i
        while i < len(values) and values[i] <= threshold:
            i += 1
        # Need real movement on both sides; never invent the beginning/end.
        if first and i < len(values):
            runs.append((first, i + 1))
    if not runs:
        return report
    q1, q3 = _quartiles([right-left-1 for left, right in runs])
    max_hold = q3 + 1.5 * (q3-q1)
    # Large scene changes are not missing intermediate movement.
    h1, h3 = _quartiles([v for v in values if v > threshold])
    max_change = h3 + 1.5 * (h3-h1)
    report.update(max_hold_frames=max_hold, scene_change_bound=max_change)
    report['spans'] = [[left, right] for left, right in runs
                       if right-left-1 <= max_hold
                       and values[left-1] <= max_change and values[right-1] <= max_change]
    return report
