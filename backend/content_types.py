"""Kinds of video the default edit distinguishes: game, vlog, ASMR, general.

The kind is either chosen by the user or estimated by the local text model from
evidence the analysis already produced (how much is speech, which sound
descriptions ranked first, what sampled frames showed, measured activity). The
user can correct it; a correction always wins over the estimate.

Each kind has default editing rules used when no learned editing style is
selected (or to fill rules a learned style does not set). These rules are fixed
presets written from common editing practice, not values learned from videos.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

KINDS = ('game', 'vlog', 'asmr', 'general')
LABELS = {'game': '게임', 'vlog': '브이로그', 'asmr': 'ASMR', 'general': '일반'}
# Editing-style categories offered first in the app; a learned style in one of
# these categories is suggested for videos of that kind.
CATEGORY_KIND = {label: kind for kind, label in LABELS.items()}

DEFAULT_RULES = {
    'game': {
        '살릴 장면': '게임 진행의 결정적 순간(승리·패배·처치·실수·발견·보스 등)과 바로 뒤의 반응·말을 한 덩어리로 남긴다.',
        '줄일 장면': '로딩·메뉴·대기·반복 이동처럼 화면과 소리에 변화가 적은 구간은 줄이거나 뺀다. 측정된 화면 변화·소리 크기 '
                  '단서는 살펴볼 시각일 뿐 사건의 증거가 아니다.',
        '소리': '게임 소리와 효과음이 사건을 알려 주므로 그 순간이 잘리지 않게 앞뒤 여유를 둔다.',
        '연출': '확대는 결정적 순간에만 짧게 쓴다.',
    },
    'vlog': {
        '흐름': '시간 순서를 지키고, 장소나 상황이 바뀌는 곳은 그곳을 알 수 있는 첫 장면을 남긴다.',
        '템포': '말 사이의 긴 멈춤·반복·실수는 잘라 템포를 유지한다(점프 컷 허용).',
        '연결 장면': '이동·풍경 장면은 짧은 연결 장면으로 쓴다.',
        '전환': '장소가 바뀌는 곳에는 부드러운 전환을 써도 된다.',
    },
    'asmr': {
        '컷': '컷을 최소로 하고 소리가 이어지는 긴 구간을 유지한다. 소리 도중에 자르지 않는다.',
        '조용한 구간': '조용한 구간도 내용이므로 소리가 작다는 이유로 자르지 않는다.',
        '연출': '효과음·배경음악·확대·흑백 같은 연출을 넣지 않는다.',
        '전환': '잘라야 하면 소리가 끊기지 않게 부드럽게 잇는다.',
    },
    'general': {},
}

ESTIMATE_INSTRUCTION = '''Classify what kind of video this source is, for choosing default editing rules.
Kinds: game = mostly gameplay screens (game graphics, HUD) with game sound, with or without a streamer
talking; vlog = real-world footage of daily life, travel or places, often a handheld camera moving between
locations; asmr = the content is quiet sounds (whispering, tapping, crinkling, eating sounds) meant to be
listened to closely, little or soft speech and little picture change; general = anything else (talk, review,
lecture, music...) or when the evidence is not enough.
The evidence lists measurements and model observations; they are not the source itself. Sound descriptions
are similarity rankings, not detections. Do not guess beyond the evidence: choose general when unsure.
Answer content_type, confidence (your own 0-1 estimate, not a measured score) and reasons in Korean that
cite the evidence used.'''

ESTIMATE_SCHEMA = {
    'type': 'object',
    'properties': {
        'content_type': {'type': 'string', 'enum': list(KINDS)},
        'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1},
        'reasons': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 5},
    },
    'required': ['content_type', 'confidence', 'reasons'],
}


class ContentTypeError(ValueError):
    pass


def requested_kind(value):
    """A user's choice: one of KINDS, or 'auto'/None for an estimate."""
    if value in (None, '', 'auto'):
        return None
    if value not in KINDS:
        raise ContentTypeError('영상 종류는 자동·게임·브이로그·ASMR·일반 중에서 고르세요.')
    return value


