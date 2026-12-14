"""Measure how a finished video was edited: cuts, burned-in captions and sound effects.

Pure measurement helpers (numpy only) used by ``reference_style_worker.py``, which
decodes the video with FFmpeg and runs the local text-reading (OCR) and sound
models. Every number here is a measurement of the finished video, not of the
editor's intent; thresholds are fixed values checked on public footage with
synthetic edits (see docs/USER-REQUIREMENTS-AUDIT.ko.md, C2).
"""
from __future__ import annotations

import math
from collections import Counter, deque
from difflib import SequenceMatcher

import numpy as np

VERSION = 1

# ---------------------------------------------------------------------------
# Cuts
# ---------------------------------------------------------------------------

CUT_FRAME = (90, 160)          # (height, width) of the gray frames the cut pass reads
MIN_CUT_DIFFERENCE = 4.0       # mean absolute difference (0-255) a cut must reach
LOCAL_RATIO = 3.5              # ... and this many times the motion level around it
ISOLATION = 1.8                # ... and this many times the frames just before and after
JUMP_SIMILARITY = 0.8          # correlation of the two sides above which a cut keeps the same picture
ZOOM_SIMILARITY = 0.85         # correlation a zoomed crop must reach to count as a punch-in/out
ZOOM_GAIN = 0.08               # ... and how much better than the plain comparison it must be
ZOOM_SCALES = (1.12, 1.2, 1.3, 1.42, 1.56, 1.75, 2.0)
FLASH_GAP_SEC = 0.25           # two spikes this close that return to the same picture are a flash
DUPLICATE_DIFFERENCE = 0.6     # below this two frames are repeats (low frame-rate footage in a faster file)
# Jump cuts on a still camera (a person in front of a fixed background, an avatar over a still scene) change
# only the part with the person, so the whole-frame change stays below the whole-frame test. The frame is
# also split into a grid, and a cut is a one-frame spike inside cells, tested like the whole frame against
# each cell's own motion around it, while the camera is still (part of the picture does not move) and the
# whole changing area changed far more at that frame than just before and after (a moving object passing
# through cells does not). Caption areas are left out: captions also appear in one frame. The values were
# chosen on public test footage and a rendered avatar (C17, 2026-12-03), not learned from the user's videos.
LOCAL_GRID = (4, 4)            # rows, columns of the 90x160 cut frame
LOCAL_MIN_DIFFERENCE = 8.0     # mean absolute difference (0-255) inside a cell
LOCAL_CELL_RATIO = 3.5         # ... and this many times that cell's motion level around it
LOCAL_USABLE_SHARE = 0.5       # cells with less than this share outside caption areas are not used
LOCAL_STILL_LEVEL = 1.0        # a cell whose motion level around the frame is below this is still
LOCAL_STILL_SHARE = 0.3        # ... and at least this share of the cells must be still (a still camera)
LOCAL_NOISE = 2.0              # cells changing this much in the frame or its neighbours form the changing area
LOCAL_AREA_ISOLATION = 3.0     # the changing area's change at the cut over its change just before and after


def _small(frame):
    """Halve a gray frame by 2x2 averaging (float32)."""
    value = np.asarray(frame, dtype=np.float32)
    height, width = value.shape[0] // 2 * 2, value.shape[1] // 2 * 2
    value = value[:height, :width]
    return (value[0::2, 0::2] + value[1::2, 0::2] + value[0::2, 1::2] + value[1::2, 1::2]) / 4


def correlation(first, second):
    a = np.asarray(first, dtype=np.float64).ravel()
    b = np.asarray(second, dtype=np.float64).ravel()
    a, b = a - a.mean(), b - b.mean()
    denominator = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return float((a * b).sum() / denominator) if denominator > 1e-9 else 0.0


def resize(image, height, width):
    """Bilinear resize of a 2-D array (numpy only)."""
    image = np.asarray(image, dtype=np.float32)
    source_height, source_width = image.shape
    ys = (np.arange(height) + 0.5) * source_height / height - 0.5
    xs = (np.arange(width) + 0.5) * source_width / width - 0.5
    ys, xs = np.clip(ys, 0, source_height - 1), np.clip(xs, 0, source_width - 1)
    y0, x0 = np.floor(ys).astype(int), np.floor(xs).astype(int)
    y1, x1 = np.minimum(y0 + 1, source_height - 1), np.minimum(x0 + 1, source_width - 1)
    wy, wx = (ys - y0)[:, None], (xs - x0)[None, :]
    top = image[y0][:, x0] * (1 - wx) + image[y0][:, x1] * wx
    bottom = image[y1][:, x0] * (1 - wx) + image[y1][:, x1] * wx
    return top * (1 - wy) + bottom * wy


