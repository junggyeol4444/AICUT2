"""Video categories: the default edit's minimal rules and the groups learned editing styles belong to.

Categories form an open list kept in the database. It starts from the broad
built-in list below; the user can edit, add and remove categories in the app.
A project's category is either chosen by the user or estimated by the local
text model from evidence the analysis already produced (how much is speech,
which sound descriptions ranked first, what sampled frames showed, measured
activity). A choice always wins over the estimate.

The default edit stays a plain edit fit for upload. A category adds only
minimal rules: things whose violation would break a video of that kind (an
ASMR edit that cuts quiet passages, a recipe whose steps are reordered).
Staging such as zoom, effects or music is not part of them; that comes from
learned editing styles. The built-in rules are drafts written from common
editing practice, not values learned from videos.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from pathlib import Path

FALLBACK_ID = 'general'

BUILTIN_CATEGORIES = (
    {'category_id': 'general', 'name': '일반', 'description': '다른 카테고리에 맞지 않는 영상', 'rules': {}},
    {'category_id': 'game', 'name': '게임',
     'description': '게임 플레이 화면(게임 그래픽·HUD·메뉴)과 게임 소리. 플레이하는 사람의 말이 있어도 되고 없어도 됨',
     'rules': {'결정적 순간': '승패·처치·실수·발견 같은 결정적 순간을 중간에서 자르지 않고, 그 순간과 바로 뒤 반응을 함께 남긴다.'}},
    {'category_id': 'vlog', 'name': '브이로그',
     'description': '만드는 사람의 일상을 담은 실제 촬영 영상. 손에 든 카메라로 여러 장소를 오가는 경우가 많음',
     'rules': {'순서': '시간 순서를 바꾸지 않는다.'}},
    {'category_id': 'asmr', 'name': 'ASMR',
     'description': '가까이 듣도록 만든 작은 소리(속삭임·두드림·바스락·브러시·먹는 소리)가 내용. 말이 적거나 작고 화면 변화가 적음',
     'rules': {'조용한 구간': '조용한 구간과 작은 소리를 빈 구간으로 보고 자르지 않고, 소리가 이어지는 도중에 자르지 않는다.'}},
    {'category_id': 'mukbang', 'name': '먹방', 'description': '음식을 먹는 모습이 중심. 음식 클로즈업, 먹는 소리, 음식 이야기',
     'rules': {}},
    {'category_id': 'cooking', 'name': '요리',
     'description': '재료 준비·자르기·조리·담기를 단계별로 보여 줌. 설명이 붙는 경우가 많음',
     'rules': {'조리 순서': '조리 순서를 바꾸지 않고, 재료·양·시간을 알려 주는 단계를 빼지 않는다.'}},
    {'category_id': 'review', 'name': '리뷰·언박싱', 'description': '제품이나 서비스를 보여 주고 평가함. 개봉, 기능, 사용, 결론',
     'rules': {'평가': '제품을 보여 주며 설명하는 장면과 평가(결론)를 빼지 않는다.'}},
    {'category_id': 'tutorial', 'name': '강의·튜토리얼',
     'description': '무언가를 하는 법을 가르침. 강의, 화면 녹화, 슬라이드, 코드, 단계별 설명',
     'rules': {'설명 순서': '설명 순서를 바꾸거나 단계를 건너뛰지 않고, 화면의 글자·자료를 설명하는 도중에 자르지 않는다.'}},
    {'category_id': 'talk', 'name': '토크·인터뷰',
     'description': '사람들이 말하는 것이 중심. 토크, 팟캐스트, 인터뷰, 토론, 잡담 방송',
     'rules': {'대화': '질문과 그 대답, 말과 바로 뒤 반응을 떼어 놓지 않는다.'}},
    {'category_id': 'music', 'name': '음악·노래', 'description': '노래하거나 연주함. 커버, 공연, 연습',
     'rules': {'곡': '노래·연주를 곡 도중에서 자르지 않는다.'}},
    {'category_id': 'dance', 'name': '댄스', 'description': '춤이 중심. 안무, 커버 댄스, 연습',
     'rules': {'안무': '춤을 동작 도중에서 자르지 않는다.'}},
    {'category_id': 'sports', 'name': '스포츠', 'description': '실제 스포츠 경기·플레이·훈련 장면',
     'rules': {'경기 장면': '득점·결정적 플레이를 시작부터 결과까지 이어서 남긴다.'}},
    {'category_id': 'travel', 'name': '여행', 'description': '여행지 구경, 풍경, 명소, 여행지 사이 이동',
     'rules': {'순서': '다닌 순서를 바꾸지 않는다.'}},
    {'category_id': 'beauty', 'name': '뷰티·패션', 'description': '화장, 피부 관리, 머리 손질, 옷·코디',
     'rules': {'단계': '화장·손질 단계의 순서를 바꾸거나 단계를 빼지 않는다.'}},
    {'category_id': 'fitness', 'name': '운동', 'description': '운동 따라 하기, 운동법 설명, 훈련 루틴',
     'rules': {'동작': '동작 시범과 자세·횟수 설명을 빼거나 순서를 바꾸지 않는다.'}},
    {'category_id': 'entertainment', 'name': '예능·상황극',
     'description': '웃음이나 재미가 목적. 콩트, 상황극, 도전, 몰래카메라, 리액션',
     'rules': {'웃음': '설정(앞 상황)과 웃음 포인트(결과)를 떼어 놓지 않는다.'}},
    {'category_id': 'news', 'name': '뉴스·정보', 'description': '사실·사건·이슈를 설명하는 정보 영상, 다큐',
     'rules': {'맥락': '사실 설명의 앞뒤를 잘라 뜻이 바뀌지 않게 한다.'}},
    {'category_id': 'animals', 'name': '동물·반려동물', 'description': '동물이나 반려동물이 주인공', 'rules': {}},
)

MAX_NAME = 40
MAX_DESCRIPTION = 300
MAX_RULES = 8
MAX_RULE_NAME = 30
MAX_RULE_TEXT = 300
_ID = re.compile(r'^[a-z][a-z0-9_-]{0,63}$')

ESTIMATE_INSTRUCTION = '''Classify which category this source video belongs to, for choosing the default editing rules.
Each category has an id, a name and a description, written in Korean by the app or the user. Choose the
category_id whose name and description fit the evidence best.
The evidence lists measurements and model observations; they are not the source itself. Sound descriptions
are similarity rankings, not detections. Do not guess beyond the evidence: choose "general" when unsure or
when no category fits.
Answer category_id, confidence (your own 0-1 estimate, not a measured score) and reasons in Korean that
cite the evidence used.'''


class ContentTypeError(ValueError):
    pass


def builtin_categories():
    return [{**item, 'rules': dict(item['rules']), 'builtin': True} for item in BUILTIN_CATEGORIES]


def new_category_id():
    return 'c-' + uuid.uuid4().hex[:12]


def requested_category(value):
    """A user's choice: a category id, or 'auto'/None for an estimate."""
    if value in (None, '', 'auto'):
        return None
    if not isinstance(value, str) or not _ID.match(value):
        raise ContentTypeError('영상 카테고리를 다시 고르세요.')
    return value


