"""Keep reviewed examples separate from tentative source/output alignment."""

import math
import re
if __package__:
    from .speech_correspondence import matched_source_span
else:
    from speech_correspondence import matched_source_span


def _finite_number(value):
    return type(value) in (int,float) and math.isfinite(value)


def _verified_source_span(match, selected_matches, start, end):
    """Check a selected match actually supports these output/source times."""
    if not isinstance(match,dict) or match not in selected_matches:
        return None
    keys=('output_start_sec','output_end_sec','source_start_sec','source_end_sec')
    values=[match.get(key) for key in keys]
    if any(not _finite_number(value) for value in [*values,start,end]):return None
    a,b,c,d=values
    if not (0<=a<=start<=end<=b and 0<=c<d and a<b):return None
    if start==end and start==b:return None
    for other in selected_matches:
        if not isinstance(other,dict) or other == match:continue
        left,right=other.get('output_start_sec'),other.get('output_end_sec')
        if not _finite_number(left) or not _finite_number(right) or right<=left:continue
        if (left<=start<right if start==end else left<end and right>start):return None
    return matched_source_span(match,start,end)


def _same_time(left,right):
    return _finite_number(left) and _finite_number(right) and math.isclose(left,right,rel_tol=0,abs_tol=1e-8)


def _paired_fade_measurement(observation, selected_matches):
    """Recheck the stored frame witnesses against the currently accepted source mapping."""
    if (not isinstance(observation, dict) or observation.get('kind') != 'transition'
            or observation.get('basis') != 'paired_fade_samples' or not isinstance(selected_matches, list)):
        return None
    comparison, params = observation.get('source_comparison'), observation.get('parameters')
    if not isinstance(comparison, dict) or not isinstance(params, dict):
        return None
    match = comparison.get('match')
    if (not isinstance(match, dict) or match.get('reviewed') is False or
            comparison.get('status') not in ('draft', 'reviewed_match_estimated_time')):
        return None
    start, end = observation.get('start_sec'), observation.get('end_sec')
    source = _verified_source_span(match, selected_matches, start, end)
    if (source is None or start >= end or not _same_time(params.get('duration_sec'), end-start)
            or params['duration_sec'] <= 0
            or not _same_time(comparison.get('output_time_sec'), start)
            or not _same_time(comparison.get('source_time_sec'), source[0])
            or not _same_time(comparison.get('source_start_sec'), source[0])
            or not _same_time(comparison.get('source_end_sec'), source[1])):
        return None

    direction = params.get('transition_type')
    times, frames = observation.get('sample_times_sec'), params.get('frame_samples')
    if (direction not in ('fade_in', 'fade_out') or not isinstance(times, list) or len(times) < 3
            or not isinstance(frames, list) or len(frames) != len(times)
            or not _same_time(times[0], start) or not _same_time(times[-1], end)):
        return None
    if 'decoded_sample_count' in params:
        count = params['decoded_sample_count']
        if type(count) is not int or count < len(frames):
            return None
    gains = []
    previous_frame = None
    for index, (time, frame) in enumerate(zip(times, frames)):
        if (not isinstance(frame, dict) or not _finite_number(time) or not start <= time <= end
                or (index > 0 and time <= times[index-1]) or not _same_time(frame.get('output_time_sec'), time)):
            return None
        # The last displayed sample is part of the measurement. A second
        # reviewed match beginning exactly there would make this frame ambiguous.
        mapped = _verified_source_span(match, selected_matches, time, time)
        actual, next_time = frame.get('source_time_sec'), frame.get('source_frame_end_sec')
        if (mapped is None or not _same_time(frame.get('mapped_source_time_sec'), mapped[0])
                or not _finite_number(actual) or actual < 0):
            return None
        if next_time is not None:
            if not _finite_number(next_time) or not actual <= mapped[0] < next_time:
                return None
        elif not _same_time(actual, mapped[0]):
            return None
        if previous_frame is not None:
            previous_time, previous_end = previous_frame
            if (actual < previous_time or (actual == previous_time and next_time != previous_end)
                    or (actual > previous_time and previous_end is not None and actual < previous_end)):
                return None
        previous_frame = (actual, next_time)
        gain = frame.get('gain')
        if not _finite_number(gain) or not 0 <= gain <= 1:
            return None
        gains.append(gain)
    if direction == 'fade_out':
        gains.reverse()
    if gains[0] != 0 or gains[-1] != 1 or any(a >= b for a,b in zip(gains, gains[1:])):
        return None
    return {'transition_type': direction, 'duration_sec': params['duration_sec']}


