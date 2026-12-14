"""Use what was measured in finished videos (``style['reference_learning']``) when that style edits.

Each entry holds the summaries one measured video gave (backend/reference_style.py). For the
edit, every value is the median over the style's videos. They fill only what the user did not
set: the user's own rules, subtitle settings and effect settings always win.

- Rules for the planners (text): cut tempo, pauses between words, jump/punch-in cuts,
  transitions, how captions are written and emphasized, where sound effects go.
- Subtitle look when the style has none: position, size, fill and outline/box colors and
  thickness, characters per caption. The font is not measurable; the app's default is used.
- Effect settings when the style has none: punch-in zoom ratio, a dissolve or dip-to-black
  transition with the measured length, and the emphasis color.
- Sound effects stay the user's own files; when the videos put many effects on cuts, the effect
  planner is also offered each cut's start as a place for one.
- Pauses: long silent pauses in kept speech are shortened to the measured length
  (backend/pause_tightening.py), unless the user wrote their own cut-tempo rule.
- Cut tempo: when the edit still cuts to other content less often than the videos did, jump cuts
  are added at pauses between transcript rows (backend/pause_tightening.py), under the same rule.
"""
from __future__ import annotations

import statistics
from collections import Counter

# Hangul fill height divided by the ASS font size, measured with libass and Noto Sans CJK KR
# (0.57-0.64 over seven caption styles, 2026-12-02). Other fonts differ; the user can adjust.
GLYPH_PER_FONT_SIZE = 0.62
DEFAULT_FONT = 'Malgun Gothic'
REFERENCE_HEIGHT, REFERENCE_WIDTH = 1080, 1920
MIN_USE_PER_MINUTE = 0.2       # a cut kind or transition used less often than this is not carried over
# Cut kinds that move to other content (backend/reference_style.py): punch-ins/outs and flashes keep it.
CONTENT_CUT_KINDS = ('hard', 'jump', 'dissolve', 'fade_black', 'fade_white')
EFFECTS_AT_CUT_SHARE = 0.15    # offer cut starts as sound-effect places when at least this share sat on cuts
TEMPO_RULE = '학습한 컷 템포'
SCREEN_RULE = '학습한 화면 자막'
MAX_SCREEN_CHARACTERS = 20


def _median(values, digits=3):
    values = [value for value in values if isinstance(value, (int, float))]
    return round(float(statistics.median(values)), digits) if values else None


def _mode(values):
    values = [value for value in values if value]
    return Counter(values).most_common(1)[0][0] if values else None