def zoom_match(wide, close, scales=ZOOM_SCALES):
    """Best correlation of ``close`` with an enlarged crop of ``wide``: (score, scale, center_x, center_y)."""
    wide, close = np.asarray(wide, np.float32), np.asarray(close, np.float32)
    height, width = wide.shape
    best = (correlation(wide, close), 1.0, 0.5, 0.5)
    for scale in scales:
        crop_height, crop_width = int(round(height / scale)), int(round(width / scale))
        if crop_height < 4 or crop_width < 4:
            continue
        step_y = max(1, (height - crop_height) // 6)
        step_x = max(1, (width - crop_width) // 8)
        for top in range(0, height - crop_height + 1, step_y):
            for left in range(0, width - crop_width + 1, step_x):
                score = correlation(resize(wide[top:top + crop_height, left:left + crop_width], height, width), close)
                if score > best[0]:
                    best = (score, scale, (left + crop_width / 2) / width, (top + crop_height / 2) / height)
    return best


def classify_cut(before, after):
    """Hard cut, jump cut (same picture continues) or punch-in/out (the same picture enlarged or reduced)."""
    a, b = _small(before), _small(after)
    same = correlation(a, b)
    result = {'similarity': round(same, 3)}
    enlarged = zoom_match(a, b)
    reduced = zoom_match(b, a)
    if enlarged[1] > 1 and enlarged[0] >= ZOOM_SIMILARITY and enlarged[0] - same >= ZOOM_GAIN and enlarged[0] >= reduced[0]:
        return {**result, 'kind': 'punch_in', 'zoom': enlarged[1], 'center': [round(enlarged[2], 3), round(enlarged[3], 3)],
                'zoom_similarity': round(enlarged[0], 3)}
    if reduced[1] > 1 and reduced[0] >= ZOOM_SIMILARITY and reduced[0] - same >= ZOOM_GAIN:
        return {**result, 'kind': 'punch_out', 'zoom': reduced[1], 'center': [round(reduced[2], 3), round(reduced[3], 3)],
                'zoom_similarity': round(reduced[0], 3)}
    return {**result, 'kind': 'jump' if same >= JUMP_SIMILARITY else 'hard'}


class CutDetector:
    """Streaming cut detector on small gray frames (``CUT_FRAME`` sized uint8 arrays).

    A cut is a single-frame spike in the mean absolute difference between consecutive
    frames: at least ``MIN_CUT_DIFFERENCE``, ``LOCAL_RATIO`` times the median difference
    within ``window_sec`` around it, and ``ISOLATION`` times the frames just before and
    after. A decision needs ``window_sec`` of later frames, so frames are kept in a short
    ring buffer and the two sides of each cut are classified when it is decided.
    """

    def __init__(self, fps, *, window_sec=1.0, keep_every=None, regions=None):
        if not fps or fps <= 0:
            raise ValueError('프레임 속도가 올바르지 않습니다.')
        self.fps = float(fps)
        self.window = max(2, int(round(window_sec * self.fps)))
        self.buffer = deque(maxlen=self.window + 3)
        self.differences = []
        self.luma = []
        self.cuts = []
        self.flashes = []
        self._flash_end = -1
        self.previous = None
        self.index = -1
        # Thumbnails for gradual transitions, about ten per second.
        self.keep_every = keep_every or max(1, int(round(self.fps / 10)))
        self.thumbnails = []
        # Optional regions (x0, y0, x1, y1 in 0-1) whose own frame differences are recorded,
        # used to time caption changes between text-reading samples.
        self.regions = list(regions or [])
        self.region_differences = [[] for _ in self.regions]
        self._previous_regions = None
        # Grid cells for jump cuts on a still camera (see LOCAL_GRID).
        self.cell_differences = []
        self.local_jumps = []
        self._cells = None

    def _grid(self, shape):
        """(y0, y1, x0, x1, usable mask or None) per grid cell, and which cells are used."""
        height, width = shape
        covered = np.zeros(shape, dtype=bool)
        for x0, y0, x1, y1 in self.regions:
            covered[max(0, int(y0 * height) - 1):min(height, int(math.ceil(y1 * height)) + 1),
                    max(0, int(x0 * width) - 1):min(width, int(math.ceil(x1 * width)) + 1)] = True
        rows = np.linspace(0, height, LOCAL_GRID[0] + 1).astype(int)
        columns = np.linspace(0, width, LOCAL_GRID[1] + 1).astype(int)
        cells = []
        for y0, y1 in zip(rows[:-1], rows[1:]):
            for x0, x1 in zip(columns[:-1], columns[1:]):
                usable = ~covered[y0:y1, x0:x1]
                share = float(usable.mean())
                cells.append((y0, y1, x0, x1, None if share == 1.0 else usable, share >= LOCAL_USABLE_SHARE))
        return cells

    def push(self, frame):
        frame = np.asarray(frame, dtype=np.uint8)
        self.index += 1
        current = frame.astype(np.int16)
        delta = np.abs(current - self.previous) if self.previous is not None else None
        difference = float(delta.mean()) if delta is not None else 0.0
        self.differences.append(difference)
        if self._cells is None:
            self._cells = self._grid(frame.shape)
        self.cell_differences.append(np.array(
            [0.0 if delta is None or not used else float((delta[y0:y1, x0:x1] if usable is None
                                                         else delta[y0:y1, x0:x1][usable]).mean())
             for y0, y1, x0, x1, usable, used in self._cells], dtype=np.float32))
        self.luma.append(float(frame.mean()))
        if self.regions:
            height, width = frame.shape
            crops = [current[int(y0 * height):max(int(y0 * height) + 1, int(math.ceil(y1 * height))),
                             int(x0 * width):max(int(x0 * width) + 1, int(math.ceil(x1 * width)))]
                     for x0, y0, x1, y1 in self.regions]
            for index, crop in enumerate(crops):
                self.region_differences[index].append(
                    float(np.abs(crop - self._previous_regions[index]).mean()) if self._previous_regions else 0.0)
            self._previous_regions = crops
        self.previous = current
        self.buffer.append((self.index, frame))
        if self.index % self.keep_every == 0:
            self.thumbnails.append((self.index, _small(_small(frame))))
        decided = self.index - self.window
        if decided >= 1:
            self._decide(decided)

    def _frame(self, index):
        for number, frame in self.buffer:
            if number == index:
                return frame
        return None

    def _decide(self, index):
        if not self._decide_whole(index):
            self._decide_local(index)

    def _decide_local(self, index):
        """A jump cut inside grid cells (a still camera): see LOCAL_GRID."""
        cells = self.cell_differences
        # A repeated frame changes nowhere; the whole-frame mean is too coarse here (a small moving
        # avatar over a still picture keeps it under DUPLICATE_DIFFERENCE).
        moving = lambda j: float(cells[j].max()) >= DUPLICATE_DIFFERENCE
        if not moving(index):
            return
        earlier = [j for j in range(max(1, index - self.window), index) if moving(j)]
        later = [j for j in range(index + 1, min(len(cells), index + self.window + 1)) if moving(j)]
        if not earlier or not later:
            return
        current = cells[index]
        local = np.median(np.array([cells[j] for j in earlier + later]), axis=0)
        used = np.array([cell[5] for cell in self._cells])
        if not used.any() or float((local[used] < LOCAL_STILL_LEVEL).mean()) < LOCAL_STILL_SHARE:
            return
        before_change, after_change = cells[earlier[-1]], cells[later[0]]
        neighbours = np.maximum(before_change, after_change)
        spikes = (used & (current >= LOCAL_MIN_DIFFERENCE) & (current >= LOCAL_CELL_RATIO * np.maximum(local, 1.0))
                  & (current >= ISOLATION * np.maximum(neighbours, 1.0)))
        if not spikes.any():
            return
        area = used & (np.maximum(current, neighbours) >= LOCAL_NOISE)
        nearby = max(float(before_change[area].mean()), float(after_change[area].mean()))
        if float(current[area].mean()) < LOCAL_AREA_ISOLATION * max(nearby, 0.5):
            return
        before, after = self._frame(index - 1), self._frame(index)
        if before is None or after is None:
            return
        kind = classify_cut(before, after)
        if kind['kind'] != 'jump':
            return
        self.local_jumps.append({'frame': index, 'time_sec': round(index / self.fps, 3),
                                 'difference': round(float(current[spikes].max()), 2),
                                 'local_difference': round(float(local[spikes].max()), 2), **kind,
                                 'basis': 'local_change', 'cells': [int(cell) for cell in np.flatnonzero(spikes)],
                                 '_before': before, '_after': after})

    def _decide_whole(self, index):
        """The whole-frame test; True when it found a cut or a flash here."""
        values = self.differences
        value = values[index]
        if value < MIN_CUT_DIFFERENCE:
            return False
        # Repeated frames (12 fps animation in a 30 fps file, frozen game captures) are not motion:
        # compare with the picture changes around this one, skipping repeats.
        earlier = [v for v in values[max(1, index - self.window):index] if v >= DUPLICATE_DIFFERENCE]
        later = [v for v in values[index + 1:index + self.window + 1] if v >= DUPLICATE_DIFFERENCE]
        # A flash's return to the picture is not the motion level around it.
        gap = max(1, int(round(FLASH_GAP_SEC * self.fps)))
        around = earlier + [v for position, v in enumerate(values[index + 1:index + self.window + 1], 1)
                            if v >= DUPLICATE_DIFFERENCE and not (position <= gap and v >= 0.5 * value)]
        local = float(np.median(around)) if around else 0.0
        if value < LOCAL_RATIO * max(local, 1.0):
            return False
        neighbours = max(earlier[-1] if earlier else 0.0, later[0] if later else 0.0)
        if value < ISOLATION * neighbours:
            return self._maybe_flash(index, value)
        before, after = self._frame(index - 1), self._frame(index)
        if before is None or after is None:
            return False
        self.cuts.append({'frame': index, 'time_sec': round(index / self.fps, 3), 'difference': round(value, 2),
                          'local_difference': round(local, 2), **classify_cut(before, after),
                          '_before': before, '_after': after})
        return True

    def _maybe_flash(self, index, value):
        """The picture jumps away and back within ``FLASH_GAP_SEC`` (a white flash, a one-frame insert)."""
        if index <= self._flash_end:
            return True
        gap = max(1, int(round(FLASH_GAP_SEC * self.fps)))
        for back in range(index + 1, min(len(self.differences), index + gap + 1)):
            if self.differences[back] < 0.5 * value:
                continue
            before, away, after = self._frame(index - 1), self._frame(index), self._frame(back)
            if (before is not None and away is not None and after is not None
                    and correlation(_small(before), _small(away)) < 0.5
                    and correlation(_small(before), _small(after)) >= JUMP_SIMILARITY):
                self.flashes.append({'time_sec': round(index / self.fps, 3), 'duration_sec': round((back - index) / self.fps, 3),
                                     'kind': 'flash'})
                self._flash_end = back
                return True
            return False
        return False

    def _returned(self, before, after, cells):
        """Whether the given grid cells look the same again (the change went away)."""
        delta = np.abs(before.astype(np.int16) - after.astype(np.int16))
        return all(float(delta[y0:y1, x0:x1].mean()) < LOCAL_MIN_DIFFERENCE
                   for position, (y0, y1, x0, x1, _, _) in enumerate(self._cells) if position in cells)

    def _local_cuts(self, cuts, flashes):
        """Grid-cell jump cuts that are not part of a whole-frame cut or flash, nor a change that went away
        again within ``FLASH_GAP_SEC`` (a blink, a pop-up)."""
        gap = FLASH_GAP_SEC * self.fps
        taken = [cut['frame'] for cut in cuts] + [round(flash['time_sec'] * self.fps) for flash in flashes]
        kept, skip = [], set()
        jumps = self.local_jumps
        for position, jump in enumerate(jumps):
            if position in skip or any(abs(jump['frame'] - frame) <= gap for frame in taken):
                continue
            following = jumps[position + 1] if position + 1 < len(jumps) else None
            if (following is not None and following['frame'] - jump['frame'] <= gap
                    and self._returned(jump['_before'], following['_after'], set(jump['cells']) | set(following['cells']))):
                skip.add(position + 1)
                continue
            kept.append(jump)
        return kept

    def finish(self):
        for index in range(max(1, self.index - self.window + 1), self.index + 1):
            self._decide(index)
        cuts, flashes = merge_flashes(self.cuts, self.fps)
        flashes = sorted(flashes + self.flashes, key=lambda item: item['time_sec'])
        cuts = sorted(cuts + self._local_cuts(cuts, flashes), key=lambda item: item['frame'])
        for cut in cuts + flashes:
            cut.pop('_before', None)
            cut.pop('_after', None)
        gap = FLASH_GAP_SEC * self.fps
        taken = [cut['frame'] for cut in cuts] + [round(flash['time_sec'] * self.fps) for flash in flashes]
        near = {frame + shift for frame in taken for shift in range(-int(math.ceil(gap)), int(math.ceil(gap)) + 1)}
        weak = weak_picture_changes(self.cell_differences, [cell[5] for cell in self._cells or ()], self.fps,
                                    skip_frames=near)
        fades = luma_fades(self.luma, self.fps, cuts)
        gradual = fades + [item for item in gradual_transitions(self.thumbnails, self.luma, self.fps, cuts)
                           if not any(fade['start_sec'] - 0.3 <= item['time_sec'] <= fade['end_sec'] + 0.3 for fade in fades)]
        return {'cuts': cuts, 'flashes': flashes, 'gradual': sorted(gradual, key=lambda item: item['time_sec']),
                'frames': self.index + 1, 'fps': self.fps, 'weak_changes': weak}


# ---------------------------------------------------------------------------
# Jump cuts that barely show in the picture, confirmed by the sound (C18)
# ---------------------------------------------------------------------------
# A jump cut on a still camera where the person hardly moved changes the picture too little for the
# grid-cell test above. Two weak signs together still mark it: a one-frame change in part of the picture
# that is small but clearly above that part's own motion around it, and, at the same instant, a splice in
# the sound (the sound just before and just after differ much more than sound 10 ms apart usually does, or
# the waveform jumps). Editors cut picture and sound together at a frame boundary, so the splice is looked
# for at that boundary, shifted by the file's own sound delay, which is estimated from all the weak picture
# changes at once. Periodic encoder keyframes also make one-frame picture changes (the noise pattern is
# redrawn), so at a keyframe the picture change must be clearly larger. Thresholds were chosen on synthetic
# speech and a rendered figure with cuts made at frame boundaries (2026-12-14, see the audit document),
# not on real broadcasts.
WEAK_WINDOW_SEC = 0.5          # the motion level a frame is compared with: frames this far before and after
WEAK_REPEAT_SHARE = 0.3        # a frame changing less than this share of the usual larger change around it
                               # is a repeated picture and is passed over (C26)
WEAK_RATIO = 2.2               # a cell changing this many times its own motion level and its neighbours
WEAK_FLOOR = 0.3               # motion levels below this count as this (sensor noise in a still picture)
WEAK_MIN_DIFFERENCE = 0.8      # ... and at least this mean absolute difference (0-255) inside the cell
SPLICE_WINDOW = 256            # 16 ms of 16 kHz sound on each side of a frame boundary
SPLICE_RATIO = 1.8             # spectral change across the boundary over the usual change 5-30 ms around it
SPLICE_CLICK = 2.5             # ... or the waveform's jump (second difference) over the usual jumps around it
SPLICE_KEYFRAME_PICTURE = 4.0  # at an encoder keyframe the picture change must be this many times the cell's
                               # own motion (keyframe redraws reached 3.4 on the test footage, cuts mostly 4.2-10)
SPLICE_KEYFRAME_OVER = 1.5     # ... and this many times the usual change at this file's keyframes (stronger
                               # compression redraws more: up to 4.1 on more compressed test footage)
SPLICE_QUIETEST_DB = -45.0     # sound quieter than this around the boundary cannot show a splice
SPLICE_OFFSET_SEC = 0.06       # the file's sound delay is looked for within this much either way
SPLICE_MIN_FOR_OFFSET = 4      # fewer weak picture changes than this: the delay is taken as zero
SPLICE_CHANCE_BOUNDARIES = 200 # ordinary frame boundaries tested for how often the sound passes by chance (C26)
SPLICE_CHANCE_SPREAD = 3.0     # weak changes must pass this many standard deviations (and one) above chance;
                               # at 2, Big Buck Bunny (no jump cuts, sound effects on the picture's events)
                               # still got 11 sound-only cuts (12 passes, 11.4 needed)
# Sound joined with a short crossfade (C25) has no instant splice: the old sound fades out while the new one
# fades in. Comparing the sound just before the fade with the sound just after it (windows this far apart)
# still shows the change, measured against the usual change over the same gap 5-30 ms beyond the fade.
SPLICE_FADE_GAPS_SEC = (0.02, 0.03, 0.04)
SPLICE_FADE_RATIO = 2.5        # chosen on synthetic speech with 5-50 ms constant-power crossfades (2026-12-14)


def weak_picture_changes(cell_differences, used_cells, fps, *, skip_frames=()):
    """One-frame changes inside grid cells too small for the cut tests, as (frame, ratio, cells).

    ``cell_differences`` holds per frame the mean absolute difference of each grid cell from the frame
    before (``CutDetector.cell_differences``); ``used_cells`` marks cells outside caption areas.

    Repeated frames are passed over. Footage of a lower frame rate in a faster file shows each picture
    for a few frames, so the frames right next to an ordinary picture change are repeats that change
    almost nothing: on a 10 fps recording in a 30 fps file all 858 ordinary changes of 173 s were taken
    for weak changes, and the sound test then called 67 of them jump cuts where there were none (C26,
    2026-12-14). A frame whose largest cell change is under ``WEAK_REPEAT_SHARE`` of the usual larger
    change around it (the 80th percentile within ``WEAK_WINDOW_SEC``) counts as a repeat; a change is
    compared with the nearest frames before and after that are not repeats, and with the motion level
    of such frames around it. Where there are none nearby (a still picture) it is compared with the
    frames right next to it, as before."""
    cells = np.asarray(cell_differences, dtype=np.float32)
    used = np.asarray(used_cells, dtype=bool)
    if cells.ndim != 2 or len(cells) < 5 or not used.any():
        return []
    reach = max(2, int(round(WEAK_WINDOW_SEC * fps)))
    peak = cells[:, used].max(axis=1)
    usual = np.percentile(np.lib.stride_tricks.sliding_window_view(np.pad(peak, reach, mode='edge'), 2 * reach + 1),
                          80, axis=1)
    changing = peak >= WEAK_REPEAT_SHARE * usual
    changing[0] = False                                  # the first frame has nothing before it
    order = np.flatnonzero(changing)
    skip = set(int(frame) for frame in skip_frames)
    found = []
    for position, frame in enumerate(order):
        frame = int(frame)
        if frame >= len(cells) - 1 or frame in skip:
            continue
        current = cells[frame]
        if not ((current >= WEAK_MIN_DIFFERENCE) & used).any():
            continue
        before = int(order[position - 1]) if position > 0 else -1
        after = int(order[position + 1]) if position + 1 < len(order) else len(cells)
        if before < frame - reach or after > frame + reach:
            before, after = frame - 1, frame + 1          # a still picture: the frames right next to it
        neighbours = np.maximum(cells[before], cells[after])
        ratio = current / np.maximum(neighbours, WEAK_FLOOR)
        ratio[~used] = 0
        ratio[current < WEAK_MIN_DIFFERENCE] = 0
        if ratio.max() < WEAK_RATIO:
            continue
        window = [index for index in range(max(1, frame - reach), min(len(cells), frame + reach + 1))
                  if index not in (before, frame, after) and changing[index]]
        if len(window) < 3:
            window = [index for index in range(max(1, frame - reach), min(len(cells), frame + reach + 1))
                      if abs(index - frame) > 1]
        level = np.median(cells[window], axis=0)
        ratio = np.minimum(ratio, current / np.maximum(level, WEAK_FLOOR))
        ratio[~used] = 0
        ratio[current < WEAK_MIN_DIFFERENCE] = 0
        best = float(ratio.max())
        if best >= WEAK_RATIO:
            found.append((frame, round(best, 2), [int(cell) for cell in np.flatnonzero(ratio >= WEAK_RATIO)]))
    return found


def _log_spectra(samples, starts):
    window = np.hanning(SPLICE_WINDOW).astype(np.float32)
    frames = np.stack([samples[start:start + SPLICE_WINDOW] for start in starts]).astype(np.float32)
    return np.log(np.abs(np.fft.rfft(frames * window, axis=1)) + 1e-4)


def splice_profile(samples, rate, time_sec, reach_sec):
    """Spectral change across each 1 ms step within ``reach_sec`` of ``time_sec``, over the usual change
    5-30 ms around that step; and the waveform's jump at each step over the usual jumps around it.

    Returns (offsets in seconds, spectral ratios, click ratios), or None near the ends of the sound."""
    samples = np.asarray(samples, dtype=np.float32)
    step = max(1, int(round(rate / 1000)))
    reach = int(round(reach_sec * rate / step))
    margin = int(round(0.03 * rate / step))
    centre = int(round(time_sec * rate))
    first = centre - (reach + margin) * step
    last = centre + (reach + margin) * step
    if first - SPLICE_WINDOW < 0 or last + SPLICE_WINDOW + 2 > len(samples):
        return None
    points = np.arange(first, last + 1, step)
    spectra = _log_spectra(samples, np.concatenate([points - SPLICE_WINDOW, points]))
    change = np.abs(spectra[:len(points)] - spectra[len(points):]).mean(axis=1)
    jump = np.abs(samples[2:] - 2 * samples[1:-1] + samples[:-2])
    peaks = np.array([float(jump[max(0, point - step - 1):point + step].max()) for point in points])
    low, high = int(round(0.005 * rate / step)), margin
    ratios, clicks = [], []
    for index in range(margin, len(points) - margin):
        around = np.concatenate([change[index - high:index - low + 1], change[index + low:index + high + 1]])
        ratios.append(float(change[index] / max(float(np.median(around)), 1e-6)))
        usual = np.concatenate([peaks[index - high:index - low + 1], peaks[index + low:index + high + 1]])
        clicks.append(float(peaks[index] / max(float(np.median(usual)), 1e-6)))
    offsets = (points[margin:len(points) - margin] - centre) / rate
    return offsets, np.array(ratios), np.array(clicks)


def crossfade_change(samples, rate, time_sec, reach_sec):
    """Largest change between the sound before and after a crossfade centred within ``reach_sec`` of
    ``time_sec`` (each gap in ``SPLICE_FADE_GAPS_SEC``), over the usual change across the same gap
    5-30 ms beyond the fade. None near the ends of the sound."""
    samples = np.asarray(samples, dtype=np.float32)
    step = max(1, int(round(rate / 1000)))
    centre = int(round(time_sec * rate))
    best = 0.0
    for gap_sec in SPLICE_FADE_GAPS_SEC:
        half = int(round(gap_sec * rate / 2))
        low = int(round(gap_sec * 500)) + 5                      # in 1 ms steps
        high = int(round(gap_sec * 500)) + 30
        reach = int(round(reach_sec * rate / step)) + int(round(gap_sec * 500))
        first = centre - (reach + high) * step
        last = centre + (reach + high) * step
        if first - half - SPLICE_WINDOW < 0 or last + half + SPLICE_WINDOW > len(samples):
            return None
        points = np.arange(first, last + 1, step)
        spectra = _log_spectra(samples, np.concatenate([points - half - SPLICE_WINDOW, points + half]))
        change = np.abs(spectra[:len(points)] - spectra[len(points):]).mean(axis=1)
        for index in range(high, len(points) - high):
            around = np.concatenate([change[index - high:index - low + 1], change[index + low:index + high + 1]])
            best = max(best, float(change[index] / max(float(np.median(around)), 1e-6)))
    return best


def sound_level_db(samples, rate, time_sec, half_sec=0.02):
    samples = np.asarray(samples, dtype=np.float32)
    centre = int(round(time_sec * rate))
    part = samples[max(0, centre - int(half_sec * rate)):centre + int(half_sec * rate)]
    return float(20 * np.log10(np.sqrt(np.mean(part.astype(np.float64) ** 2)) + 1e-9)) if len(part) else -120.0


def sound_delay(samples, rate, times):
    """The file's sound delay (seconds) against the picture: the shift at which the weak picture changes
    line up with splices in the sound most often. Zero when there are too few changes or no shift stands out."""
    if len(times) < SPLICE_MIN_FOR_OFFSET:
        return 0.0, None
    rows, jumps, offsets = [], [], None
    for time_sec in times:
        profile = splice_profile(samples, rate, time_sec, SPLICE_OFFSET_SEC)
        if profile is None:
            continue
        offsets, ratios, clicks = profile
        rows.append(ratios)
        jumps.append(clicks)
    if len(rows) < SPLICE_MIN_FOR_OFFSET:
        return 0.0, None
    # Within a millisecond either way, as the splice may land a sample or two off the boundary. The spectral
    # change stays high while either 16 ms window still holds the splice, so it marks a span; the waveform
    # jump is sharp and, where there is one, picks the millisecond inside that span.
    def spread(hits):
        return np.maximum.reduce([np.roll(hits.astype(np.float32), shift, axis=1) for shift in (-1, 0, 1)])
    either = spread((np.array(rows) >= SPLICE_RATIO) | (np.array(jumps) >= SPLICE_CLICK))
    counts = either.sum(axis=0)
    counts = counts + 0.5 * spread(np.array(jumps) >= SPLICE_CLICK).sum(axis=0) / max(1, len(rows))
    best = int(np.argmax(counts))
    usual = float(np.median(either.sum(axis=0)))
    lined_up = int(either.sum(axis=0)[best])
    if lined_up < max(3.0, usual + 2 * math.sqrt(max(usual, 1.0)), 0.5 * len(rows)):
        return 0.0, {'checked': len(rows), 'lined_up': lined_up, 'usual': round(usual, 1), 'found': False}
    return round(float(offsets[best]), 3), {'checked': len(rows), 'lined_up': lined_up,
                                            'usual': round(usual, 1), 'found': True}


def sound_splice_test(samples, rate, time_sec):
    """The sound test at one boundary (C18 instant splice, else C25 crossfade): (spectral change,
    waveform jump, crossfade change or None, passed), or None where the sound is quieter than
    ``SPLICE_QUIETEST_DB`` or too near its ends to tell."""
    if sound_level_db(samples, rate, time_sec) < SPLICE_QUIETEST_DB:
        return None
    profile = splice_profile(samples, rate, time_sec, 0.0015)
    if profile is None:
        return None
    _, ratios, clicks = profile
    spectral, click = float(ratios.max()), float(clicks.max())
    if spectral >= SPLICE_RATIO or click >= SPLICE_CLICK:
        return spectral, click, None, True
    faded = crossfade_change(samples, rate, time_sec, 0.001)
    return spectral, click, faded, faded is not None and faded >= SPLICE_FADE_RATIO


def chance_pass_rate(samples, rate, fps, avoid_sec, delay=0.0, count=SPLICE_CHANCE_BOUNDARIES):
    """How often this file's sound passes ``sound_splice_test`` at ordinary frame boundaries, spread over
    the whole file and away from ``avoid_sec``: (share, boundaries tested); share None without any."""
    frames = int(len(samples) / rate * fps)
    avoid = np.sort(np.asarray(avoid_sec, dtype=np.float64))
    passed = tested = 0
    for frame in np.unique(np.linspace(int(fps), max(int(fps), frames - int(fps)), count).astype(int)):
        time_sec = frame / fps
        position = np.searchsorted(avoid, time_sec)
        if any(abs(avoid[index] - time_sec) <= FLASH_GAP_SEC for index in (position - 1, position)
               if 0 <= index < len(avoid)):
            continue
        result = sound_splice_test(samples, rate, time_sec + delay)
        if result is None:
            continue
        tested += 1
        passed += bool(result[3])
    return (passed / tested if tested else None), tested


def sound_spliced_jumps(weak, samples, rate, fps, *, keyframes=(), taken_sec=(), effects_sec=()):
    """Weak picture changes (``weak_picture_changes``) where the sound shows a splice: jump cuts.

    ``keyframes`` are frame numbers of encoder keyframes, ``taken_sec`` times of cuts and flashes already
    found, ``effects_sec`` times of added sound effects (their start is a jump in the sound too).

    Ordinary speech or music passes the sound test at a good share of any frame boundaries (about one
    in five on synthetic speech, C25), so a weak picture change meeting a sound change can be chance.
    When at least ``SPLICE_MIN_FOR_OFFSET`` weak changes are tested, they pass no more often than the
    same file's sound passes at ordinary frame boundaries (``chance_pass_rate``; ``SPLICE_CHANCE_SPREAD``
    standard deviations and one above it are needed) and the sound delay check found no shift at which they line
    up with splices, they are ordinary picture changes and none is taken: on a 173 s recording with 18
    real jump cuts 11 such passes held 1 real cut, and on Big Buck Bunny, which has none, 14 passes were
    all false (C26, 2026-12-14)."""
    gap = FLASH_GAP_SEC
    candidates = [item for item in weak
                  if not any(abs(item[0] / fps - other) <= gap for other in taken_sec)]
    keys = set(int(frame) for frame in keyframes)
    at_keys = [ratio for frame, ratio, _ in candidates if any(abs(frame - key) <= 1 for key in keys)]
    key_need = max(SPLICE_KEYFRAME_PICTURE, SPLICE_KEYFRAME_OVER * float(np.median(at_keys))) if len(at_keys) >= 3 \
        else SPLICE_KEYFRAME_PICTURE
    # Keyframes redraw the picture whatever the sound does, so they say nothing about the sound delay.
    delay, delay_note = sound_delay(samples, rate, [frame / fps for frame, _, _ in candidates
                                                    if not any(abs(frame - key) <= 1 for key in keys)])
    note = {'sound_delay_sec': delay, 'delay_check': delay_note, 'weak_changes': len(candidates),
            'keyframe_picture_needed': round(key_need, 2)}
    tested = []
    for frame, ratio, cells in candidates:
        time_sec = frame / fps
        if any(abs(time_sec + delay - other) <= 0.1 for other in effects_sec):
            continue
        result = sound_splice_test(samples, rate, time_sec + delay)
        if result is not None:
            tested.append((frame, ratio, cells, result, any(abs(frame - key) <= 1 for key in keys)))
    ordinary = [item for item in tested if not item[4]]
    if len(ordinary) >= SPLICE_MIN_FOR_OFFSET:
        share, boundaries = chance_pass_rate(samples, rate, fps, [frame / fps for frame, _, _ in candidates]
                                             + list(taken_sec), delay)
        passed = sum(1 for item in ordinary if item[3][3])
        if share is not None:
            expected = len(ordinary) * share
            needed = expected + SPLICE_CHANCE_SPREAD * math.sqrt(expected * (1 - share)) + 1
            # The sound delay check is the other sign that the changes are splices: at one shift the
            # changes meet splices far more often than at the other shifts (``sound_delay``).
            lined_up = bool(delay_note and delay_note.get('found'))
            note['chance_check'] = {'tested': len(ordinary), 'passed': passed, 'chance_share': round(share, 3),
                                    'boundaries': boundaries, 'needed': round(needed, 1), 'delay_lined_up': lined_up}
            if passed < needed and not lined_up:
                return [], {**note, 'skipped': 'not_above_chance'}
    jumps = []
    for frame, ratio, cells, (spectral, click, faded, passed), at_key in tested:
        if at_key and ratio < key_need:
            continue
        if not passed:
            continue
        if jumps and frame - jumps[-1]['frame'] <= gap * fps:
            continue
        jumps.append({'frame': frame, 'time_sec': round(frame / fps, 3), 'kind': 'jump', 'basis': 'sound_splice',
                      'picture_ratio': ratio, 'cells': cells, 'sound_change': round(spectral, 2),
                      'sound_jump': round(click, 2), 'at_keyframe': at_key,
                      **({'sound_crossfade': round(faded, 2)} if faded is not None else {})})
    return jumps, note


def luma_fades(luma, fps, cuts, *, dark=16.0, bright=240.0, max_sec=2.0):
    """Fades through black or white: brightness slides to (and from) a near-black/white frame
    over several frames instead of jumping there in one frame."""
    luma = np.asarray(luma, dtype=np.float32)
    found = []
    if len(luma) < 3:
        return found
    limit = max(2, int(round(max_sec * fps)))
    for kind, sign, inside in (('fade_black', 1, lambda v: v <= dark), ('fade_white', -1, lambda v: v >= bright)):
        index = 0
        while index < len(luma):
            if not inside(luma[index]):
                index += 1
                continue
            end = index
            while end + 1 < len(luma) and inside(luma[end + 1]):
                end += 1
            if index == 0 or end == len(luma) - 1:
                index = end + 1
                continue
            before = float(np.median(luma[max(0, index - limit - 5):max(1, index - limit)])) if index > limit else float(luma[0])
            after = float(np.median(luma[min(len(luma) - 1, end + limit):end + limit + 5])) if end + limit < len(luma) else float(luma[-1])
            # Walk outwards while brightness keeps moving away from black (or white).
            start = index
            while start - 1 >= 0 and index - start < limit and sign * (luma[start - 1] - luma[start]) > 0.5:
                start -= 1
            stop = end
            while stop + 1 < len(luma) and stop - end < limit and sign * (luma[stop + 1] - luma[stop]) > 0.5:
                stop += 1
            out_frames, in_frames = index - start, stop - end
            if out_frames >= 2 or in_frames >= 2:
                found.append({'time_sec': round((index + end) / 2 / fps, 3), 'start_sec': round(start / fps, 3),
                              'end_sec': round(stop / fps, 3), 'duration_sec': round((stop - start) / fps, 3),
                              'kind': kind, 'out_sec': round(out_frames / fps, 3), 'in_sec': round(in_frames / fps, 3),
                              'level_before': round(before, 1), 'level_after': round(after, 1)})
            index = end + 1
    return found


def merge_flashes(cuts, fps):
    """Two spikes within ``FLASH_GAP_SEC`` that return to the same picture are a flash, not two cuts."""
    kept, flashes, skip = [], [], set()
    for position, cut in enumerate(cuts):
        if position in skip:
            continue
        following = cuts[position + 1] if position + 1 < len(cuts) else None
        if (following is not None and following['frame'] - cut['frame'] <= FLASH_GAP_SEC * fps
                and correlation(_small(cut['_before']), _small(following['_after'])) >= JUMP_SIMILARITY):
            flashes.append({'time_sec': cut['time_sec'], 'duration_sec': round((following['frame'] - cut['frame']) / fps, 3),
                            'kind': 'flash'})
            skip.add(position + 1)
            continue
        kept.append(cut)
    return kept, flashes


def gradual_transitions(thumbnails, luma, fps, cuts, *, spans_sec=(0.3, 0.6, 1.0)):
    """Dissolves: every frame between the two sides is a blend of them, with the weight of the
    first side falling steadily. Subject or camera motion does not fit such blends."""
    found = []
    if len(thumbnails) < 5:
        return found
    indices = [number for number, _ in thumbnails]
    frames = np.stack([frame for _, frame in thumbnails]).astype(np.float32)
    step = indices[1] - indices[0] if len(indices) > 1 else 1
    rate = fps / step
    cut_frames = [cut['frame'] for cut in cuts]
    steps = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    candidates = []
    for span_sec in spans_sec:
        span = max(2, int(round(span_sec * rate / 2)))
        for center in range(span, len(frames) - span):
            first, last = frames[center - span], frames[center + span]
            change = float(np.abs(last - first).mean())
            if change < 20:
                continue
            start_frame, end_frame = indices[center - span], indices[center + span]
            if any(start_frame <= frame <= end_frame for frame in cut_frames):
                continue
            if steps[center - span:center + span].max() > 0.6 * change:
                continue
            direction = (first - last).ravel()
            norm = max(float(np.dot(direction, direction)), 1e-6)
            weights, residuals = [], []
            for position in range(center - span + 1, center + span):
                middle = frames[position]
                alpha = float(np.dot((middle - last).ravel(), direction) / norm)
                weights.append(alpha)
                residuals.append(float(np.abs(middle - (alpha * first + (1 - alpha) * last)).mean()))
            falling = all(b <= a + 0.05 for a, b in zip(weights, weights[1:]))
            if not falling or weights[0] < 0.55 or weights[-1] > 0.45 or max(residuals) > 0.15 * change:
                continue
            # A blend from or to a black picture is a fade (e.g. the opening fade-in).
            kind = 'fade_black' if min(float(first.mean()), float(last.mean())) < 20 else 'dissolve'
            candidates.append((max(residuals) / change, center, span, change, kind))
    candidates.sort()
    taken = []
    for quality, center, span, change, kind in candidates:
        start, end = indices[center - span] / fps, indices[center + span] / fps
        overlapping = [other for other in taken if other['start_sec'] <= end and start <= other['end_sec']
                       and other['kind'] == kind]
        if overlapping:
            # The same transition seen with another span: keep one, covering both.
            other = overlapping[0]
            other['start_sec'], other['end_sec'] = round(min(other['start_sec'], start), 3), round(max(other['end_sec'], end), 3)
            other['duration_sec'] = round(other['end_sec'] - other['start_sec'], 3)
            other['time_sec'] = round((other['start_sec'] + other['end_sec']) / 2, 3)
            continue
        taken.append({'time_sec': round(indices[center] / fps, 3), 'start_sec': round(start, 3), 'end_sec': round(end, 3),
                      'duration_sec': round(end - start, 3), 'kind': kind, 'fit': round(quality, 3), 'change': round(change, 2)})
    return sorted(taken, key=lambda item: item['time_sec'])


def _percentile(values, fraction):
    return round(float(np.percentile(values, fraction * 100)), 3) if len(values) else None


def shot_summary(cuts, gradual, duration_sec):
    """Shot lengths and how often each kind of cut happens."""
    boundaries = sorted({cut['time_sec'] for cut in cuts} | {item['time_sec'] for item in gradual})
    edges = [0.0, *[time for time in boundaries if 0 < time < duration_sec], float(duration_sec)]
    lengths = [round(b - a, 3) for a, b in zip(edges, edges[1:]) if b > a]
    minutes = duration_sec / 60 if duration_sec else 0
    kinds = Counter(cut['kind'] for cut in cuts)
    kinds.update(item['kind'] for item in gradual)
    zooms = [cut['zoom'] for cut in cuts if cut['kind'] == 'punch_in']
    return {
        'shots': len(lengths),
        'cuts_per_minute': round(len(boundaries) / minutes, 2) if minutes else None,
        'shot_length_sec': {'median': _percentile(lengths, .5), 'p10': _percentile(lengths, .1),
                            'p90': _percentile(lengths, .9), 'mean': round(float(np.mean(lengths)), 3) if lengths else None},
        'kinds': dict(kinds),
        'per_minute': {kind: round(count / minutes, 2) for kind, count in kinds.items()} if minutes else {},
        'punch_in_zoom': {'median': _percentile(zooms, .5), 'min': min(zooms), 'max': max(zooms)} if zooms else None,
    }


# ---------------------------------------------------------------------------
# Burned-in text: reading model post-processing (PP-OCRv5 detection and recognition)
# ---------------------------------------------------------------------------

DETECTION_MEAN = (0.406, 0.456, 0.485)   # applied to R, G, B before the model's BGR channel order
DETECTION_STD = (0.225, 0.224, 0.229)
RECOGNITION_HEIGHT = 48
RECOGNITION_MIN_WIDTH = 320
RECOGNITION_MAX_WIDTH = 3200


def components(mask):
    """8-connected components of a binary mask as (x0, y0, x1, y1) boxes, built from row runs."""
    parent = []

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index
    runs, previous = [], []
    mask = np.asarray(mask, dtype=bool)
    for y in range(mask.shape[0]):
        row = mask[y]
        if not row.any():
            previous = []
            continue
        padded = np.concatenate(([False], row, [False]))
        edges = np.flatnonzero(padded[1:] != padded[:-1])
        current = []
        for start, end in zip(edges[::2], edges[1::2]):
            index = len(parent)
            parent.append(index)
            runs.append((y, int(start), int(end)))
            for other, other_start, other_end in previous:
                # 8-connectivity: runs touch if they overlap or meet diagonally.
                if other_start <= end and start <= other_end:
                    first, second = find(index), find(other)
                    if first != second:
                        parent[second] = first
            current.append((index, start, end))
        previous = current
    boxes = {}
    for index, (y, start, end) in enumerate(runs):
        root = find(index)
        x0, y0, x1, y1 = boxes.get(root, (start, y, end, y + 1))
        boxes[root] = (min(x0, start), min(y0, y), max(x1, end), max(y1, y + 1))
    return list(boxes.values())


def text_boxes(probability, scale_x, scale_y, *, threshold=0.3, box_threshold=0.6, unclip_ratio=1.5, min_size=3):
    """Text regions from the detector's probability map, in source-frame pixels (x0, y0, x1, y1, score)."""
    probability = np.asarray(probability, dtype=np.float32)
    boxes = []
    for x0, y0, x1, y1 in components(probability > threshold):
        if min(x1 - x0, y1 - y0) < min_size:
            continue
        score = float(probability[y0:y1, x0:x1].mean())
        if score < box_threshold:
            continue
        width, height = x1 - x0, y1 - y0
        grow = width * height * unclip_ratio / (2 * (width + height))
        boxes.append([max(0.0, (x0 - grow) * scale_x), max(0.0, (y0 - grow) * scale_y),
                      (x1 + grow) * scale_x, (y1 + grow) * scale_y, round(score, 4)])
    return boxes


def recognition_width(width, height):
    """Width the recognizer reads a text crop at (height 48, aspect kept, at most 3200)."""
    return max(1, min(RECOGNITION_MAX_WIDTH, int(math.ceil(RECOGNITION_HEIGHT * width / max(height, 1)))))


def ctc_decode(probabilities, characters, *, left, width, input_width):
    """Greedy CTC decoding of one text line, with an approximate x position for every character."""
    probabilities = np.asarray(probabilities, dtype=np.float32)
    best, confidence = probabilities.argmax(axis=1), probabilities.max(axis=1)
    padded_width = max(input_width, RECOGNITION_MIN_WIDTH)
    steps = len(best)
    found, previous = [], 0
    for step, index in enumerate(best):
        if index != 0 and index != previous and index < len(characters):
            x = left + (step + 0.5) / steps * padded_width * width / input_width
            found.append({'char': characters[index], 'x': round(float(x), 1), 'confidence': round(float(confidence[step]), 3)})
        previous = index
    kept = confidence[best != 0]
    return {'text': ''.join(item['char'] for item in found), 'score': round(float(kept.mean()), 4) if len(kept) else 0.0,
            'chars': found}


def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def text_lines(pieces):
    """Join pieces read on the same line (a word in another color is often detected separately)."""
    pieces = sorted(pieces, key=lambda item: (item['box'][1], item['box'][0]))
    lines = []
    for piece in pieces:
        x0, y0, x1, y1 = piece['box'][:4]
        height = y1 - y0
        for line in lines:
            lx0, ly0, lx1, ly1 = line['box']
            line_height = ly1 - ly0
            vertical = _overlap(y0, y1, ly0, ly1) / max(1e-6, min(height, line_height))
            gap = max(0.0, max(x0, lx0) - min(x1, lx1))
            if vertical >= 0.5 and gap <= 1.2 * max(height, line_height):
                line['pieces'].append(piece)
                line['box'] = [min(x0, lx0), min(y0, ly0), max(x1, lx1), max(y1, ly1)]
                break
        else:
            lines.append({'box': [x0, y0, x1, y1], 'pieces': [piece]})
    for line in lines:
        line['pieces'].sort(key=lambda item: item['box'][0])
        text = ''
        for position, piece in enumerate(line['pieces']):
            if position:
                previous = line['pieces'][position - 1]
                gap = piece['box'][0] - previous['box'][2]
                text += ' ' if gap > 0.15 * (piece['box'][3] - piece['box'][1]) and not text.endswith(' ') else ''
            text += piece['text']
        line['text'] = ' '.join(text.split())
        line['score'] = round(min(piece['score'] for piece in line['pieces']), 4)
    return lines


def text_blocks(lines):
    """Stack lines that form one caption: close vertically, overlapping horizontally, similar size."""
    blocks = []
    for line in sorted(lines, key=lambda item: item['box'][1]):
        x0, y0, x1, y1 = line['box']
        height = y1 - y0
        for block in blocks:
            last = block['lines'][-1]['box']
            last_height = last[3] - last[1]
            gap = y0 - last[3]
            if (-0.35 * max(height, last_height) <= gap <= 0.6 * max(height, last_height)
                    and _overlap(x0, x1, last[0], last[2]) > 0
                    and 0.6 <= height / max(last_height, 1e-6) <= 1.67):
                block['lines'].append(line)
                bx0, by0, bx1, by1 = block['box']
                block['box'] = [min(bx0, x0), min(by0, y0), max(bx1, x1), max(by1, y1)]
                break
        else:
            blocks.append({'box': [x0, y0, x1, y1], 'lines': [line]})
    for block in blocks:
        block['text'] = '\n'.join(line['text'] for line in block['lines'])
        block['score'] = min(line['score'] for line in block['lines'])
    return blocks


def normalized_text(text):
    return ''.join(character for character in str(text) if character.isalnum())


def text_similarity(first, second):
    first, second = normalized_text(first), normalized_text(second)
    if not first or not second:
        return 0.0
    return SequenceMatcher(None, first, second, autojunk=False).ratio()


def _iou(a, b):
    inter = _overlap(a[0], a[2], b[0], b[2]) * _overlap(a[1], a[3], b[1], b[3])
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class CaptionTracker:
    """Follow text blocks across reading samples: the same text in about the same place is one caption.

    A caption may be missed by the reader in one sample; it ends after ``patience`` samples without it.
    """

    def __init__(self, interval_sec, *, patience=1, similar=0.8):
        self.interval = float(interval_sec)
        self.patience, self.similar = patience, similar
        self.active, self.finished = [], []

    def add(self, time_sec, blocks):
        unmatched = list(blocks)
        for track in self.active:
            match = None
            for block in unmatched:
                if _iou(track['box'], block['box']) >= 0.3 and text_similarity(track['text'], block['text']) >= self.similar:
                    match = block
                    break
            if match is None:
                track['missing'] += 1
                continue
            unmatched.remove(match)
            track['missing'] = 0
            track['last_sec'] = time_sec
            track['samples'] += 1
            if match['score'] > track['best']['score']:
                track['best'], track['best_sec'], track['text'] = match, time_sec, match['text']
        for track in [track for track in self.active if track['missing'] > self.patience]:
            self.active.remove(track)
            self.finished.append(track)
        for block in unmatched:
            self.active.append({'first_sec': time_sec, 'last_sec': time_sec, 'samples': 1, 'missing': 0,
                                'box': block['box'], 'text': block['text'], 'best': block, 'best_sec': time_sec})

    def finish(self):
        self.finished.extend(self.active)
        self.active = []
        tracks = sorted(self.finished, key=lambda track: track['first_sec'])
        for track in tracks:
            track.pop('missing', None)
            # The caption appeared after the last sample without it and left before the next one.
            track['start_sec'] = round(max(0.0, track['first_sec'] - self.interval / 2), 3)
            track['end_sec'] = round(track['last_sec'] + self.interval / 2, 3)
        return tracks


def refine_caption_times(tracks, region_differences, fps, interval_sec):
    """Move each caption start/end to the frame where its own region changed most between samples."""
    for track, values in zip(tracks, region_differences):
        values = np.asarray(values, dtype=np.float32)
        if not len(values):
            continue
        for key, around in (('start_sec', track['first_sec']), ('end_sec', track['last_sec'] + interval_sec)):
            lo = max(1, int(math.floor((around - interval_sec) * fps)))
            hi = min(len(values) - 1, int(math.ceil(around * fps)))
            if hi <= lo:
                continue
            window = values[lo:hi + 1]
            strong = np.flatnonzero((window >= 4.0) & (window >= 0.6 * window.max())
                                    & (window >= 3 * max(float(np.median(window)), 0.5)))
            if len(strong):
                # The region can also change when the previous caption leaves or the shot cuts:
                # a caption appears at the last change before it was first read, and leaves at the
                # first change after it was last read.
                peak = int(strong[-1] if key == 'start_sec' else strong[0])
                track[key] = round((lo + peak) / fps, 3)
                track[key.replace('_sec', '_refined')] = True
    return tracks


# ---------------------------------------------------------------------------
# Caption entrance: how a caption comes on screen (pop / slide / turn / shake / fade / typing / none)
# ---------------------------------------------------------------------------

ENTRANCE_SCALES = tuple(round(0.3 + 0.05 * step, 2) for step in range(15))   # 0.3 ... 1.0
ENTRANCE_BEFORE_SEC = 0.5      # frames read before the tracked start (the start can be off for fades)
ENTRANCE_AFTER_SEC = 0.9       # ... and after it; the caption is taken as settled by then
ENTRANCE_REACH = 2.0           # a slide is searched up to this many caption-box heights away
# A turn, in degrees: every 5 up to 60 and every 10 up to 180 (then to 1 degree around the best one).
ENTRANCE_ANGLES = tuple(sign * step for step in (*range(5, 61, 5), *range(70, 181, 10)) for sign in (1, -1)
                        if sign * step != -180)
ENTRANCE_SLIGHT_ANGLES = (1, -1, 2, -2, 3, -3, 4, -4)   # tried when the best match is level and in place
ENTRANCE_SIDEWAYS = 1.0        # a sideways move (a shake) is searched up to this many caption-box heights
SETTLED_SCORE = 0.8            # a frame matches the settled caption from this share of its own score
SETTLED_ALPHA = 0.8
FADE_START_ALPHA = 0.6         # a fade starts at most this strong
TYPING_STRIPS = 12             # the caption is cut into this many strips, left to right, to see typing
TYPING_PRESENT = 0.6           # a strip is drawn when it matches the settled caption this well (share of settled)
TYPING_TEXT_ENERGY = 0.2       # strips with less edge energy than this share of the strongest one hold no text


def edge_map(gray):
    """Horizontal plus vertical absolute differences: text strokes and outlines stand out."""
    gray = np.asarray(gray, dtype=np.float32)
    horizontal = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    vertical = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    return horizontal + vertical


def place(template, shape, centre_x, centre_y, scale):
    """The template scaled about its centre and put at (centre_x, centre_y) on an empty canvas."""
    height, width = template.shape
    new_height, new_width = max(2, int(round(height * scale))), max(2, int(round(width * scale)))
    small = template if (new_height, new_width) == (height, width) else resize(template, new_height, new_width)
    canvas = np.zeros(shape, np.float32)
    top, left = int(round(centre_y - new_height / 2)), int(round(centre_x - new_width / 2))
    y0, x0 = max(0, top), max(0, left)
    y1, x1 = min(shape[0], top + new_height), min(shape[1], left + new_width)
    if y1 > y0 and x1 > x0:
        canvas[y0:y1, x0:x1] = small[y0 - top:y1 - top, x0 - left:x1 - left]
    return canvas


def rotate_image(image, degrees):
    """``image`` turned anticlockwise on screen by ``degrees`` about its centre (bilinear), on a canvas
    just big enough to hold it."""
    image = np.asarray(image, dtype=np.float32)
    height, width = image.shape
    angle = math.radians(degrees)
    cos, sin = math.cos(angle), math.sin(angle)
    new_height = int(math.ceil(abs(width * sin) + abs(height * cos)))
    new_width = int(math.ceil(abs(width * cos) + abs(height * sin)))
    ys, xs = np.mgrid[0:new_height, 0:new_width].astype(np.float32)
    ys -= (new_height - 1) / 2
    xs -= (new_width - 1) / 2
    # Screen rows grow downwards: an anticlockwise turn lifts the right end.
    source_x = xs * cos - ys * sin + (width - 1) / 2
    source_y = xs * sin + ys * cos + (height - 1) / 2
    padded = np.pad(image, 1)
    x0, y0 = np.floor(source_x).astype(int), np.floor(source_y).astype(int)
    fx, fy = source_x - x0, source_y - y0
    inside = (x0 >= -1) & (x0 < width) & (y0 >= -1) & (y0 < height)
    x0, y0 = np.clip(x0 + 1, 0, width), np.clip(y0 + 1, 0, height)
    x1, y1 = np.minimum(x0 + 1, width + 1), np.minimum(y0 + 1, height + 1)
    result = (padded[y0, x0] * (1 - fx) * (1 - fy) + padded[y0, x1] * fx * (1 - fy)
              + padded[y1, x0] * (1 - fx) * fy + padded[y1, x1] * fx * fy)
    return np.where(inside, result, 0).astype(np.float32)


_TURNED = {'template': None, 'angles': {}}


def _turned(template, degrees):
    if _TURNED['template'] is not template:
        _TURNED['template'], _TURNED['angles'] = template, {}
    if degrees not in _TURNED['angles']:
        _TURNED['angles'][degrees] = rotate_image(template, degrees)
    return _TURNED['angles'][degrees]


def match_entrance(edges, template, centre, reach):
    """Best placement of the settled caption's edges in one frame's edges.

    Tries the caption scaled about its centre or its top or bottom edge (a pop), moved up or down (a slide), moved sideways (a
    shake) and turned about its centre (a turn). Returns (score, scale, shift, alpha, sideways, angle):
    the correlation, the scale, the vertical shift in pixels (positive: lower than its settled place),
    how strong the caption's edges are compared with the settled frame (about the opacity during a
    fade), the sideways shift in pixels (positive: to the right) and the turn in degrees (positive:
    anticlockwise on screen, as ASS \\frz)."""
    energy = float((template * template).sum()) or 1.0
    best = [(-1.0, 1.0, 0, 0.0, 0, 0)]
    families = {}

    def consider(scale, shift, sideways=0, angle=0, anchor=0, nudge=(0, 0)):
        # ``anchor``: -1 or 1 when the caption is made smaller about its top or bottom edge rather than its
        # middle (a renderer scales about the caption's anchor point; libass about the bottom of a
        # bottom-aligned line), then turned about its middle. That is still in place: shift 0.
        # ``nudge``: a turn about a point a few pixels from the box's middle (the renderer's pivot is the
        # middle of the line's font size, not of the letters seen), also still in place.
        dx, dy = sideways + nudge[0], shift + nudge[1]
        if anchor:
            drop = anchor * (1 - scale) * template.shape[0] / 2
            dx, dy = dx + drop * math.sin(math.radians(angle)), dy + drop * math.cos(math.radians(angle))
        source = _turned(template, angle) if angle else template
        placed = place(source, edges.shape, centre[0] + dx, centre[1] + dy, scale)
        score = correlation(placed, edges)
        family = ('pop' if scale < 1.0 and not angle and not shift and not sideways
                  else 'turn' if scale == 1.0 and angle and not shift and not sideways else None)
        better = family and score > families.get(family, (-1.0,))[0]
        if score > best[0][0] or better:
            alpha = float((placed * edges).sum()) / (float((placed * placed).sum()) or energy)
            row = (score, scale, shift, alpha, sideways, angle)
            if better:
                families[family] = row
            if score > best[0][0]:
                best[0] = row
                anchors[0] = anchor
        return score
    anchors = [0]
    for scale in ENTRANCE_SCALES:
        consider(scale, 0)
    # Shifts coarse to fine: every ``step`` pixels, then every pixel around the best one.
    limit = int(reach)
    step = max(2, limit // 16)
    for shift in range(-limit, limit + 1, step):
        if shift:
            consider(1.0, shift)
    side_limit = int(reach * ENTRANCE_SIDEWAYS / ENTRANCE_REACH)
    for sideways in _sideways_candidates(edges, template, centre, side_limit):
        consider(1.0, 0, sideways)
    for angle in ENTRANCE_ANGLES:
        if abs(angle) <= NEAR_ANGLE:
            consider(1.0, 0, 0, angle)
    if best[0][0] < CLEAR_MATCH:
        # Not clearly the caption in place yet: a pop scaled about its top or bottom edge, and far turns.
        for scale in ENTRANCE_SCALES[:-1]:
            consider(scale, 0, anchor=1)
            consider(scale, 0, anchor=-1)
        for angle in ENTRANCE_ANGLES:
            if abs(angle) > NEAR_ANGLE:
                consider(1.0, 0, 0, angle)
    if best[0][1] == 1.0 and not best[0][4] and not best[0][5]:
        # Also around no shift: a shake up and down of a few pixels falls between the coarse steps.
        around = best[0][2]
        for shift in range(max(-limit, around - step + 1), min(limit, around + step - 1) + 1):
            if shift and shift != around:
                consider(1.0, shift)
    # A caption that grows while it turns: when the frame already matched smaller or turned (not the
    # settled caption), every coarse angle at the size that matched best unturned. Up to a quarter turn
    # when it matched smaller but level: a small caption (a box above all) can match about as well
    # turned half round.
    # Only for a frame that already matches the caption at all (before it shows, frames match noise).
    detail = best[0][0] >= ENTRANCE_DETAIL_SCORE
    if detail and 'pop' in families and (best[0][1] < 1.0 or best[0][5]):
        pop_scale = families['pop'][1]
        widest = 180 if best[0][5] else 90
        for anchor in (0, 1, -1):
            for angle in ENTRANCE_ANGLES:
                if abs(angle) <= widest:
                    consider(pop_scale, 0, 0, angle, anchor)
        # A large turn hides the caption's size from the unturned tries: every size at the best angle.
        if best[0][5]:
            angle = best[0][5]
            for scale in ENTRANCE_SCALES[:-1]:
                for anchor in (0, 1, -1):
                    consider(scale, 0, 0, angle, anchor)
    # A turn found coarsely is refined to the degree, at the size it matched best. Only then: a slight
    # turn looks almost like the settled caption and would take frames of a pop or a fade from them.
    around, scale = best[0][5], best[0][1]
    if around:
        reach_degrees = 3 if abs(around) <= 60 else 5
        for angle in range(around - reach_degrees, around + reach_degrees + 1):
            angle = _normal_angle(angle)
            if angle and angle != around:
                consider(scale, 0, 0, angle, anchors[0] if scale < 1.0 else 0)
        if detail and best[0][1] < 1.0:
            # Growing while it turns: the size to the nearest step as well.
            around, scale = best[0][5], best[0][1]
            for size in (round(scale - 0.05, 2), round(scale + 0.05, 2)):
                if ENTRANCE_SCALES[0] <= size < 1.0:
                    for angle in (around - 2, around, around + 2):
                        angle = _normal_angle(angle)
                        if angle:
                            consider(size, 0, 0, angle, anchors[0])
        # The pivot: a few pixels either way, then the angle again to the degree around the best; for
        # the best turn at full size too when a smaller one matched best.
        tries = [(best[0][1], best[0][5], anchors[0])] if detail else []
        if detail and best[0][1] < 1.0 and 'turn' in families:
            tries.append((1.0, families['turn'][5], 0))
        # Turned half round, a caption's edges look much the same, and the pivot off the middle tells
        # the two apart only once it is found: far turns are tried half round as well.
        tries += [(scale, _normal_angle(around + 180), anchor) for scale, around, anchor in tries
                  if abs(around) >= HALF_ROUND_CHECK]
        for scale, around, anchor in tries:
            scores = {(nudge_x, nudge_y): consider(scale, 0, 0, around, anchor, (nudge_x, nudge_y))
                      for nudge_x in TURN_NUDGES for nudge_y in TURN_NUDGES if nudge_x or nudge_y}
            nudge = max(scores, key=scores.get)
            for angle in (around - 2, around - 1, around + 1, around + 2):
                angle = _normal_angle(angle)
                if angle:
                    consider(scale, 0, 0, angle, anchor, nudge)
    elif best[0][1] == 1.0 and abs(best[0][2]) <= 2 and not best[0][4]:
        # Level and in place: a turn of a few degrees (smaller than the coarse steps) can match better.
        for angle in ENTRANCE_SLIGHT_ANGLES:
            consider(1.0, 0, 0, angle)
    # Smaller and turned has to match clearly better than either alone: a turned caption's edges are
    # blurred by the turn, so a slightly smaller one can match it a little better, and a small caption
    # (a box above all) can match about as well turned half round.
    if best[0][1] < 1.0 and best[0][5]:
        alone = max((families[name] for name in ('pop', 'turn') if name in families), key=lambda row: row[0],
                    default=None)
        if alone and best[0][0] < TURN_SIZE_MARGIN * alone[0]:
            return alone
    return best[0]


TURN_SIZE_MARGIN = 1.05
POP_ANGLE_NOISE = 5
NEAR_ANGLE = 60                # coarse turns tried on every frame; farther ones only on a frame that
CLEAR_MATCH = 0.8              # matched nothing this well (the settled caption matches about 0.95)
ENTRANCE_DETAIL_SCORE = 0.15   # the lowest match an entrance frame is counted at (classify_entrance)
TURN_NUDGES = (-4, -2, 0, 2, 4)
HALF_ROUND_CHECK = 45


def _normal_angle(angle):
    """The same turn in (-180, 180] degrees."""
    angle = ((angle + 180) % 360) - 180
    return 180 if angle == -180 else angle


SIDEWAYS_CANDIDATES = 3        # sideways shifts tried in full, picked from the column profile


def _sideways_candidates(edges, template, centre, limit):
    """Sideways shifts (not 0) worth trying in full: the best ones by the caption's column profile (edge
    energy summed down each column) against the frame's in the caption's rows, with a pixel either side.
    Every pixel of shift is looked at this way, so thin strokes are not missed between coarse steps."""
    height, width = template.shape
    top, left = int(round(centre[1] - height / 2)), int(round(centre[0] - width / 2))
    y0, y1 = max(0, top), min(edges.shape[0], top + height)
    if y1 <= y0 or limit < 1:
        return []
    profile = template[y0 - top:y1 - top].sum(axis=0)
    columns = edges[y0:y1].sum(axis=0)
    scores = []
    for shift in range(-limit, limit + 1):
        if not shift:
            continue
        first = left + shift
        a0, a1 = max(0, -first), min(width, columns.shape[0] - first)
        if a1 - a0 < width // 2:
            continue
        scores.append((correlation(profile[a0:a1], columns[first + a0:first + a1]), shift))
    picked = set()
    for _, shift in sorted(scores, reverse=True)[:SIDEWAYS_CANDIDATES]:
        picked.update(value for value in (shift - 1, shift, shift + 1) if value and abs(value) <= limit)
    return sorted(picked)


def _sideways(row):
    return row[4] if len(row) > 4 else 0


def _angle(row):
    return row[5] if len(row) > 5 else 0


def _level(row):
    """In its place sideways and not turned (a frame that best matched a shake or a turn is neither a
    pop, a slide nor a fade)."""
    return abs(_sideways(row)) <= 1 and not _angle(row)


def reveal_profile(edges, template, centre):
    """For each vertical strip of the settled caption, left to right: (match, edge energy) in one frame.

    ``match`` is the correlation between the frame's edges and the settled caption's edges inside the
    strip, at the settled place and size. While a caption is typed, the strips on the left already match
    as well as when it has settled and the strips on the right do not match at all."""
    height, width = template.shape
    top, left = int(round(centre[1] - height / 2)), int(round(centre[0] - width / 2))
    y0, y1 = max(0, top), min(edges.shape[0], top + height)
    x0, x1 = max(0, left), min(edges.shape[1], left + width)
    if y1 <= y0 or x1 - x0 < TYPING_STRIPS:
        return []
    placed = place(template, edges.shape, centre[0], centre[1], 1.0)
    bounds = np.linspace(x0, x1, TYPING_STRIPS + 1).astype(int)
    profile = []
    for first, last in zip(bounds, bounds[1:]):
        strip = placed[y0:y1, first:last]
        profile.append((correlation(strip, edges[y0:y1, first:last]), float((strip * strip).sum())))
    return profile


def _typing(reveals, fps):
    """A typing entrance in ``reveals`` (reveal_profile per frame, ending on the settled caption), or None.

    The caption counts as settled from the first frame after which every frame shows all its text
    strips. Each frame of the run just before shows the caption drawn from its left edge up to some
    strip and nothing after it; that drawn share (weighted by the strips' edge energy, about the share
    of the letters) only grows over at least two frames and starts at most at 70% (one value held over
    them is enough when it is at most 60%). The speed is the slope of the drawn share over time, fitted together with the settled
    frame, so a run cut off by the start of the measured window still gives it."""
    complete = [profile for profile in reveals[-5:] if len(profile) == TYPING_STRIPS]
    if len(complete) < 3:
        return None
    reference = [float(np.median([profile[strip][0] for profile in complete])) for strip in range(TYPING_STRIPS)]
    energy = [float(np.median([profile[strip][1] for profile in complete])) for strip in range(TYPING_STRIPS)]
    strongest = max(energy) or 1.0
    text = [strip for strip in range(TYPING_STRIPS) if energy[strip] >= TYPING_TEXT_ENERGY * strongest
            and reference[strip] >= 0.5]
    if len(text) < 4:
        return None
    total = sum(energy[strip] for strip in text)

    def drawn(profile):
        if len(profile) != TYPING_STRIPS:
            return None
        present = [profile[strip][0] >= TYPING_PRESENT * reference[strip] for strip in text]
        count = present.index(False) if False in present else len(present)
        if any(present[count:]):
            return None
        return round(sum(energy[strip] for strip in text[:count]) / total, 3)
    shares = [drawn(profile) for profile in reveals]
    index = len(shares)
    while index > 0 and shares[index - 1] == 1.0:
        index -= 1
    if index == 0 or index == len(shares):
        return None
    run, later = [], 1.0
    for position in range(index - 1, -1, -1):
        share = shares[position]
        if share is None or share > later or share <= 0:
            break
        run.append((position, share))
        later = share
    run = run[::-1]
    values = [share for _, share in run]
    # A two-letter reaction ('헉!') typed at 10 letters a second shows its first letter alone for three
    # frames: one partial share held over two frames or more is enough when it is at most 60%.
    if (len(run) < 2 or min(values) > 0.7 or (len(set(values)) < 2 and values[0] > 0.6)):
        return None
    slope = float(np.polyfit(np.array([position / fps for position, _ in run] + [index / fps]),
                             np.array(values + [1.0]), 1)[0])
    if slope <= 0:
        return None
    return {'kind': 'typing', 'frames': len(run), 'duration_sec': round(1.0 / slope, 3),
            'reveal_per_sec': round(slope, 3)}


def _moving(row, later):
    """An entrance keeps changing the picture; a held caption or a still background does not.
    ``later`` is the frame about 1/30 s after ``row`` (at 60 fps two frames can look the same)."""
    return (abs(row[0] - later[0]) > 0.02 or abs(row[1] - later[1]) > 0.001 or row[2] != later[2]
            or abs(row[3] - later[3]) > 0.02 or _sideways(row) != _sideways(later) or _angle(row) != _angle(later))


def classify_entrance(rows, fps, box_height, reveals=None):
    """rows: (score, scale, shift, alpha[, sideways, angle]) per frame (match_entrance), in time order,
    ending on the settled caption; ``reveals``: reveal_profile per frame (optional).

    The caption is settled from the first frame after which every frame matches it in place at full
    strength. The frames just before show how it came in: drawn from the left a little more each
    frame (typing), smaller and growing (pop), moved and coming back (slide), in place but faint and
    strengthening (fade), turned and coming back to level (rotate, ``start_degrees`` as ASS \\frz),
    smaller and turned, growing and coming back to level together (pop_rotate), moved from side to side
    and settling (shake, ``shake_ratio`` of the box height and ``shake_hz`` full swings a second) or up
    and down the same way (shake_vertical). Each of those frames must differ from the next one (a held previous caption
    or a still background does not move). One frame from nothing to settled is no effect; anything
    else is 'other'."""
    if not rows:
        return None
    reference = float(np.median([row[0] for row in rows[-5:]]))
    strength = float(np.median([row[3] for row in rows[-5:]]))
    if reference < 0.5:
        return None
    # Typing first: while it types, the caption's edges also strengthen as a fade's do, and its last
    # frames already match the whole caption well enough to look settled.
    typed = _typing(reveals, fps) if reveals else None
    if typed:
        return typed

    def settled(row):
        # Relative to the settled frames themselves: compression and a moving background lower both a little.
        return (row[0] >= SETTLED_SCORE * reference and row[1] >= 0.97 and abs(row[2]) <= 1
                and row[3] >= SETTLED_ALPHA * strength and abs(_sideways(row)) <= 1 and not _angle(row))
    index = len(rows) - 1
    while index > 0 and settled(rows[index - 1]):
        index -= 1
    if index == 0:
        return None        # already on screen when the window starts: its start was not seen
    rows = _unwrapped(rows, index)

    step = max(1, int(round(fps / 30)))

    def run_of(accept):
        found = []
        for position in range(index - 1, -1, -1):
            row, after = rows[position], rows[position + 1]
            # Positions are measured on a grid, so one frame can repeat the next; a held picture repeats both.
            if not accept(row, after) or not (_moving(row, rows[min(index, position + step)])
                                              or _moving(row, rows[min(index, position + 2 * step)])):
                break
            found.append(row)
        return found[::-1]
    # The first frame of an entrance often matches too weakly to be counted (the caption is at its
    # smallest or faintest), so a length counts one frame more than the frames that were seen.
    # Growing while turning back to level (pop_rotate), checked first: a pop's run stops at a turned frame.
    both = run_of(lambda row, after: row[0] >= 0.15 and abs(row[2]) <= 1 and abs(_sideways(row)) <= 1
                  and row[1] <= after[1] + 0.1
                  and (not _angle(after) or not _angle(row) or (_angle(row) > 0) == (_angle(after) > 0)))
    both_angles = [abs(_angle(row)) for row in both]
    if (len(both) >= 2 and min(row[1] for row in both) <= 0.85
            and max(row[1] for row in both) - min(row[1] for row in both) >= 0.1
            and sum(1 for row in both if _angle(row) and row[1] < 0.97) >= 2
            and both_angles[0] >= 3 and both_angles[0] >= max(both_angles) - 5):
        seen = float(min(row[1] for row in both[:2]))
        return {'kind': 'pop_rotate', 'frames': len(both), 'duration_sec': round((len(both) + 1) / fps, 3),
                'start_scale': round(max(ENTRANCE_SCALES[0], seen - (1 - seen) / len(both)), 2),
                'start_degrees': float(_angle(both[0]))}
    # A pop grows towards full size; its last frame can already match at full size without being settled.
    # A small caption can match a few degrees turned about as well as level (not a turn: those came first).
    pop = run_of(lambda row, after: row[0] >= 0.15 and abs(row[2]) <= 1 and row[1] <= after[1] + 0.1
                 and abs(_sideways(row)) <= 1 and abs(_angle(row)) <= POP_ANGLE_NOISE)
    # Each run must change within itself: two frames of a held previous caption next to the new one do not.
    if len(pop) >= 2 and min(row[1] for row in pop) <= 0.85 and max(row[1] for row in pop) - min(row[1] for row in pop) >= 0.1:
        seen = float(min(row[1] for row in pop[:2]))
        return {'kind': 'pop', 'frames': len(pop), 'duration_sec': round((len(pop) + 1) / fps, 3),
                'start_scale': round(max(ENTRANCE_SCALES[0], seen - (1 - seen) / len(pop)), 2)}
    # Up and down, in place sideways and level, settling (a vertical shake); before slides, whose run
    # can be the last swing of it.
    # A frame caught between two places can match a turn of a degree or two better than either place.
    bounce = run_of(lambda row, after: row[0] >= 0.3 and row[1] >= 0.97 and abs(_sideways(row)) <= 1
                    and abs(_angle(row)) <= 2)
    heights = [row[2] for row in bounce]
    signs = [1 if height > 0 else -1 for height in heights if abs(height) >= 2]
    vertical_turns = sum(1 for first, second in zip(signs, signs[1:]) if first != second)
    if len(bounce) >= 3 and vertical_turns >= 2 and max(abs(height) for height in heights) >= 3:
        span = (len(bounce) + 1) / fps
        return {'kind': 'shake_vertical', 'frames': len(bounce), 'duration_sec': round(span, 3),
                'shake_ratio': round(max(abs(height) for height in heights) / box_height, 3),
                'shake_hz': round((vertical_turns + 1) / (2 * span), 2)}
    # A slide comes back towards its place; its last frames can already be within a pixel of it.
    slide = run_of(lambda row, after: row[0] >= 0.3 and row[1] >= 0.97 and abs(row[2]) >= abs(after[2]) and _level(row)
                   and (after[2] == 0 or row[2] == 0 or (row[2] > 0) == (after[2] > 0)))
    if len(slide) >= 2 and abs(slide[0][2]) >= 3 and abs(slide[0][2]) - abs(slide[-1][2]) >= 2:
        first = slide[0][2]
        return {'kind': 'slide_up' if first > 0 else 'slide_down', 'frames': len(slide),
                'duration_sec': round((len(slide) + 1) / fps, 3), 'shift_ratio': round(abs(first) / box_height, 3)}
    fade = run_of(lambda row, after: row[1] >= 0.97 and abs(row[2]) <= 1 and _level(row)
                  and 0.05 * strength <= row[3] < SETTLED_ALPHA * strength and row[3] <= after[3] + 0.05)
    if len(fade) >= 2 and fade[0][3] <= FADE_START_ALPHA * strength and fade[-1][3] - fade[0][3] >= 0.1 * strength:
        return {'kind': 'fade', 'frames': len(fade), 'duration_sec': round((len(fade) + 1) / fps, 3),
                'start_alpha': round(fade[0][3] / strength, 2)}
    # A turn comes back towards level, from one side. Near level a frame's angle is uncertain by a few
    # degrees (a turn of one or two degrees can match best as a shift of a pixel or two), so the run only
    # has to stay on one side and come down overall.
    # A turned frame can match a step smaller (the turn blurs its edges; growing while turning came first).
    turn = run_of(lambda row, after: row[0] >= 0.3 and row[1] >= (0.9 if _angle(row) else 0.97)
                  and abs(row[2]) <= (1 if _angle(row) else 3)
                  and abs(_sideways(row)) <= 1
                  and (not _angle(after) or not _angle(row) or (_angle(row) > 0) == (_angle(after) > 0)))
    angles = [abs(_angle(row)) for row in turn]
    if (len(turn) >= 2 and angles[0] >= 3 and angles[0] - angles[-1] >= 2 and angles[0] >= max(angles) - 2
            and float(np.polyfit(np.arange(len(angles) + 1), np.array(angles + [0.0]), 1)[0]) < 0):
        return {'kind': 'rotate', 'frames': len(turn), 'duration_sec': round((len(turn) + 1) / fps, 3),
                'start_degrees': float(_angle(turn[0]))}
    # A shake moves the caption from side to side, in place and level, and settles.
    shake = run_of(lambda row, after: row[0] >= 0.3 and row[1] >= 0.97 and abs(row[2]) <= 1 and not _angle(row))
    sides = [_sideways(row) for row in shake]
    signs = [1 if side > 0 else -1 for side in sides if abs(side) >= 2]
    turns = sum(1 for first, second in zip(signs, signs[1:]) if first != second)
    if len(shake) >= 3 and turns >= 2 and max(abs(side) for side in sides) >= 3:
        span = (len(shake) + 1) / fps
        return {'kind': 'shake', 'frames': len(shake), 'duration_sec': round(span, 3),
                'shake_ratio': round(max(abs(side) for side in sides) / box_height, 3),
                'shake_hz': round((turns + 1) / (2 * span), 2)}
    last = rows[index - 1]
    # Nothing like this caption just before it, or a held picture (the previous caption) that switched
    # to it in one frame.
    if last[0] < 0.5 * reference or index <= step or not _moving(rows[index - 1 - step], last):
        return {'kind': 'none', 'frames': 0, 'duration_sec': 0.0}
    # How far the frames before it were turned, when they matched the caption at all: a caption turned
    # far can reach out of the measured region (backend/reference_style_worker.py measures it again).
    turned = [abs(_angle(row)) for row in rows[:index] if row[0] >= 0.3]
    return {'kind': 'other', 'frames': 0, 'duration_sec': None, 'largest_turn': float(max(turned, default=0))}


def _unwrapped(rows, index):
    """The rows before ``index`` with each turn made continuous with the next frame's: a caption's edges
    turned half round look almost the same, so a frame turned 120 degrees can match best at -60. Going
    back from the settled caption, an angle that jumps more than a quarter turn from the next frame's
    is taken half a turn round (the result can pass 180)."""
    rows = list(rows)
    later = 0.0
    for position in range(index - 1, -1, -1):
        row = rows[position]
        angle = _angle(row)
        if angle:
            angle = min((angle, angle + 180, angle - 180), key=lambda value: abs(value - later))
            if angle != _angle(row):
                rows[position] = tuple(row[:5]) + (angle,) + tuple(row[6:])
            later = angle
    return rows


def entrance_summary(entrances):
    """The way most measured captions came in, with the median length and size of the motion."""
    found = [item for item in entrances if item]
    if not found:
        return None
    kinds = Counter(item['kind'] for item in found)
    kind, count = kinds.most_common(1)[0]
    same = [item for item in found if item['kind'] == kind]
    result = {'kind': kind, 'share': round(count / len(found), 3), 'measured': len(found), 'kinds': dict(kinds)}
    durations = [item['duration_sec'] for item in same if item.get('duration_sec') is not None]
    if durations and kind != 'none':
        result['duration_sec'] = _percentile(durations, .5)
    for key in ('start_scale', 'shift_ratio', 'shift_frame_ratio', 'start_alpha', 'reveal_per_sec', 'chars_per_sec',
                'start_degrees', 'shake_ratio', 'shake_frame_ratio', 'shake_hz'):
        values = [item[key] for item in same if item.get(key) is not None]
        if values:
            result[key] = _percentile(values, .5)
    return result


# ---------------------------------------------------------------------------
# Caption look: fill and outline/box colors, outline thickness, glyph height, emphasized words
# ---------------------------------------------------------------------------

def kmeans_colors(pixels, k=6, *, iterations=12, sample=40000, seed=0):
    """Deterministic k-means of RGB pixels: (centers, labels for every pixel)."""
    pixels = np.asarray(pixels, dtype=np.float32).reshape(-1, 3)
    random = np.random.RandomState(seed)
    chosen = pixels if len(pixels) <= sample else pixels[random.choice(len(pixels), sample, replace=False)]
    k = max(1, min(k, len(chosen)))
    centers = [chosen[random.randint(len(chosen))]]
    for _ in range(1, k):
        distance = np.min([((chosen - center) ** 2).sum(axis=1) for center in centers], axis=0)
        total = float(distance.sum())
        centers.append(chosen[random.choice(len(chosen), p=distance / total)] if total > 0 else chosen[random.randint(len(chosen))])
    centers = np.array(centers, dtype=np.float32)
    for _ in range(iterations):
        labels = ((chosen[:, None, :] - centers[None]) ** 2).sum(axis=2).argmin(axis=1)
        for index in range(k):
            members = chosen[labels == index]
            if len(members):
                centers[index] = members.mean(axis=0)
    labels = np.empty(len(pixels), dtype=np.int32)
    for start in range(0, len(pixels), 200000):
        part = pixels[start:start + 200000]
        labels[start:start + 200000] = ((part[:, None, :] - centers[None]) ** 2).sum(axis=2).argmin(axis=1)
    return centers, labels


def dilate(mask, steps=1):
    """Binary dilation by a 3x3 square, ``steps`` times (numpy only)."""
    grown = np.asarray(mask, dtype=bool).copy()
    for _ in range(steps):
        padded = np.pad(grown, 1)
        grown = (padded[:-2, :-2] | padded[:-2, 1:-1] | padded[:-2, 2:] | padded[1:-1, :-2] | padded[1:-1, 1:-1]
                 | padded[1:-1, 2:] | padded[2:, :-2] | padded[2:, 1:-1] | padded[2:, 2:])
    return grown


def _hex(color):
    return '#%02X%02X%02X' % tuple(int(round(min(255, max(0, value)))) for value in color)


def _close(colors, reference, limit=45.0):
    return np.sqrt(((np.asarray(colors, np.float32) - np.asarray(reference, np.float32)) ** 2).sum(axis=-1)) <= limit


def _enclosed(border, reach):
    """Pixels with a ``border`` pixel within ``reach`` on both sides along a row or along a column:
    a letter stroke is closed in across its width (long strokes are open along their length)."""
    border = np.asarray(border, dtype=bool)
    found = np.zeros_like(border)
    for axis in (0, 1):
        moved = np.moveaxis(border, axis, -1).astype(np.int32)
        total = np.concatenate([np.zeros(moved.shape[:-1] + (1,), np.int32), np.cumsum(moved, axis=-1)], axis=-1)
        length = moved.shape[-1]
        index = np.arange(length)
        before = total[..., index] - total[..., np.maximum(0, index - reach)]
        after = total[..., np.minimum(length, index + 1 + reach)] - total[..., index + 1]
        found |= np.moveaxis((before > 0) & (after > 0), -1, axis)
    return found


def _dominant(colors):
    """Most common color of a pixel set (coarse bins), as the mean of that bin, and that bin's share."""
    colors = np.asarray(colors, dtype=np.float32).reshape(-1, 3)
    if not len(colors):
        return None, 0.0
    bins = (colors // 32).astype(np.int32)
    keys = bins[:, 0] * 64 + bins[:, 1] * 8 + bins[:, 2]
    counts = np.bincount(keys)
    common = counts.argmax()
    return colors[keys == common].mean(axis=0), float(counts[common]) / len(colors)


def _letter_color(color):
    """Emphasis colors are vivid, near white or near black; grays and browns are usually video seen
    through a letter's open space."""
    high, low = float(np.max(color)), float(np.min(color))
    return (high >= 120 and (high - low) / high >= 0.45) or low >= 210 or high <= 50


def caption_look(crop, lines, frame_height):
    """Measure one caption from an RGB crop around it.

    ``lines``: boxes relative to the crop, with the reader's characters and their x positions.
    The text fill is a color made of thin strokes whose surroundings (2-3 px away) are one
    consistent color: the outline, or the box behind the text. Without such a surrounding (plain
    text on video) the fill is the most text-like color and no outline is reported. Emphasized
    words are characters whose own fill (the pixels the outline or box encloses) is clearly
    another color than the rest.
    """
    crop = np.asarray(crop, dtype=np.uint8)
    height, width = crop.shape[:2]
    inside = np.zeros((height, width), dtype=bool)
    for line in lines:
        x0, y0, x1, y1 = [int(round(v)) for v in line['box'][:4]]
        inside[max(0, y0):max(0, y1), max(0, x0):max(0, x1)] = True
    if not inside.any():
        return None
    centers, labels = kmeans_colors(crop.reshape(-1, 3), 8)
    labels = labels.reshape(height, width)
    columns = inside.any(axis=0)
    # The band along each line box's edge: video or a box behind the text, rarely the letters themselves.
    edge = np.zeros_like(inside)
    for line in lines:
        x0, y0, x1, y1 = [int(round(v)) for v in line['box'][:4]]
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(width, x1), min(height, y1)
        if x1 - x0 > 4 and y1 - y0 > 4:
            edge[y0:y1, x0:x1] = True
            edge[y0 + 2:y1 - 2, x0 + 2:x1 - 2] = False
    candidates = []
    for index, center in enumerate(centers):
        mask = labels == index
        count = int(mask.sum())
        if count < 30:
            continue
        inside_share = float((mask & inside).sum()) / count
        coverage = float((mask & inside).any(axis=0)[columns].mean()) if columns.any() else 0.0
        edge_share = float((mask & edge).sum()) / max(1, int(edge.sum()))
        ring = dilate(mask, 3) & ~dilate(mask, 1)
        # Letter strokes are thin: many of their pixels touch another color. A box behind the text is solid.
        thinness = float((dilate(~mask, 1) & mask).sum()) / count
        if inside_share < 0.85 or coverage < 0.25 or edge_share > 0.3 or thinness < 0.12 or not ring.any():
            continue
        ring_colors = crop[ring].astype(np.float32)
        surround = np.median(ring_colors, axis=0)
        candidates.append({'index': index, 'color': center, 'count': count, 'coverage': coverage, 'thinness': thinness,
                           'surround': surround, 'consistency': float(_close(ring_colors, surround).mean()),
                           'contrast': float(np.sqrt(((center - surround) ** 2).sum()))})
    enclosed = [item for item in candidates if item['consistency'] >= 0.6 and item['contrast'] >= 60]
    if enclosed:
        main = max(enclosed, key=lambda item: item['count'] * item['coverage'])
        for other in enclosed:
            # Dark letters on a light box and the light box around them enclose each other: the letters are thinner.
            if (other is not main and _close(other['color'], main['surround'], 60) and _close(main['color'], other['surround'], 60)
                    and other['thinness'] > main['thinness']):
                main = other
        border = main['surround']
    else:
        plain = [item for item in candidates if item['contrast'] >= 40]
        if not plain:
            return None
        main = max(plain, key=lambda item: item['count'] * item['coverage'])
        border = None
    if border is not None:
        luma = 0.299 * border[0] + 0.587 * border[1] + 0.114 * border[2]
        saturation = (float(np.max(border)) - float(np.min(border))) / max(float(np.max(border)), 1.0)
        # A mid-gray "outline" is more likely the video around plain letters than a drawn outline.
        if float(np.sqrt(((main['color'] - border) ** 2).sum())) < 90 or (90 <= luma <= 200 and saturation < 0.25):
            border = None
    fill_mask = labels == main['index']
    result = {'fill_color': _hex(main['color'])}
    letters = fill_mask
    if border is not None:
        border_mask = _close(crop, border)
        line_height = float(np.median([line['box'][3] - line['box'][1] for line in lines]))
        letters = inside & ~border_mask & _enclosed(border_mask, max(3, int(round(0.25 * line_height))))
        letters &= ~_close(crop, border, 90)
        # How far the surrounding color reaches from the letters: an outline is a few pixels wide,
        # a box fills the line area around the text.
        reached, previous = 0, dilate(fill_mask, 1)
        for distance in range(2, 25):
            grown = dilate(fill_mask, distance)
            ring = grown & ~previous
            previous = grown
            if not ring.any() or float(_close(crop[ring], border).mean()) < 0.6:
                break
            reached = distance
        around_text = inside & ~dilate(fill_mask, 1)
        box_share = float(_close(crop[around_text], border).mean()) if around_text.any() else 0.0
        if box_share >= 0.8:
            result.update(kind='box', box_color=_hex(border))
        else:
            result.update(kind='outline', outline_color=_hex(border), outline_px=reached)
    else:
        result['kind'] = 'plain'
    glyphs = []
    # Letter height from fill pixels the outline/box encloses, so light video around the text is not counted.
    strokes = fill_mask & letters if border is not None else fill_mask
    for line in lines:
        x0, y0, x1, y1 = [int(round(v)) for v in line['box'][:4]]
        rows = strokes[max(0, y0):max(0, y1), max(0, x0):max(0, x1)].sum(axis=1)
        filled = np.flatnonzero(rows >= max(2, 0.02 * max(1, x1 - x0)))
        if len(filled):
            glyphs.append(int(filled[-1] - filled[0] + 1))
    if glyphs:
        result['glyph_height_px'] = int(np.median(glyphs))
        result['glyph_height_ratio'] = round(float(np.median(glyphs)) / frame_height, 4)
    if border is None:
        return result
    marked = []
    for line in lines:
        characters = [item for item in (line.get('chars') or []) if item['char'].strip()]
        y0, y1 = max(0, int(round(line['box'][1]))), max(0, int(round(line['box'][3])))
        for position, character in enumerate(characters):
            left = (characters[position - 1]['x'] + character['x']) / 2 if position else line['box'][0]
            right = (character['x'] + characters[position + 1]['x']) / 2 if position + 1 < len(characters) else line['box'][2]
            x0, x1 = max(0, int(round(left))), min(width, int(round(right)))
            pixels = crop[y0:y1, x0:x1][letters[y0:y1, x0:x1]].astype(np.float32)
            # Gaps between letters and their open spaces show the video seen above and below the text.
            seen = crop[y0:y1, x0:x1][edge[y0:y1, x0:x1]].astype(np.float32)
            if len(pixels) and len(seen):
                backdrop = np.unique((seen // 16).astype(np.int32), axis=0) * 16 + 8
                distance = np.sqrt(((pixels[:, None, :] - backdrop[None]) ** 2).sum(axis=2)).min(axis=1)
                pixels = pixels[distance > 45]
            color, share = _dominant(pixels)
            marked.append({**character, 'fill': color, 'share': share})
    words, current = [], None
    for character in marked:
        color = character['fill']
        different = (color is not None and not _close(color, main['color'], 90) and character['share'] >= 0.4
                     and _letter_color(color))
        if different and current is not None and _close(color, current['_color'], 70):
            current['text'] += character['char']
        elif different:
            current = {'text': character['char'], 'color': _hex(color), '_color': color}
            words.append(current)
        else:
            current = None
    for word in words:
        word.pop('_color')
    result['emphasis'] = words
    result['emphasis_colors'] = sorted({word['color'] for word in words})
    return result


# ---------------------------------------------------------------------------
# Sound effects: sudden sounds, what they resemble, and where they sit against cuts and captions
# ---------------------------------------------------------------------------

SOUND_RATE = 16000
ONSET_FRAME, ONSET_HOP = 512, 160          # 32 ms windows every 10 ms at 16 kHz

# Descriptions offered to the sound model (CLAP) for each sudden sound. Similarity ranks, not detections.
EFFECT_DESCRIPTIONS = {
    'whoosh': 'a whoosh sound effect', 'pop': 'a pop sound effect', 'ding': 'a ding bell notification sound',
    'boing': 'a cartoon boing sound effect', 'impact': 'a punch impact hit sound effect',
    'drum': 'a drum hit or rimshot', 'shutter': 'a camera shutter click', 'scratch': 'a record scratch sound effect',
    'laugh': 'a laugh track or audience laughter', 'applause': 'applause and cheering',
    'explosion': 'an explosion or a gunshot', 'typing': 'keyboard typing sound', 'glitch': 'a digital glitch sound effect',
}
OTHER_DESCRIPTIONS = {'speech': 'a person speaking', 'music': 'background music', 'noise': 'room noise'}
EFFECT_LABELS = {
    'whoosh': '휘익(바람 가르는 소리)', 'pop': '뽁(팝)', 'ding': '띠링(종·알림)', 'boing': '띠용(만화 효과음)',
    'impact': '퍽(타격)', 'drum': '둥·탁(드럼)', 'shutter': '찰칵(셔터)', 'scratch': '끼익(스크래치)',
    'laugh': '웃음소리', 'applause': '박수·환호', 'explosion': '폭발·총소리', 'typing': '타자 소리', 'glitch': '지직(글리치)',
}


def onset_strength(samples):
    """Spectral flux (sum of log-magnitude increases) and level (dBFS) every 10 ms of 16 kHz mono audio."""
    samples = np.asarray(samples, dtype=np.float32)
    count = 1 + (len(samples) - ONSET_FRAME) // ONSET_HOP if len(samples) >= ONSET_FRAME else 0
    flux, level = np.zeros(count, np.float32), np.full(count, -120.0, np.float32)
    if not count:
        return flux, level
    window = np.hanning(ONSET_FRAME).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(samples, ONSET_FRAME)
    previous = None
    for start in range(0, count, 2048):
        chunk = frames[np.arange(start, min(count, start + 2048)) * ONSET_HOP]
        magnitude = np.log1p(10 * np.abs(np.fft.rfft(chunk * window, axis=1)))
        stacked = magnitude if previous is None else np.vstack([previous[None], magnitude])
        rise = np.maximum(0, np.diff(stacked, axis=0)).sum(axis=1)
        if previous is None:
            rise = np.concatenate([[0.0], rise])
        flux[start:start + len(chunk)] = rise
        level[start:start + len(chunk)] = 20 * np.log10(np.sqrt((chunk ** 2).mean(axis=1)) + 1e-6)
        previous = magnitude[-1]
    return flux, level


def find_onsets(flux, level, *, strength=4.0, window_sec=1.5, spacing_sec=0.15, quietest_db=-45.0):
    """Sudden sounds: spectral-flux peaks far above the flux around them (median + strength x MAD)."""
    flux, level = np.asarray(flux, np.float32), np.asarray(level, np.float32)
    step = ONSET_HOP / SOUND_RATE
    window, spacing = int(round(window_sec / step)), max(1, int(round(spacing_sec / step)))
    found = []
    last = -spacing
    for index in range(1, len(flux) - 1):
        value = flux[index]
        if value < flux[index - 1] or value < flux[index + 1] or index - last < spacing:
            continue
        around = flux[max(0, index - window):index + window + 1]
        median = float(np.median(around))
        spread = float(np.median(np.abs(around - median))) + 1e-3
        score = float((value - median) / spread)
        loudest = float(level[index:index + 30].max())   # the next 0.3 s
        if score < strength or loudest < quietest_db:
            continue
        # How far it rises above the usual loudness around it (the 90th percentile of 10 ms levels
        # 0.5-3 s before and after): speech syllables and music beats stay near that level.
        around = np.concatenate([level[max(0, index - 300):max(0, index - 50)], level[index + 50:index + 300]])
        usual = float(np.percentile(around, 90)) if len(around) else -120.0
        found.append({'time_sec': round(index * step, 3), 'strength': round(score, 2), 'level_db': round(loudest, 1),
                      'prominence_db': round(loudest - usual, 1)})
        last = index
    return found


EFFECT_PROMINENCE_DB = 8.0   # chosen on public speech with synthetic music: no speech or beat reached it,
                             # 10 of 12 added effects did (measured 2026-12-02, see the audit document)


def effect_candidates(onsets, *, prominence_db=EFFECT_PROMINENCE_DB, merge_sec=0.35):
    """Sudden sounds standing well above the loudness around them, one per sound (its strongest onset)."""
    kept = []
    # Loudest first; onsets of the same sound measure about the same loudness, so among those the
    # sharper attack marks when it starts.
    for onset in sorted((item for item in onsets if item['prominence_db'] >= prominence_db),
                        key=lambda item: (round(item['prominence_db']), item['strength']), reverse=True):
        if all(abs(onset['time_sec'] - other['time_sec']) > merge_sec for other in kept):
            kept.append(onset)
    return sorted(kept, key=lambda item: item['time_sec'])


def _speaking(time_sec, transcript, margin=0.05):
    for row in transcript or ():
        words = row.get('words') or [row]
        for word in words:
            if word.get('start_sec', 0) - margin <= time_sec <= word.get('end_sec', 0) + margin:
                return True
    return False


def sound_effects(candidates, rankings, transcript, cut_times, caption_starts, *, near_cut=0.15, near_caption=0.25):
    """Where the added sounds sit: at cuts, at captions appearing, during speech.

    ``rankings`` (optional) holds, per candidate, effect descriptions sorted by the sound
    model's similarity ({'key', 'score'}); the first one is reported as what it resembles.
    """
    effects = []
    for position, candidate in enumerate(candidates):
        ranking = rankings[position] if rankings else None
        kind = next((item['key'] for item in ranking or () if item['key'] in EFFECT_DESCRIPTIONS), None)
        time_sec = candidate['time_sec']
        cut_distance = min((abs(time_sec - cut) for cut in cut_times), default=None)
        caption_distance = min((abs(time_sec - start) for start in caption_starts), default=None)
        effects.append({**candidate, 'kind': kind or 'unknown', 'label': EFFECT_LABELS.get(kind, '알 수 없음'),
                        'at_cut': cut_distance is not None and cut_distance <= near_cut,
                        'at_caption': caption_distance is not None and caption_distance <= near_caption,
                        'during_speech': _speaking(time_sec, transcript)})
    return effects


# ---------------------------------------------------------------------------
# Summaries the review screen shows and an editing style stores
# ---------------------------------------------------------------------------

FIXED_TEXT_SEC = 20.0      # text on screen this long (logos, watermarks, HUD, standing titles) is not a caption


def _words(transcript):
    for row in transcript or ():
        for word in row.get('words') or [row]:
            if 'start_sec' in word and 'end_sec' in word and str(word.get('text', word.get('word', ''))).strip():
                yield {'start_sec': float(word['start_sec']), 'end_sec': float(word['end_sec']),
                       'text': str(word.get('text', word.get('word', '')))}


def speech_match(caption_text, words, start_sec, end_sec, *, margin=0.6):
    """How much of a caption's text was being said around it (0-1), and when that speech started."""
    near = [word for word in words if word['end_sec'] >= start_sec - margin and word['start_sec'] <= end_sec + margin]
    caption = normalized_text(caption_text)
    spoken = normalized_text(''.join(word['text'] for word in near))
    if not caption or not spoken:
        return 0.0, None
    matcher = SequenceMatcher(None, caption, spoken, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    first = None
    for word in near:
        if normalized_text(word['text']) and normalized_text(word['text']) in caption:
            first = word['start_sec']
            break
    return round(matched / len(caption), 3), first


def _mode(values):
    values = [value for value in values if value is not None]
    return Counter(values).most_common(1)[0][0] if values else None


def _color_bucket(color):
    """Group near colors (#FEFEFE and #FFFFFF) by rounding each channel to 0/64/128/192/255."""
    if not color:
        return None
    channels = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    return _hex([min(255, round(value / 64) * 64) for value in channels])


def _placement(box, frame_width, frame_height):
    x0, y0, x1, y1 = box[:4]
    center_y = (y0 + y1) / 2 / frame_height
    return {'center_x': round((x0 + x1) / 2 / frame_width, 3), 'top': round(y0 / frame_height, 3),
            'bottom_margin': round(1 - y1 / frame_height, 3), 'width': round((x1 - x0) / frame_width, 3),
            'band': 'top' if center_y < 1 / 3 else 'bottom' if center_y > 2 / 3 else 'middle'}


def caption_group_summary(captions, duration_sec, frame_width, frame_height):
    if not captions:
        return None
    minutes = duration_sec / 60 if duration_sec else 0
    places = [_placement(track['box'], frame_width, frame_height) for track in captions]
    looks = [track.get('look') or {} for track in captions]
    durations = [track['end_sec'] - track['start_sec'] for track in captions]
    characters = [len(normalized_text(track['text'])) for track in captions]
    lines = [track['text'].count('\n') + 1 for track in captions]
    starts = sorted(track['start_sec'] for track in captions)
    ordered = sorted(captions, key=lambda track: track['start_sec'])
    gaps = [b['start_sec'] - a['end_sec'] for a, b in zip(ordered, ordered[1:])]
    emphasized = [look for look in looks if look.get('emphasis')]
    emphasis_colors = Counter(_color_bucket(word['color']) for look in emphasized for word in look['emphasis'])
    outline = [look.get('outline_px') for look in looks if look.get('kind') == 'outline']
    glyphs = [look['glyph_height_ratio'] for look in looks if look.get('glyph_height_ratio')]
    return {
        'count': len(captions),
        'per_minute': round(len(captions) / minutes, 2) if minutes else None,
        'band': _mode(place['band'] for place in places),
        'center_x': _percentile([place['center_x'] for place in places], .5),
        'bottom_margin': _percentile([place['bottom_margin'] for place in places], .5),
        'top': _percentile([place['top'] for place in places], .5),
        'glyph_height_ratio': _percentile(glyphs, .5),
        'lines': dict(Counter(lines)),
        'characters': {'median': _percentile(characters, .5), 'p90': _percentile(characters, .9)},
        'duration_sec': {'median': _percentile(durations, .5), 'p10': _percentile(durations, .1), 'p90': _percentile(durations, .9)},
        'characters_per_sec': _percentile([c / d for c, d in zip(characters, durations) if d > 0], .5),
        'gap_sec': {'median': _percentile(gaps, .5), 'p90': _percentile(gaps, .9)} if gaps else None,
        'look': {
            'kind': _mode(look.get('kind') for look in looks),
            'fill_color': _mode(_color_bucket(look.get('fill_color')) for look in looks),
            'outline_color': _mode(_color_bucket(look.get('outline_color')) for look in looks if look.get('kind') == 'outline'),
            'outline_px': _percentile(outline, .5),
            'box_color': _mode(_color_bucket(look.get('box_color')) for look in looks if look.get('kind') == 'box'),
        },
        'emphasis': {'share': round(len(emphasized) / len(captions), 3), 'colors': dict(emphasis_colors.most_common(4)),
                     'examples': [word['text'] for look in emphasized for word in look['emphasis']][:12]},
        'entrance': entrance_summary([track.get('entrance') for track in captions]),
        'examples': list(dict.fromkeys(' '.join(track['text'].split()) for track in ordered if track['text'].strip()))[:12],
        'first_starts_sec': starts[:3],
    }


def caption_summary(tracks, duration_sec, frame_width, frame_height, transcript):
    """Split read text into captions of what was said, other captions and fixed text, and summarize each."""
    words = list(_words(transcript))
    fixed, said, other = [], [], []
    for track in tracks:
        length = track['end_sec'] - track['start_sec']
        if length >= FIXED_TEXT_SEC or (duration_sec and length >= 0.4 * duration_sec):
            fixed.append(track)
            continue
        if words:
            share, first = speech_match(track['text'], words, track['start_sec'], track['end_sec'])
            track['speech_share'] = share
            if first is not None:
                track['speech_offset_sec'] = round(track['start_sec'] - first, 3)
            (said if share >= 0.5 else other).append(track)
        else:
            other.append(track)
    result = {
        'speech_captions': caption_group_summary(said, duration_sec, frame_width, frame_height),
        'other_captions': caption_group_summary(other, duration_sec, frame_width, frame_height),
        'fixed_text': [{'text': track['text'], 'start_sec': track['start_sec'], 'end_sec': track['end_sec'],
                        **_placement(track['box'], frame_width, frame_height)} for track in fixed][:10],
        'transcript_available': bool(words),
    }
    offsets = [track['speech_offset_sec'] for track in said if 'speech_offset_sec' in track]
    if result['speech_captions'] and offsets:
        result['speech_captions']['start_after_speech_sec'] = {
            'median': _percentile(offsets, .5), 'p10': _percentile(offsets, .1), 'p90': _percentile(offsets, .9)}
    if words:
        spoken = sum(word['end_sec'] - word['start_sec'] for word in words)
        covered = sum(max(0.0, min(word['end_sec'], track['end_sec']) - max(word['start_sec'], track['start_sec']))
                      for word in words for track in said)
        result['speech_covered_share'] = round(min(1.0, covered / spoken), 3) if spoken else None
    return result


PAUSE_DROP_DB = 6.0   # a gap between recognized words is a pause only when the sound drops this much


def _heard_gap(level, step, a, b):
    """True when the sound between two recognized words is PAUSE_DROP_DB below the two words themselves.

    Speech recognition leaves out words now and then (a gap of several seconds with speech in it) and its
    word times can be off; a pause is where the voice actually stops. With music under the speech the
    level still drops by the voice's share."""
    def frames(start, end):
        first, last = int(start / step), int(end / step)
        return level[max(0, first):max(first + 1, min(len(level), last))]
    gap = frames(a['end_sec'], b['start_sec'])
    words = np.concatenate([frames(a['start_sec'], a['end_sec']), frames(b['start_sec'], b['end_sec'])])
    if not len(gap) or not len(words):
        return True
    return float(np.median(gap)) <= float(np.median(words)) - PAUSE_DROP_DB


def speech_summary(transcript, cut_times, level=None, step=None):
    """Pauses left between words in the finished video, and whether cuts fall in pauses or mid-speech.

    ``level`` (dBFS every ``step`` seconds) checks each gap: one without a drop in sound is a word speech
    recognition missed, not a pause (counted as ``unheard_gaps``)."""
    words = sorted(_words(transcript), key=lambda word: word['start_sec'])
    if not words:
        return None
    gaps = [(a, b) for a, b in zip(words, words[1:]) if b['start_sec'] > a['end_sec']]
    heard = [(a, b) for a, b in gaps if level is None or not step or _heard_gap(level, step, a, b)]
    pauses = [b['start_sec'] - a['end_sec'] for a, b in heard]
    inside = sum(1 for cut in cut_times if any(w['start_sec'] + 0.05 < cut < w['end_sec'] - 0.05 for w in words))
    return {'words': len(words),
            'pause_sec': {'median': _percentile(pauses, .5), 'p90': _percentile(pauses, .9)} if pauses else None,
            'long_pause_share': round(sum(1 for p in pauses if p >= 0.5) / len(pauses), 3) if pauses else None,
            'cuts_inside_words_share': round(inside / len(cut_times), 3) if cut_times else None,
            **({'unheard_gaps': len(gaps) - len(heard)} if level is not None and step else {})}


def effect_summary(effects, duration_sec):
    if effects is None:
        return None
    minutes = duration_sec / 60 if duration_sec else 0
    count = len(effects)
    kinds = Counter(effect['kind'] for effect in effects)

    def share(key):
        return round(sum(1 for effect in effects if effect[key]) / count, 3) if count else None
    return {'count': count, 'per_minute': round(count / minutes, 2) if minutes else None,
            'prominence_db': _percentile([effect['prominence_db'] for effect in effects], .5),
            'at_cut_share': share('at_cut'), 'at_caption_share': share('at_caption'),
            'during_speech_share': share('during_speech'),
            'kinds': {EFFECT_LABELS.get(kind, '알 수 없음'): number for kind, number in kinds.most_common(6)},
            'examples': [{'time_sec': effect['time_sec'], 'label': effect['label'], 'at_cut': effect['at_cut'],
                          'at_caption': effect['at_caption']} for effect in effects[:12]]}