def validate_category(value):
    """Name (required), description and minimal rules a user typed for a category."""
    if not isinstance(value, dict):
        raise ContentTypeError('카테고리 설정이 올바르지 않습니다.')
    name = ' '.join(str(value.get('name') or '').split())
    if not name:
        raise ContentTypeError('카테고리 이름을 입력하세요.')
    if len(name) > MAX_NAME:
        raise ContentTypeError(f'카테고리 이름은 {MAX_NAME}자 이하로 입력하세요.')
    description = str(value.get('description') or '').strip()
    if len(description) > MAX_DESCRIPTION:
        raise ContentTypeError(f'카테고리 설명은 {MAX_DESCRIPTION}자 이하로 입력하세요.')
    rules = value.get('rules') or {}
    if not isinstance(rules, dict):
        raise ContentTypeError('기본 규칙은 항목별 설명으로 입력하세요.')
    checked = {}
    for key, text in rules.items():
        key, text = ' '.join(str(key).split()), str(text if text is not None else '').strip()
        if not key and not text:
            continue
        if not key or not text:
            raise ContentTypeError('기본 규칙은 "항목: 내용" 형태로 입력하세요.')
        if len(key) > MAX_RULE_NAME or len(text) > MAX_RULE_TEXT:
            raise ContentTypeError(f'규칙 항목은 {MAX_RULE_NAME}자, 내용은 {MAX_RULE_TEXT}자 이하로 입력하세요.')
        checked[key] = text
    if len(checked) > MAX_RULES:
        raise ContentTypeError(f'기본 규칙은 {MAX_RULES}개 이하로 입력하세요.')
    return {'name': name, 'description': description, 'rules': checked}