def reviewed_fade_measurement(observation, selected_matches):
    if not isinstance(observation, dict) or observation.get('reviewed') is not True:
        return None
    comparison = observation.get('source_comparison')
    if not isinstance(comparison, dict) or comparison.get('status') != 'reviewed_match_estimated_time':
        return None
    return _paired_fade_measurement(observation, selected_matches)


def confirmed_observation_context(observation, selected_matches):
    """Return an example-safe copy without modifying the stored original."""
    if not isinstance(observation, dict):
        return observation
    selected_matches = selected_matches if isinstance(selected_matches, list) else []
    result = dict(observation)
    comparison = observation.get('source_comparison')
    # Saved/exported examples are checked again: an old "reviewed" label is
    # not itself proof that its particular speech match is still approved.
    if observation.get('kind') == 'transition' and observation.get('basis') == 'paired_fade_samples':
        if _paired_fade_measurement(observation, selected_matches):
            result['source_comparison'] = {**comparison, 'status':'reviewed_match_estimated_time',
                'limitation':'검토한 대사 시각에 대응하는 원본 프레임과 비교했습니다. 전환 길이는 밝기 변화를 측정한 두 완성본 프레임 사이의 시간입니다.'}
        else:
            result['source_comparison'] = {'status':'unreviewed_match',
                'limitation':'선택한 대사 대응으로 저장한 프레임 표본을 확인할 수 없어 이 전환을 적용하지 않습니다.'}
            result['parameters'] = {}
    elif (isinstance(comparison, dict) and
            (comparison.get('status') in ('draft','reviewed_match_estimated_time') or
             any(key in comparison for key in ('source_time_sec','match')))):
        time=comparison.get('output_time_sec')
        span=_verified_source_span(comparison.get('match'),selected_matches,time,time)
        if span is not None and _same_time(comparison.get('source_time_sec'),span[0]):
            result['source_comparison'] = {**comparison, 'status':'reviewed_match_estimated_time',
                'limitation':'확인한 대사 구간에서 추정한 화면 시각입니다. 정확한 프레임 대응은 확인되지 않았습니다.'}
        else:
            result['source_comparison'] = {'status':'unreviewed_match',
                'limitation':'선택한 대사 대응과 원본 화면 시각의 유일한 연결을 확인하지 못했습니다.'}
    parameters = result.get('parameters')
    if observation.get('kind') == 'visual_alignment_candidate' and isinstance(parameters, dict):
        # Selecting a lead for later reference does not confirm the alignment.
        parameters = {**parameters, 'status':'unverified_candidate',
            'limitation':'흑백 단일 화면의 상대 유사도 후보입니다. 선택만으로 같은 장면, 정확한 대응 시각, 연속 구간이나 편집 의도가 확인되지 않습니다.'}
        result['parameters'] = parameters
    if observation.get('kind') == 'audio' and isinstance(parameters, dict):
        comparison = parameters.get('source_comparison')
        if (isinstance(comparison,dict) and
                (comparison.get('status') in ('draft','reviewed_match_estimated_time') or
                 comparison.get('alignment') == 'speech-derived draft, not verified' or
                 any(key in comparison for key in ('source_start_sec','source_end_sec',
                                                    'source_ranked_labels','source_rms_dbfs','match')))):
            match = comparison.get('match')
            if not isinstance(match,dict):
                # Older stored observations did not retain the match identity.
                # Recover it only when the reviewed match uniquely reproduces
                # the original output window and estimated source boundaries.
                from .style_worker import aligned_audio_range
                start,end=observation.get('start_sec'),observation.get('end_sec')
                if type(start) in (int,float) and type(end) in (int,float):
                    aligned=aligned_audio_range([item for item in selected_matches if isinstance(item,dict)],
                                                start,end,include_match=True)
                    if aligned and list(aligned[0]) == [comparison.get('source_start_sec'),comparison.get('source_end_sec')]:
                        match=aligned[1]
            span=_verified_source_span(match,selected_matches,observation.get('start_sec'),observation.get('end_sec'))
            if (span is not None and _same_time(comparison.get('source_start_sec'),span[0])
                    and _same_time(comparison.get('source_end_sec'),span[1])):
                checked={**comparison,'status':'reviewed_match_estimated_time','match':match,
                    'limitation':'확인한 대사 대응에서 추정한 소리 비교입니다. 정확한 소리 동기와 음악·효과음 추가 여부는 확정되지 않았습니다.'}
            else:
                checked={'status':'unreviewed_match','editing_origin':'unknown',
                    'limitation':'선택한 대사 대응과 원본 소리 구간의 유일한 연결을 확인하지 못했습니다.'}
            parameters={**parameters,'source_comparison':checked}
            result['parameters']=parameters
    if observation.get('kind') != 'production_principle' or not isinstance(parameters, dict):
        return result
    if isinstance(parameters.get('supporting_observations'), list):
        parameters = {**parameters, 'supporting_observations':[
            confirmed_observation_context(item, selected_matches) for item in parameters['supporting_observations']]}
        result['parameters'] = parameters
    drafts = parameters.get('source_output_matches')
    if not isinstance(drafts, list):
        return result
    selected = [draft for draft in drafts if draft in selected_matches]
    result = {**result, 'parameters': {**parameters, 'source_output_matches': selected}}
    if len(selected) != len(drafts):
        old_limitations = parameters.get('limitations')
        limitations = list(old_limitations) if isinstance(old_limitations, list) else []
        note = '이 제작 의도 추정은 미확인 대사 대응 초안을 참고했습니다. 선택하지 않은 대응은 제외되어 원본과의 연결은 확정되지 않았습니다.'
        if note not in limitations:
            limitations.append(note)
        result['parameters']['limitations'] = limitations
    return result