def _get(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def entries(style):
    return [entry for entry in ((style or {}).get('reference_learning') or [])
            if isinstance(entry, dict) and isinstance(entry.get('parts'), dict)]


def _group_profile(items, key):
    """Medians over the videos of one caption group (what was said, or other on-screen text)."""
    found = [(entry['parts']['captions'][key], entry.get('video') or {}) for entry in items
             if isinstance(entry['parts'].get('captions'), dict) and entry['parts']['captions'].get(key)]
    groups = [group for group, _ in found]
    outlines = [_get(group, 'look', 'outline_px') / (video.get('read_height') or video.get('height'))
                for group, video in found if isinstance(_get(group, 'look', 'outline_px'), (int, float))
                and (video.get('read_height') or video.get('height'))]
    return {
        'videos': len(groups),
        'band': _mode(group.get('band') for group in groups),
        'center_x': _median(group.get('center_x') for group in groups),
        'bottom_margin': _median(group.get('bottom_margin') for group in groups),
        'top': _median(group.get('top') for group in groups),
        'glyph_height_ratio': _median((group.get('glyph_height_ratio') for group in groups), 5),
        'characters': _median(_get(group, 'characters', 'median') for group in groups),
        'characters_p90': _median(_get(group, 'characters', 'p90') for group in groups),
        'duration_sec': _median(_get(group, 'duration_sec', 'median') for group in groups),
        'kind': _mode(_get(group, 'look', 'kind') for group in groups),
        'fill_color': _mode(_get(group, 'look', 'fill_color') for group in groups),
        'outline_color': _mode(_get(group, 'look', 'outline_color') for group in groups),
        'box_color': _mode(_get(group, 'look', 'box_color') for group in groups),
        'outline_ratio': _median(outlines, 6),
        'entrance': learned_entrance([group.get('entrance') for group in groups]),
        # The font the user confirmed among the measured candidates (the latest video's choice).
        'font_name': next((((entry.get('confirmed_fonts') or {}).get(key) or {}).get('font_name')
                           for entry in reversed(items) if ((entry.get('confirmed_fonts') or {}).get(key) or {}).get('font_name')),
                          None),
    }


def learned_profile(style):
    """Medians over the measured videos, per part; None when the style has no measured video."""
    items = entries(style)
    if not items:
        return None
    parts = [entry['parts'] for entry in items]
    profile = {'videos': len(items)}
    cuts = [part['cuts'] for part in parts if part.get('cuts')]
    if cuts:
        kinds = {kind for cut in cuts for kind in (cut.get('per_minute') or {})}
        gradual = [cut.get('gradual_sec') or {} for cut in cuts]
        profile['cuts'] = {
            'videos': len(cuts),
            'cuts_per_minute': _median(cut.get('cuts_per_minute') for cut in cuts),
            'shot_sec': _median(_get(cut, 'shot_length_sec', 'median') for cut in cuts),
            'short_shot_sec': _median(_get(cut, 'shot_length_sec', 'p10') for cut in cuts),
            'per_minute': {kind: _median((cut.get('per_minute') or {}).get(kind, 0) for cut in cuts) for kind in kinds},
            'punch_in_zoom': _median(_get(cut, 'punch_in_zoom', 'median') for cut in cuts),
            'gradual_sec': {kind: _median(item.get(kind) for item in gradual) for kind in {k for g in gradual for k in g}},
        }
    speech = [part['speech'] for part in parts if part.get('speech')]
    if speech:
        profile['speech'] = {'pause_sec': _median(_get(item, 'pause_sec', 'median') for item in speech),
                             'pause_p90_sec': _median(_get(item, 'pause_sec', 'p90') for item in speech),
                             'long_pause_share': _median(item.get('long_pause_share') for item in speech),
                             'cuts_inside_words_share': _median(item.get('cuts_inside_words_share') for item in speech)}
    captions = [part['captions'] for part in parts if part.get('captions')]
    said = [caption['speech_captions'] for caption in captions if caption.get('speech_captions')]
    if said:
        emphasis_colors = Counter()
        for group in said:
            emphasis_colors.update(_get(group, 'emphasis', 'colors') or {})
        profile['speech_captions'] = {
            **_group_profile(items, 'speech_captions'),
            'start_after_speech_sec': _median(_get(group, 'start_after_speech_sec', 'median') for group in said),
            'emphasis_share': _median(_get(group, 'emphasis', 'share') for group in said),
            'emphasis_color': emphasis_colors.most_common(1)[0][0] if emphasis_colors else None,
            'emphasis_examples': [word for group in said for word in (_get(group, 'emphasis', 'examples') or [])][:8],
        }
    other = [caption['other_captions'] for caption in captions if caption.get('other_captions')]
    if other:
        profile['other_captions'] = {**_group_profile(items, 'other_captions'),
                                     'per_minute': _median(group.get('per_minute') for group in other),
                                     'examples': [text for group in other for text in (group.get('examples') or [])][:12]}
    effects = [part['sound_effects'] for part in parts if part.get('sound_effects')]
    if effects:
        kinds = Counter()
        for item in effects:
            kinds.update(item.get('kinds') or {})
        profile['sound_effects'] = {'per_minute': _median(item.get('per_minute') for item in effects),
                                    'at_cut_share': _median(item.get('at_cut_share') for item in effects),
                                    'at_caption_share': _median(item.get('at_caption_share') for item in effects),
                                    'during_speech_share': _median(item.get('during_speech_share') for item in effects),
                                    'kinds': [kind for kind, _ in kinds.most_common(4)]}
    return profile


def learned_entrance(summaries):
    """The caption entrance most measured videos used (backend/reference_style.py), with medians over
    those videos; None when no video showed one way for at least half of its measured captions."""
    found = [item for item in summaries if isinstance(item, dict) and item.get('kind') and (item.get('share') or 0) >= 0.5]
    kind = _mode(item['kind'] for item in found)
    if not kind:
        return None
    same = [item for item in found if item['kind'] == kind]
    result = {'kind': kind, 'videos': len(same), 'measured': sum(item.get('measured') or 0 for item in same)}
    for key in ('duration_sec', 'start_scale', 'shift_frame_ratio', 'start_alpha', 'chars_per_sec', 'start_degrees',
                'shake_frame_ratio', 'shake_hz'):
        value = _median(item.get(key) for item in same)
        if value is not None:
            result[key] = value
    return result


ENTRANCE_LABELS = {'none': '효과 없이 바로', 'pop': '작게 시작해 커지며(팝)', 'slide_up': '아래에서 올라오며',
                   'slide_down': '위에서 내려오며', 'rotate': '기울어진 채 나와 바로 서며(회전)',
                   'pop_rotate': '작고 기울어진 채 커지며 바로 서며(팝+회전)',
                   'shake': '좌우로 흔들리다 멈추며(흔들림)', 'shake_vertical': '위아래로 흔들리다 멈추며(흔들림)',
                   'fade': '흐리게 시작해 또렷해지며(페이드)',
                   'typing': '한 글자씩 나타나며(타자)', 'other': '그 밖의 방식으로'}
ENTRANCES_MADE = ('pop', 'slide_up', 'slide_down', 'rotate', 'pop_rotate', 'shake', 'shake_vertical', 'fade', 'typing',
                  'none')
TYPING_CPS_RANGE = (3.0, 40.0)
SHAKE_HZ_RANGE = (1.0, 15.0)     # a shake measured at 30 frames a second shows at most 15 swings a second


def entrance_style(entrance, position):
    """Subtitle settings (backend/subtitles.py AssStyle) that reproduce a learned entrance, or {}.

    ``position`` is the caption's anchor point (x, y) in the 1080p reference, needed for a slide, a
    turn and a shake. The renderer has pop, slide up or down, turn, turn while growing, shake (sideways or
    up and down), fade-in and typing; another way is not reproduced. Typing needs its measured speed
    (letters per second), a turn its starting angle (and its starting size when it also grows) and a
    shake its size and speed."""
    if not entrance or entrance.get('kind') not in ENTRANCES_MADE or entrance['kind'] == 'none':
        return {}
    if entrance['kind'] == 'typing':
        speed = entrance.get('chars_per_sec')
        if type(speed) not in (int, float) or speed <= 0:
            return {}
        return {'animation': 'typing', 'typing_cps': round(min(TYPING_CPS_RANGE[1], max(TYPING_CPS_RANGE[0], speed)), 1)}
    milliseconds = int(round(min(1.5, max(0.05, float(entrance.get('duration_sec') or 0.2))) * 1000))
    if entrance['kind'] == 'pop':
        scale = float(entrance.get('start_scale') or 0.5)
        return {'animation': 'pop', 'animation_ms': milliseconds,
                'pop_scale_percent': round(min(95.0, max(30.0, scale * 100)), 1)}
    if entrance['kind'] in ('slide_up', 'slide_down'):
        distance = float(entrance.get('shift_frame_ratio') or 0.03) * REFERENCE_HEIGHT
        return {'animation': entrance['kind'], 'animation_ms': milliseconds,
                'slide_px': round(min(300.0, max(4.0, distance)), 1), 'position_x': position[0], 'position_y': position[1]}
    if entrance['kind'] == 'rotate':
        angle = entrance.get('start_degrees')
        if type(angle) not in (int, float) or abs(angle) < 1:
            return {}
        return {'animation': 'rotate', 'animation_ms': milliseconds,
                'rotate_degrees': round(min(180.0, max(-180.0, float(angle))), 1),
                'position_x': position[0], 'position_y': position[1]}
    if entrance['kind'] == 'pop_rotate':
        angle, scale = entrance.get('start_degrees'), entrance.get('start_scale')
        if type(angle) not in (int, float) or abs(angle) < 1 or type(scale) not in (int, float) or not 0 < scale < 1:
            return {}
        return {'animation': 'pop_rotate', 'animation_ms': milliseconds,
                'pop_scale_percent': round(min(95.0, max(30.0, scale * 100)), 1),
                'rotate_degrees': round(min(180.0, max(-180.0, float(angle))), 1),
                'position_x': position[0], 'position_y': position[1]}
    if entrance['kind'] in ('shake', 'shake_vertical'):
        size, speed = entrance.get('shake_frame_ratio'), entrance.get('shake_hz')
        if type(size) not in (int, float) or size <= 0 or type(speed) not in (int, float) or speed <= 0:
            return {}
        vertical = entrance['kind'] == 'shake_vertical'
        return {'animation': 'shake', 'animation_ms': milliseconds,
                'shake_px': round(min(200.0, max(2.0, size * (REFERENCE_HEIGHT if vertical else REFERENCE_WIDTH))), 1),
                'shake_hz': round(min(SHAKE_HZ_RANGE[1], max(SHAKE_HZ_RANGE[0], float(speed))), 1),
                'shake_axis': 'y' if vertical else 'x',
                'position_x': position[0], 'position_y': position[1]}
    return {'fade_in_ms': milliseconds}


def _ass_color(hex_color):
    value = str(hex_color or '').lstrip('#')
    if len(value) != 6:
        return None
    return '&H00' + value[4:6].upper() + value[2:4].upper() + value[0:2].upper()


def caption_style(group, *, sides=False):
    """Look of one measured caption group for the app's subtitle renderer (1080p reference, scaled to the
    output). With ``sides``, text measured in the left or right third is anchored there (screen captions)."""
    if not group or not group.get('glyph_height_ratio') or not group.get('fill_color'):
        return None
    font_size = max(16, round(group['glyph_height_ratio'] * REFERENCE_HEIGHT / GLYPH_PER_FONT_SIZE))
    band = group.get('band') or 'bottom'
    if band == 'top':
        alignment, margin = 8, round((group.get('top') or 0.05) * REFERENCE_HEIGHT)
    elif band == 'middle':
        alignment, margin = 5, 0
    else:
        alignment, margin = 2, round((group.get('bottom_margin') if group.get('bottom_margin') is not None else 0.08)
                                     * REFERENCE_HEIGHT)
    centre_x = group.get('center_x') if sides else None
    side = 'left' if isinstance(centre_x, (int, float)) and centre_x < 0.38 else \
        'right' if isinstance(centre_x, (int, float)) and centre_x > 0.62 else 'centre'
    alignment += {'left': -1, 'right': 1, 'centre': 0}[side]
    font = group.get('font_name')
    if not isinstance(font, str) or not font.strip() or any(letter in font for letter in ',\n\r{}'):
        font = DEFAULT_FONT
    style = {'font_name': font, 'font_size': font_size, 'primary_color': _ass_color(group['fill_color']),
             'alignment': alignment, 'margin_v': max(0, margin), 'margin_l': 60, 'margin_r': 60, 'bold': True,
             'reference_width': REFERENCE_WIDTH, 'reference_height': REFERENCE_HEIGHT}
    if group.get('kind') == 'box' and group.get('box_color'):
        style.update(outline_color=_ass_color(group['box_color']), outline=round(font_size * 0.15, 1), shadow=0, box=True)
    elif group.get('kind') == 'outline' and group.get('outline_color'):
        thickness = (group.get('outline_ratio') or 0.003) * REFERENCE_HEIGHT
        style.update(outline_color=_ass_color(group['outline_color']), outline=round(max(1.0, thickness), 1), shadow=0)
    else:
        style.update(outline_color='&H00000000', outline=0, shadow=round(REFERENCE_HEIGHT / 540, 1))
    if group.get('characters_p90'):
        style['max_phrase_characters'] = int(min(40, max(8, round(group['characters_p90'] * 1.15))))
    # The point a positioned (sliding) caption is anchored at, matching its alignment.
    anchor = ({'left': 60, 'right': REFERENCE_WIDTH - 60, 'centre': REFERENCE_WIDTH / 2}[side],
              {'top': margin, 'middle': REFERENCE_HEIGHT / 2}.get(band, REFERENCE_HEIGHT - margin))
    style.update(entrance_style(group.get('entrance'), anchor))
    return style


def subtitle_style_from(profile):
    """Caption look of what was said, for the app's subtitles."""
    return caption_style((profile or {}).get('speech_captions'))


def render_defaults_from(profile):
    defaults = {}
    cuts = (profile or {}).get('cuts') or {}
    per_minute = cuts.get('per_minute') or {}
    zoom = cuts.get('punch_in_zoom')
    if (per_minute.get('punch_in') or 0) >= MIN_USE_PER_MINUTE and zoom and zoom > 1:
        defaults['zoom_ratio'] = round(min(1.5, zoom), 2)
    for kind, transition in (('dissolve', 'cross_dissolve'), ('fade_black', 'dip_to_black'), ('fade_white', 'dip_to_white')):
        if (per_minute.get(kind) or 0) >= MIN_USE_PER_MINUTE:
            seconds = (cuts.get('gradual_sec') or {}).get(kind) or 0.5
            defaults['cross_transition'] = {'type': transition, 'duration_sec': round(min(2.0, max(0.2, seconds)), 2)}
            break
    said = (profile or {}).get('speech_captions') or {}
    if (said.get('emphasis_share') or 0) >= 0.05 and said.get('emphasis_color'):
        defaults['subtitle_emphasis'] = {'color': said['emphasis_color'].upper(), 'scale_percent': 100.0}
    return defaults


def _number(value, digits=1):
    return f'{value:.{digits}f}'.rstrip('0').rstrip('.') if isinstance(value, (int, float)) else '?'


def rules_from(profile):
    """Planner instructions in Korean, one per measured part."""
    rules = {}
    count = (profile or {}).get('videos', 0)
    cuts, speech = (profile or {}).get('cuts'), (profile or {}).get('speech')
    if cuts:
        per_minute = cuts.get('per_minute') or {}
        text = (f'학습한 영상 {count}개 기준 분당 컷 {_number(cuts.get("cuts_per_minute"))}회, 장면 길이 중간 '
                f'{_number(cuts.get("shot_sec"))}초(짧은 장면 {_number(cuts.get("short_shot_sec"))}초 안팎)로 자른다.')
        if (per_minute.get('jump') or 0) >= MIN_USE_PER_MINUTE:
            text += f' 같은 화면에서 말 사이를 잘라 붙이는 점프 컷을 분당 {_number(per_minute["jump"])}회 정도 쓴다.'
        if speech and speech.get('pause_sec') is not None:
            text += (f' 말 사이 공백은 중간 {_number(speech["pause_sec"], 2)}초로 줄인다'
                     f'(0.5초 넘는 공백은 {round((speech.get("long_pause_share") or 0) * 100)}%).')
        text += ' 말하는 도중에는 자르지 않는다.'
        rules[TEMPO_RULE] = text
        if (per_minute.get('punch_in') or 0) >= MIN_USE_PER_MINUTE:
            rules['학습한 확대 컷'] = (f'강조할 순간에 화면을 키운 컷을 분당 {_number(per_minute["punch_in"])}회 정도 쓴다'
                                   f'(배율 {_number(cuts.get("punch_in_zoom"), 2)}배).')
        transitions = [f'{label} 분당 {_number(per_minute[kind])}회' for kind, label in
                       (('dissolve', '디졸브'), ('fade_black', '검은 화면 전환'), ('fade_white', '흰 화면 전환'))
                       if (per_minute.get(kind) or 0) >= MIN_USE_PER_MINUTE]
        if transitions:
            rules['학습한 화면 전환'] = '장소·시간·주제가 바뀌는 곳에 ' + ', '.join(transitions) + ' 정도를 쓰고 나머지는 바로 자른다.'
    said = (profile or {}).get('speech_captions')
    if said:
        band = {'top': '위', 'middle': '가운데', 'bottom': '아래'}.get(said.get('band'), '아래')
        text = f'말 자막은 화면 {band}쪽에 한 번에 {_number(said.get("characters"), 0)}자 안팎으로 나눠 띄운다.'
        offset = said.get('start_after_speech_sec')
        if offset is not None:
            text += f' 말이 시작한 뒤 {_number(abs(offset), 2)}초 {"늦게" if offset >= 0 else "먼저"} 띄운다.'
        if (said.get('emphasis_share') or 0) >= 0.05:
            examples = ', '.join(said.get('emphasis_examples') or [])
            text += (f' 자막의 {round(said["emphasis_share"] * 100)}% 정도에서 핵심 단어 하나를 다른 색으로 강조한다'
                     + (f'(예: {examples}).' if examples else '.'))
        rules['학습한 자막'] = text
    other = (profile or {}).get('other_captions')
    if other and (other.get('per_minute') or 0) >= MIN_USE_PER_MINUTE:
        band = {'top': '위', 'middle': '가운데', 'bottom': '아래'}.get(other.get('band'), '아래')
        examples = ', '.join(other.get('examples') or [])
        rules[SCREEN_RULE] = (f'말을 그대로 옮기지 않은 화면 자막(리액션·설명 글자)을 분당 {_number(other["per_minute"])}개 정도, '
                              f'화면 {band}쪽에 {_number(other.get("characters"), 0)}자 안팎으로 '
                              f'{_number(other.get("duration_sec"))}초씩 띄운다'
                              + (f'(학습한 영상의 예: {examples}).' if examples else '.')
                              + ' 그 컷의 대사나 화면에 있는 것만 쓰고, 없는 사실을 만들지 않는다.')
    effects = (profile or {}).get('sound_effects')
    if effects and effects.get('per_minute'):
        places = [f'{label} {round(effects[key] * 100)}%' for key, label in
                  (('at_cut_share', '컷이 바뀌는 순간'), ('at_caption_share', '말·자막이 시작할 때'))
                  if (effects.get(key) or 0) > 0]
        text = f'효과음을 분당 {_number(effects["per_minute"])}개 정도 넣는다' + (': ' + ', '.join(places) + '.' if places else '.')
        if effects.get('kinds'):
            text += ' 학습한 영상에서 비슷했던 소리(모델 추정): ' + ', '.join(effects['kinds']) + '.'
        text += ' 사용자가 등록한 효과음 파일만 쓴다.'
        rules['학습한 효과음'] = text
    return rules


def apply(style):
    """The style as an edit uses it: measured values fill what the user left empty."""
    profile = learned_profile(style)
    if not profile:
        return style
    learned_rules = rules_from(profile)
    result = {**style, 'rules': {**learned_rules, **(style.get('rules') or {})}}
    if not style.get('subtitle_style'):
        subtitle = subtitle_style_from(profile)
        if subtitle:
            result['subtitle_style'] = subtitle
    defaults = render_defaults_from(profile)
    settings = style.get('render_settings') or {}
    if defaults:
        result['render_settings'] = {**defaults, **settings}
    effects = profile.get('sound_effects') or {}
    result['learned_from_videos'] = {
        'videos': profile['videos'],
        'effects_at_cuts': (effects.get('at_cut_share') or 0) >= EFFECTS_AT_CUT_SHARE,
    }
    if (effects.get('at_caption_share') or 0) >= EFFECTS_AT_CUT_SHARE:
        # The measured videos put this share of their effects where a caption came on screen.
        result['learned_from_videos']['effects_at_captions'] = round(float(effects['at_caption_share']), 2)
    pauses = learned_pauses(profile, style)
    if pauses:
        result['learned_from_videos']['pauses'] = pauses
    tempo = learned_tempo(profile, style)
    if tempo:
        result['learned_from_videos']['tempo'] = tempo
    punch_ins = learned_punch_ins(profile, style)
    if punch_ins:
        result['learned_from_videos']['punch_ins'] = punch_ins
    screen = learned_screen_captions(profile, style)
    if screen:
        result['learned_from_videos']['screen_captions'] = screen
    return result


def learned_screen_captions(profile, style):
    """What the effect planner needs to add reaction/explanation captions like the measured videos', and the
    look the renderer draws them with; None when they were rare, unmeasurable, or the user wrote their own
    '학습한 화면 자막' rule."""
    other = (profile or {}).get('other_captions') or {}
    own = ((style or {}).get('rules') or {}).get(SCREEN_RULE)
    if (other.get('per_minute') or 0) < MIN_USE_PER_MINUTE or (isinstance(own, str) and own.strip()):
        return None
    look = caption_style(other, sides=True)
    if not look:
        return None
    look.pop('max_phrase_characters', None)
    characters = other.get('characters_p90') or other.get('characters') or 8
    # A single Latin letter or a number alone is a misread more often than a caption ('K' on a street scene).
    examples = [text for text in other.get('examples') or []
                if any('\uac00' <= letter <= '\ud7a3' or '\u3131' <= letter <= '\u318e' for letter in text)
                or (len(text) >= 3 and any(letter.isalpha() for letter in text))]
    return {'per_minute': other['per_minute'],
            'max_characters': int(min(MAX_SCREEN_CHARACTERS, max(4, round(characters * 1.2)))),
            'duration_sec': round(min(4.0, max(0.6, float(other.get('duration_sec') or 1.5))), 2),
            # Spread out: at least half the average spacing between them in the measured videos.
            'min_gap_sec': round(max(3.0, 30.0 / float(other['per_minute'])), 1),
            'examples': examples[:12], 'style': look}


def learned_pauses(profile, style):
    """Pause lengths an edit shortens long silences to (backend/pause_tightening.py), unless the
    user wrote their own '학습한 컷 템포' rule."""
    speech = (profile or {}).get('speech') or {}
    own = ((style or {}).get('rules') or {}).get(TEMPO_RULE)
    if speech.get('pause_sec') is None or (isinstance(own, str) and own.strip()):
        return None
    return {'median_sec': speech['pause_sec'],
            **({'p90_sec': speech['pause_p90_sec']} if speech.get('pause_p90_sec') is not None else {})}


PUNCH_RULE = '학습한 확대 컷'


def learned_punch_ins(profile, style):
    """How often the measured videos changed the framing by punching in or out on the same picture, and the
    zoom, for the pieces between jump cuts an edit zooms (backend/pause_tightening.py punch_in_episode);
    None when rare, without a zoom, or when the user set their own zoom ratio or '학습한 확대 컷' rule."""
    cuts = (profile or {}).get('cuts') or {}
    per_minute = cuts.get('per_minute') or {}
    rate = float(per_minute.get('punch_in') or 0) + float(per_minute.get('punch_out') or 0)
    zoom = cuts.get('punch_in_zoom')
    own_rule = ((style or {}).get('rules') or {}).get(PUNCH_RULE)
    if (float(per_minute.get('punch_in') or 0) < MIN_USE_PER_MINUTE or type(zoom) not in (int, float) or zoom <= 1
            or ((style or {}).get('render_settings') or {}).get('zoom_ratio') is not None
            or (isinstance(own_rule, str) and own_rule.strip())):
        return None
    return {'per_minute': round(rate, 2), 'zoom': round(min(1.5, float(zoom)), 2)}


def settings_sounds(style):
    return bool(((style or {}).get('render_settings') or {}).get('sound_effects'))


def learned_tempo(profile, style):
    """How often the measured videos cut to other content, for the jump cuts an edit adds when it cuts less
    often (backend/pause_tightening.py); None without measured cuts or with the user's own
    '학습한 컷 템포' rule."""
    cuts = (profile or {}).get('cuts') or {}
    own = ((style or {}).get('rules') or {}).get(TEMPO_RULE)
    per_minute = cuts.get('per_minute') or {}
    rate = sum(float(per_minute.get(kind) or 0) for kind in CONTENT_CUT_KINDS)
    if rate <= 0 or (isinstance(own, str) and own.strip()):
        return None
    tempo = {'content_cuts_per_minute': round(rate, 2)}
    if type(cuts.get('short_shot_sec')) in (int, float):
        tempo['short_shot_sec'] = cuts['short_shot_sec']
    return tempo


def describe(style):
    """What the next edit takes from the measured videos, and what the user's own settings keep (Korean)."""
    profile = learned_profile(style)
    if not profile:
        return []
    lines = [f'완성 영상 {profile["videos"]}개에서 잰 값의 중간값을 씁니다. 직접 정한 규칙·자막·효과 설정이 있으면 그 값이 우선합니다.']
    rules = rules_from(profile)
    for key, text in rules.items():
        state = ' (같은 이름의 직접 쓴 규칙이 우선)' if key in (style.get('rules') or {}) and (style['rules'][key] or '').strip() else ''
        lines.append(f'{key}{state}: {text}')
    subtitle = subtitle_style_from(profile)
    if subtitle:
        state = '직접 정한 자막 설정이 있어 쓰지 않음' if style.get('subtitle_style') else '다음 편집의 자막 모양으로 씀'
        look = ('상자' if subtitle.get('box') else f'테두리 {subtitle["outline"]}px' if subtitle.get('outline') else '테두리 없음')
        font = ((profile or {}).get('speech_captions') or {}).get('font_name')
        font_text = f'글꼴은 측정 후보에서 확인한 {font}' if font else f'글꼴은 잴 수 없어 {DEFAULT_FONT}'
        lines.append(f'자막 모양({state}): 크기 {subtitle["font_size"]}(1080p 기준), {look}, {font_text}.')
    entrance = ((profile or {}).get('speech_captions') or {}).get('entrance')
    if entrance:
        label = ENTRANCE_LABELS.get(entrance['kind'], entrance['kind'])
        detail = (f' {_number(entrance["duration_sec"], 2)}초' if entrance.get('duration_sec') and entrance['kind'] != 'typing' else '') + (
            f', 시작 크기 {round(entrance["start_scale"] * 100)}%' if entrance['kind'] in ('pop', 'pop_rotate') and entrance.get('start_scale') else '') + (
            f' 초당 {_number(entrance["chars_per_sec"])}자' if entrance['kind'] == 'typing' and entrance.get('chars_per_sec') else '') + (
            f', 시작 각도 {_number(abs(entrance["start_degrees"]))}도 '
            f'{"시계 반대 방향" if entrance["start_degrees"] > 0 else "시계 방향"}으로 기운 채'
            if entrance['kind'] in ('rotate', 'pop_rotate') and entrance.get('start_degrees') else '') + (
            f', 폭 화면 {"높이" if entrance["kind"] == "shake_vertical" else "너비"}의 '
            f'{_number(entrance["shake_frame_ratio"] * 100)}%, 초당 {_number(entrance["shake_hz"])}번'
            if entrance['kind'] in ('shake', 'shake_vertical') and entrance.get('shake_frame_ratio') and entrance.get('shake_hz') else '')
        if entrance['kind'] not in ENTRANCES_MADE or not entrance_style(entrance, (0, 0)) and entrance['kind'] != 'none':
            state = '이 방식은 만들 수 없어 쓰지 않음'
        elif style.get('subtitle_style'):
            state = '직접 정한 자막 설정이 있어 쓰지 않음'
        else:
            state = '다음 편집의 자막에 씀' if entrance['kind'] != 'none' else '다음 편집도 효과 없이 띄움'
        lines.append(f'자막 등장: {label}{detail} ({state}).')
    settings = style.get('render_settings') or {}
    for key, value in render_defaults_from(profile).items():
        if key == 'zoom_ratio':
            label = f'확대 배율 {value}배'
        elif key == 'cross_transition':
            label = f'화면 전환 {value["type"]} {value["duration_sec"]}초'
        else:
            label = f'강조 색 {value["color"]}'
        lines.append(f'{label}: ' + ('직접 정한 값이 있어 쓰지 않음' if key in settings else '다음 편집에 씀'))
    pauses = learned_pauses(profile, style)
    effects = (profile or {}).get('sound_effects') or {}
    if (effects.get('at_caption_share') or 0) >= EFFECTS_AT_CUT_SHARE:
        state = ('효과 기획 AI가 화면 자막과 같은 순간에 효과음을 넣을 수 있습니다' if settings_sounds(style)
                 else '편집법에 효과음 파일이 없어 넣지 못합니다')
        lines.append(f'자막과 효과음: 학습한 영상은 효과음의 {round(effects["at_caption_share"] * 100)}%를 자막이 나올 때 '
                     f'넣었습니다. {state}(화면 자막을 만들 때).')
    punch_ins = learned_punch_ins(profile, style)
    if punch_ins:
        lines.append(f'확대 컷: 같은 장면이 점프 컷으로 이어지는 곳에서 한 조각씩 걸러 {_number(punch_ins["zoom"], 2)}배로 확대해 '
                     f'화면 크기가 분당 {_number(punch_ins["per_minute"])}회 정도 바뀌게 합니다(1초보다 짧은 조각 제외, '
                     f'이때 효과 기획 AI는 확대 컷을 따로 고르지 않음).')
    tempo = learned_tempo(profile, style)
    if tempo and pauses:
        from .pause_tightening import MIN_PIECE_SEC
        shortest = max(MIN_PIECE_SEC, float(tempo.get('short_shot_sec') or 0))
        lines.append(f'컷 템포: 이 편집이 다른 내용으로 넘어가는 컷을 학습한 분당 {_number(tempo["content_cuts_per_minute"])}회보다 '
                     f'적게 쓰면, 평균 장면 길이 {_number(60 / tempo["content_cuts_per_minute"])}초보다 긴 장면의 문장 사이 공백에서 '
                     f'점프 컷을 더합니다(장면은 {_number(shortest, 2)}초 이상 남김, 공백이 있는 만큼만).')
    elif tempo:
        lines.append('컷 템포: 말 사이 공백을 재지 않아(음성 인식 필요) 컷을 더하지 않고 규칙 문장으로만 전합니다.')
    if pauses:
        from .pause_tightening import settings as pause_settings
        chosen = pause_settings(pauses)
        if chosen:
            lines.append(f'말 사이 공백: {_number(chosen[1], 2)}초보다 긴 공백을 {_number(chosen[0], 2)}초로 실제로 줄입니다'
                         '(공백 안에서 화면 변화·소리가 크게 바뀐 곳은 그대로 둠, 화면 변화·소리 크기 측정이 켜져 있어야 함).')
    elif (profile.get('speech') or {}).get('pause_sec') is not None:
        lines.append('말 사이 공백: 같은 이름의 직접 쓴 규칙이 있어 실제로 줄이지 않습니다.')
    if (profile.get('sound_effects') or {}).get('per_minute') and not settings.get('sound_effects'):
        lines.append('효과음: 이 편집법에 효과음 파일이 없어 넣지 못합니다. 편집법 수정에서 효과음 파일을 등록하세요.')
    if profile.get('other_captions'):
        screen = learned_screen_captions(profile, style)
        own = (style.get('rules') or {}).get(SCREEN_RULE)
        if screen:
            lines.append(f'화면 자막(리액션·설명 글자): 효과 기획 AI가 컷의 대사·화면을 보고 분당 {_number(screen["per_minute"])}개 정도까지 '
                         f'{screen["max_characters"]}자 이하로 써서 {_number(screen["duration_sec"])}초씩 띄웁니다'
                         '(학습한 글자 모양·위치로 그림, 말 자막이 켜진 영상에만 들어감).')
        elif isinstance(own, str) and own.strip():
            lines.append('화면 자막(리액션·설명 글자): 같은 이름의 직접 쓴 규칙이 있어 자동으로 만들지 않습니다.')
        else:
            lines.append('화면 자막(리액션·설명 글자): 학습한 영상에 드물거나 모양을 재지 못해 만들지 않습니다.')
    return lines
