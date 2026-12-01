"""Select approved reference caption observations with the configured local model."""
from __future__ import annotations

from .learned_subtitle_style import (
    LearnedSubtitleError, SUBTITLE_SELECTION_INSTRUCTION, subtitle_selection_request,
    subtitle_style_plan, validate_subtitle_choices,
)
from .local_ai import ModelInputTooLarge, chat


def _exceeded_limit(error):
    return isinstance(error, ModelInputTooLarge) or (
        isinstance(error, ValueError) and '모델 응답이 길이 한도에서 잘렸습니다' in str(error))


def select_subtitle_observations(model, catalog, phrases, default_style, width, height, *, check_cancel=None):
    """Keep valid decisions from other batches if a local comparison fails.

    Split only on a reported input/output limit. When even a single phrase
    exceeds the limit, compare reference groups and ask the model to choose
    between their finalists. Never select an arbitrary group winner on error.
    """
    choices = []
    failures = {}
    notes = set()
    connection_error = None

    def compare(observations, batch):
        nonlocal connection_error
        if check_cancel:
            check_cancel()
        if connection_error is not None:
            return None, connection_error
        payload, schema = subtitle_selection_request(observations, batch)
        try:
            result = chat(model, SUBTITLE_SELECTION_INSTRUCTION, payload, schema=schema)
            if not isinstance(result, dict) or set(result) != {'choices'}:
                raise LearnedSubtitleError('자막 관찰 선택 응답의 형식이 올바르지 않습니다.')
            ids = [row['phrase_id'] for row in batch]
            return validate_subtitle_choices(observations, ids, result['choices']), None
        except Exception as error:
            if isinstance(error, OSError):
                connection_error = error
            return None, error

    def compare_groups(observations, phrase, original_error):
        if len(observations) < 2 or not _exceeded_limit(original_error):
            return None, original_error
        notes.add('한 구절의 관찰 예시를 나누어 비교했습니다.')
        middle = len(observations) // 2
        winners = []
        for group in (observations[:middle], observations[middle:]):
            result, error = compare(group, [phrase])
            if error is not None:
                result, error = compare_groups(group, phrase, error)
                if error is not None:
                    return None, error
            if result[0]['observation_id'] is not None:
                winners.append(result[0])
        if not winners:
            return [{'phrase_id': phrase['phrase_id'], 'observation_id': None,
                     'reason': '분할 비교한 모든 예시에서 이 구절에 맞는 자막 관찰을 찾지 못했습니다.'}], None
        if len(winners) == 1:
            return winners, None
        finalists = {winner['observation_id'] for winner in winners}
        if len(finalists) == len(observations):
            # This exact comparison already exceeded the model limit.
            return None, original_error
        return compare([row for row in observations if row['id'] in finalists], [phrase])

    def keep_default(batch, reason, *, failed):
        for phrase in batch:
            identity = phrase['phrase_id']
            choices.append({'phrase_id': identity, 'observation_id': None, 'reason': reason})
            if failed:
                failures[identity] = reason

    def choose_batch(batch):
        result, error = compare(catalog, batch)
        if error is not None and _exceeded_limit(error):
            if len(batch) > 1:
                notes.add('한 번에 처리할 수 있는 모델 한도에 따라 자막 구절을 나누어 비교했습니다.')
                middle = len(batch) // 2
                choose_batch(batch[:middle])
                choose_batch(batch[middle:])
                return
            result, error = compare_groups(catalog, batch[0], error)
        if error is not None:
            detail = str(error).strip() or type(error).__name__
            keep_default(batch, '학습 자막을 선택하지 못해 기본 설정을 사용합니다. ' + detail, failed=True)
        else:
            choices.extend(result)

    if check_cancel:
        check_cancel()
    phrase_ids = [row['phrase_id'] for row in phrases]
    if not phrases:
        status = 'no_phrases'
    elif not catalog:
        keep_default(phrases, '적용할 확인된 자막 관찰이 없습니다.', failed=False)
        status = 'no_observations'
    elif not isinstance(model, str) or not model.strip():
        keep_default(phrases, '이 프로젝트에 자막 표현을 선택할 로컬 내용 분석 모델이 설정되지 않았습니다.', failed=True)
        status = 'fallback'
    else:
        choose_batch(phrases)
        status = 'model_review_required'
        if failures:
            status = 'fallback' if len(failures) == len(phrases) else 'partial_fallback'
    if check_cancel:
        check_cancel()
    plan = subtitle_style_plan(catalog, phrase_ids, choices, default_style, width, height)
    plan.update(decision_status=status, fallback_phrase_count=len(failures))
    if notes:
        plan['comparison_note'] = ' '.join(sorted(notes))
    if failures:
        plan['selection_error'] = ' '.join(dict.fromkeys(failures.values()))
    return plan
