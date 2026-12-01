"""Time mapping shared by editing-style analysis, human approval and saved examples."""
import math
from typing import NamedTuple


class Span(NamedTuple):
    output_start: float
    output_end: float
    source_start: float
    source_end: float

    def touches(self, other):
        return self.output_end == other.output_start and self.source_end == other.source_start

    def source_at(self, time):
        if time == self.output_end:
            return self.source_end
        amount = (time-self.output_start)/(self.output_end-self.output_start)
        return self.source_start + amount*(self.source_end-self.source_start)


def _bounds(item):
    if not isinstance(item, dict):
        return None
    values = [item.get(key) for key in ('output_start_sec','output_end_sec','source_start_sec','source_end_sec')]
    if (all(type(v) in (int,float) and math.isfinite(v) for v in values)
            and 0 <= values[0] < values[1] and 0 <= values[2] < values[3]):
        return Span(*values)
    return None


def correspondence_spans(match):
    """The legacy sentence estimate, or every ordered measured word on both clocks."""
    outer = _bounds(match)
    if not outer:
        return []
    if 'word_alignment' not in match:
        return [] if match.get('match_basis') == 'exact_word_sequence' else [outer]
    words = match['word_alignment']
    if not isinstance(words,list) or not words:
        return []
    spans = []
    for word in words:
        span = _bounds(word)
        if (not span or not outer.output_start <= span.output_start < span.output_end <= outer.output_end
                or not outer.source_start <= span.source_start < span.source_end <= outer.source_end
                or (spans and (span.output_start < spans[-1].output_end or span.source_start < spans[-1].source_end))):
            return []
        spans.append(span)
    return spans


def matched_source_span(match, start, end):
    """Return source times only when the whole requested interval is covered."""
    if not all(type(v) in (int,float) and math.isfinite(v) for v in (start,end)) or start > end:
        return None
    spans = correspondence_spans(match)
    if start == end:
        for span in spans:
            if span.output_start <= start < span.output_end:
                time = span.source_at(start)
                return time, time
        return None
    selected = [s for s in spans if s.output_start < end and s.output_end > start]
    if (not selected or selected[0].output_start > start or end > selected[-1].output_end
            or any(not left.touches(right) for left,right in zip(selected,selected[1:]))):
        return None
    return selected[0].source_at(start),selected[-1].source_at(end)