def same_name(first, second):
    return ' '.join(str(first or '').split()).casefold() == ' '.join(str(second or '').split()).casefold()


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


def _categories(data):
    """Categories the request offers; requests from before the list existed use the built-in list."""
    items = data.get('content_categories')
    if not isinstance(items, list) or not items:
        items = builtin_categories()
    checked = [item for item in items if isinstance(item, dict) and isinstance(item.get('category_id'), str)
               and isinstance(item.get('name'), str)]
    if not any(item['category_id'] == FALLBACK_ID for item in checked):
        checked.append(dict(BUILTIN_CATEGORIES[0]))
    return checked


def _result(category, source, **extra):
    return {'kind': category['category_id'], 'label': category['name'], 'source': source,
            'rules': dict(category.get('rules') or {}), **extra}


def resolve(data, model, chat, *, checkpoint=None):
    """The category for this run: the user's choice, else the model's estimate, else 'general'.

    Callers that do not ask for a category (no ``content_type`` key: older requests, editor
    adapters) keep the previous behaviour: no category, without a model call.
    """
    if 'content_type' not in data:
        return None
    categories = _categories(data)
    by_id = {item['category_id']: item for item in categories}
    chosen = requested_category(data.get('content_type'))
    if chosen:
        if chosen not in by_id:
            raise ContentTypeError('고른 영상 카테고리를 찾을 수 없습니다. 카테고리를 다시 고르세요.')
        return _result(by_id[chosen], 'user')
    summary = evidence(data)
    if not model or not has_evidence(summary):
        return _result(by_id[FALLBACK_ID], 'fallback',
                       reasons=['카테고리를 판단할 분석 근거나 모델이 없어 일반으로 편집합니다.'])
    offered = [{'category_id': item['category_id'], 'name': item['name'],
                'description': str(item.get('description') or '')} for item in categories]
    schema = {'type': 'object', 'properties': {
        'category_id': {'type': 'string', 'enum': [item['category_id'] for item in offered]},
        'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1},
        'reasons': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 5}},
        'required': ['category_id', 'confidence', 'reasons']}
    signature = hashlib.sha256(json.dumps(['content-type-v2', model, ESTIMATE_INSTRUCTION, offered, summary],
                                          sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    answer = None
    if checkpoint and Path(checkpoint).is_file():
        try:
            saved = json.loads(Path(checkpoint).read_text(encoding='utf-8'))
            answer = saved.get('answer') if saved.get('signature') == signature else None
        except (OSError, ValueError):
            answer = None
    if answer is None:
        answer = chat(model, ESTIMATE_INSTRUCTION, {'categories': offered, 'evidence': summary}, schema,
                      context_tokens=8192)
        if checkpoint:
            Path(checkpoint).write_text(json.dumps({'signature': signature, 'answer': answer}, ensure_ascii=False),
                                        encoding='utf-8')
    picked = answer.get('category_id') if isinstance(answer, dict) else None
    if picked not in by_id:
        return _result(by_id[FALLBACK_ID], 'fallback', reasons=['모델이 카테고리를 고르지 못해 일반으로 편집합니다.'])
    confidence = answer.get('confidence')
    reasons = [str(item)[:300] for item in answer.get('reasons') or [] if str(item).strip()][:5]
    return _result(by_id[picked], 'ai',
                   confidence=round(float(confidence), 3) if type(confidence) in (int, float) else None,
                   reasons=reasons)


def style_for(style, content):
    """The editing style to plan with: a learned style keeps its own rules over the category's minimal rules."""
    minimal = dict((content or {}).get('rules') or {})
    if style:
        rules = {**minimal, **(style.get('rules') or {})}
        return {**style, 'rules': rules} if rules != (style.get('rules') or {}) else style
    if not minimal:
        return None
    return {'name': f"기본 편집 · {content['label']}", 'category': content['label'], 'rules': minimal,
            'builtin_default': content['kind']}