def _reviewed_dialogue_reuse(matches):
    """Find separately approved appearances of the same word-timed source passage."""
    if not isinstance(matches, list):
        return []
    intervals = []
    seen_groups, duplicate_groups = set(), set()
    for index, match in enumerate(matches):
        if not isinstance(match, dict):
            continue
        group = match.get('alternative_group')
        if type(group) is int:
            if group in seen_groups:
                duplicate_groups.add(group)
            seen_groups.add(group)
        start, end = match.get('output_start_sec'), match.get('output_end_sec')
        if _finite_number(start) and _finite_number(end) and 0 <= start < end:
            intervals.append((start, end, index))

    intervals.sort()
    previous_end = 0
    passages = {}
    for position, (start, end, index) in enumerate(intervals):
        overlaps = start < previous_end or (position+1 < len(intervals) and intervals[position+1][0] < end)
        previous_end = max(previous_end, end)
        match = matches[index]
        group = match.get('alternative_group')
        if (overlaps or type(group) is not int or group < 0 or group in duplicate_groups
                or match.get('match_basis') != 'exact_word_sequence' or match.get('reviewed') is False):
            continue
        source, output = match.get('source_text'), match.get('output_text')
        if not isinstance(source,str) or not isinstance(output,str):
            continue
        phrase = re.sub(r'[^\w]', '', source).lower()
        if not phrase or phrase != re.sub(r'[^\w]', '', output).lower():
            continue
        # The ordinary frame mapping validates every pair, including ordering
        # and both bounds. The outer ranges must also match the observed words.
        words = match.get('word_alignment')
        if not words or matched_source_span(match, start, start) is None:
            continue
        if (words[0]['output_start_sec'] != start or words[-1]['output_end_sec'] != end
                or words[0]['source_start_sec'] != match['source_start_sec']
                or words[-1]['source_end_sec'] != match['source_end_sec']):
            continue
        source_words = tuple((w['source_start_sec'], w['source_end_sec']) for w in words)
        key = (phrase, source_words)
        if key not in passages:
            passages[key] = {'source_text':source, 'source_start_sec':source_words[0][0],
                             'source_end_sec':source_words[-1][1], 'output_occurrences':[]}
        passages[key]['output_occurrences'].append({'output_start_sec':start, 'output_end_sec':end})
    return [item for item in passages.values() if len(item['output_occurrences']) > 1]


def confirmed_example_context(example):
    """Apply the same protection to previously approved and imported examples."""
    if not isinstance(example, dict):
        return example
    result = dict(example)
    if result.get('alignment_scope') not in ('edit_timeline', 'partial_matches'):
        result['alignment_scope'] = 'unknown'
    result.pop('reviewed_dialogue_reuse', None)
    if result['alignment_scope'] != 'unknown' and result.get('human_reviewed') is not False:
        reuse = _reviewed_dialogue_reuse(result.get('reviewed_matches'))
        if reuse:
            result['reviewed_dialogue_reuse'] = reuse
    if result.get('repeated_sources'):
        result['repetition_limitation'] = ('원본 구간의 겹침을 계산한 결과입니다. 특히 부분 대사 대응에서는 '
            '인접 발화의 겹침이나 대응 오차일 수도 있어 실제 반복 편집으로 확정하지 않습니다.')
    # Speech matches cover only selected correspondences; an unmatched or
    # allegedly discarded segment there is not proof of an editor's cut.
    # Explicit CUT records can be used only for an actual edit timeline.
    if result.get('alignment_scope') != 'edit_timeline':
        result.pop('discarded_cuts', None)
    if isinstance(result.get('style_observations'), list):
        matches = result.get('reviewed_matches', [])
        result['style_observations'] = [confirmed_observation_context(item, matches)
                                        for item in result['style_observations']]
    return result