def evidence(data):
    """Compact, model-readable summary of what the analysis measured and observed."""
    project = data.get('project') or {}
    duration = float(project.get('duration_sec') or (data.get('media') or {}).get('duration_sec') or 0)
    rows = [row for row in data.get('transcript') or [] if isinstance(row, dict)]
    speech = sum(max(0.0, float(row.get('end_sec', 0)) - float(row.get('start_sec', 0))) for row in rows)
    first_places = Counter()
    for item in data.get('observations') or []:
        if not isinstance(item, dict) or item.get('kind') != 'AUDIO_TEXT_SIMILARITY':
            continue
        ranked = (item.get('payload') or {}).get('ranked_descriptions') or []
        if ranked and isinstance(ranked[0], dict) and ranked[0].get('description'):
            first_places[ranked[0]['description']] += 1
    sound_windows = sum(first_places.values())
    frames = [item for item in data.get('observations') or [] if isinstance(item, dict)
              and item.get('modality') == 'VISION' and isinstance((item.get('payload') or {}).get('visible'), str)]
    frames.sort(key=lambda item: item.get('start_sec', 0))
    step = max(1, len(frames) // 12)
    picked = frames[::step][:12]
    leads = [item for item in data.get('activity_leads') or [] if isinstance(item, dict)]
    lead_kinds = Counter(item.get('kind') for item in leads)
    return {
        'duration_sec': round(duration, 1),
        'speech': {'segments': len(rows), 'speech_ratio': round(speech / duration, 3) if duration else None,
                   'sample_lines': [str(row.get('text', ''))[:60] for row in rows[:: max(1, len(rows) // 6)][:6]]},
        'sound_first_places': [{'description': name, 'share': round(count / sound_windows, 3)}
                               for name, count in first_places.most_common(6)] if sound_windows else [],
        'sampled_frames': [{'time_sec': round(float(item.get('start_sec', 0)), 1),
                            'visible': item['payload']['visible'][:160]} for item in picked],
        'measured_activity': ({'leads': len(leads), 'per_minute': round(len(leads) / (duration / 60), 2) if duration else None,
                               'kinds': dict(lead_kinds)} if leads else None),
    }


def has_evidence(summary):
    return bool(summary['speech']['segments'] or summary['sound_first_places'] or summary['sampled_frames']
                or summary['measured_activity'])


def resolve(data, model, chat, *, checkpoint=None):
    """The kind for this run: the user's choice, else the model's estimate, else 'general'.

    Callers that do not ask for a kind (no ``content_type`` key: older requests, editor
    adapters) keep the previous behaviour: general, without a model call.
    """
    if 'content_type' not in data:
        return None
    chosen = requested_kind(data.get('content_type'))
    if chosen:
        return {'kind': chosen, 'label': LABELS[chosen], 'source': 'user'}
    summary = evidence(data)
    if not model or not has_evidence(summary):
        return {'kind': 'general', 'label': LABELS['general'], 'source': 'fallback',
                'reasons': ['영상 종류를 판단할 분석 근거나 모델이 없어 일반으로 편집합니다.']}
    signature = hashlib.sha256(json.dumps(['content-type-v1', model, ESTIMATE_INSTRUCTION, summary],
                                          sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    answer = None
    if checkpoint and Path(checkpoint).is_file():
        try:
            saved = json.loads(Path(checkpoint).read_text(encoding='utf-8'))
            answer = saved.get('answer') if saved.get('signature') == signature else None
        except (OSError, ValueError):
            answer = None
    if answer is None:
        answer = chat(model, ESTIMATE_INSTRUCTION, {'evidence': summary}, ESTIMATE_SCHEMA, context_tokens=8192)
        if checkpoint:
            Path(checkpoint).write_text(json.dumps({'signature': signature, 'answer': answer}, ensure_ascii=False),
                                        encoding='utf-8')
    kind = answer.get('content_type') if isinstance(answer, dict) else None
    if kind not in KINDS:
        return {'kind': 'general', 'label': LABELS['general'], 'source': 'fallback',
                'reasons': ['모델이 영상 종류를 고르지 못해 일반으로 편집합니다.']}
    confidence = answer.get('confidence')
    reasons = [str(item)[:300] for item in answer.get('reasons') or [] if str(item).strip()][:5]
    return {'kind': kind, 'label': LABELS[kind], 'source': 'ai',
            'confidence': round(float(confidence), 3) if type(confidence) in (int, float) else None,
            'reasons': reasons}


def style_for(style, content):
    """The editing style to plan with: a learned style keeps its own rules over the kind's defaults."""
    kind = (content or {}).get('kind') or 'general'
    defaults = DEFAULT_RULES.get(kind, {})
    if style:
        rules = {**defaults, **(style.get('rules') or {})}
        return {**style, 'rules': rules} if rules != (style.get('rules') or {}) else style
    if not defaults:
        return None
    return {'name': f'기본 편집 · {LABELS[kind]}', 'category': LABELS[kind], 'rules': dict(defaults),
            'builtin_default': kind}
