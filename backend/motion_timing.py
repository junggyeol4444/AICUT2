"""Select temporally spaced interpolation samples from measured image motion.

This checks a translation hypothesis on a uniform image grid. It is not a
semantic quality score; unsupported/static regions do not vote.
"""
import numpy as np
from PIL import Image


def _small(frame):
    image = Image.fromarray(frame)
    image.thumbnail((640, 640))
    return np.asarray(image, dtype=np.float32).mean(axis=2)


def _displacement(a, b):
    window = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    product = np.fft.fft2((b-b.mean())*window)*np.fft.fft2((a-a.mean())*window).conj()
    correlation = np.fft.ifft2(product/np.maximum(abs(product), np.finfo(float).eps)).real
    y, x = np.unravel_index(correlation.argmax(), correlation.shape)
    def peak_delta(left, middle, right):
        denominator = left-2*middle+right
        return .5*(left-right)/denominator if denominator else 0.
    dx = x+peak_delta(correlation[y, (x-1)%a.shape[1]], correlation[y, x], correlation[y, (x+1)%a.shape[1]])
    dy = y+peak_delta(correlation[(y-1)%a.shape[0], x], correlation[y, x], correlation[(y+1)%a.shape[0], x])
    if dx > a.shape[1]/2:
        dx -= a.shape[1]
    if dy > a.shape[0]/2:
        dy -= a.shape[0]
    return np.array([dx, dy])


def _translation_gain(a, b, displacement):
    dx, dy = map(lambda x: int(round(x)), displacement)
    height, width = a.shape
    if (dx == 0 and dy == 0) or abs(dx) >= width or abs(dy) >= height:
        return 0.
    ys, xs = slice(max(0, dy), min(height, height+dy)), slice(max(0, dx), min(width, width+dx))
    first = a[slice(max(0, -dy), min(height, height-dy)), slice(max(0, -dx), min(width, width-dx))]
    # Positive only if measured translation explains more than a static image.
    return max(0., float(np.mean((b[ys, xs]-a[ys, xs])**2)-np.mean((b[ys, xs]-first)**2)))


def choose_samples(left, right, candidates, gap, oversample=2):
    """Return increasing candidate indexes, preserving exact output frame count."""
    nominal = [step*oversample-1 for step in range(1, gap)]
    if gap < 2 or len(candidates) != gap*oversample-1:
        raise ValueError('Interpolation candidate count does not match its clock')
    a, b = _small(left), _small(right)
    if a.shape != b.shape:
        raise ValueError('Interpolation anchors have different dimensions')
    small = [_small(frame) for frame in candidates]
    if any(frame.shape != a.shape for frame in small):
        raise ValueError('Interpolation candidate dimensions changed')
    height, width = a.shape
    scores = np.zeros((gap-1, len(candidates)), dtype=float)
    total_weight, regions = 0., 0
    # Fixed analysis raster/grid is a resource bound, not a source-specific ROI.
    for row in range(3):
        for column in range(3):
            region = (slice(row*height//3, (row+1)*height//3),
                      slice(column*width//3, (column+1)*width//3))
            first, last = a[region], b[region]
            if min(first.shape) < 3:
                continue
            displacement = _displacement(first, last)
            weight = _translation_gain(first, last, displacement)
            if not weight:
                continue
            regions += 1
            total_weight += weight
            positions = np.array([_displacement(first, frame[region]) for frame in small])
            magnitude = float(np.dot(displacement, displacement))
            for step in range(1, gap):
                errors = positions-displacement*(step/gap)
                scores[step-1] += weight*np.sum(errors*errors, axis=1)/magnitude
    report = {'regions': regions, 'changed': False, 'selected': nominal}
    if not total_weight:
        return nominal, report
    scores /= total_weight
    # Order-constrained dynamic programming prevents backwards time jumps.
    costs = scores[0].copy()
    paths = [[i] for i in range(len(candidates))]
    for row in range(1, gap-1):
        next_costs = np.full(len(candidates), np.inf)
        next_paths = [[] for _ in candidates]
        for i in range(row, len(candidates)):
            before = min(range(row-1, i), key=lambda j: (costs[j], sum(abs(p-n) for p,n in zip(paths[j], nominal))))
            next_costs[i] = costs[before]+scores[row, i]
            next_paths[i] = paths[before]+[i]
        costs, paths = next_costs, next_paths
    best = min(range(gap-2, len(candidates)), key=lambda i: (costs[i], sum(abs(p-n) for p,n in zip(paths[i], nominal))))
    selected = paths[best]
    original_error = float(sum(scores[row, index] for row, index in enumerate(nominal)))
    selected_error = float(costs[best])
    # Numerical ties keep the model's nominal samples.
    if original_error-selected_error <= np.finfo(float).eps*max(1., abs(original_error))*scores.size:
        selected, selected_error = nominal, original_error
    report.update(changed=selected != nominal, selected=selected,
                  original_error=original_error, selected_error=selected_error)
    return selected, report
