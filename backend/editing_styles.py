"""Shared, human-reviewed style library used by desktop and editor adapters."""
import json
import math
import os
import threading
import uuid
from contextlib import nullcontext
from pathlib import Path
from .subtitles import AssStyle, scale_subtitle_style

_library_export_lock = threading.RLock()


def execution_style(style):
    """Keep profile settings; examples travel separately after provenance checks."""
    if not isinstance(style, dict):
        return style
    return {key: value for key, value in style.items() if key not in ('evidence','reviewed_editing_examples')}


def _verify_bgm_audio(path):
    from .media import probe_sound_effect, MediaProbeError
    try:
        probe_sound_effect(path)
    except (MediaProbeError, OSError) as error:
        raise ValueError('BGM의 오디오와 길이를 확인할 수 없습니다. 파일과 FFprobe 설치 상태를 확인하세요.') from error


def validate_style(value, *, verify_bgm=False):
    if not isinstance(value,dict): raise ValueError('편집법은 객체여야 합니다.')
    name=str(value.get('name','')).strip()
    category=str(value.get('category','')).strip()
    if not name or not category: raise ValueError('편집법 이름과 카테고리를 입력하세요.')
    rules=value.get('rules',{})
    if not isinstance(rules,dict) or any(not isinstance(v,str) for v in rules.values()):
        raise ValueError('편집 규칙은 항목별 설명으로 입력하세요.')
    subtitle=value.get('subtitle_style')
    settings=value.get('render_settings') or {}
    if not isinstance(settings,dict):raise ValueError('편집 적용 설정이 올바르지 않습니다.')
    sounds = settings.get('sound_effects', [])
    if not isinstance(sounds,list):raise ValueError('효과음 목록이 올바르지 않습니다.')
    checked_sounds = []
    for sound in sounds:
        if (not isinstance(sound,dict) or not isinstance(sound.get('name'),str)
                or not sound['name'].strip() or not isinstance(sound.get('description'),str)
                or not sound['description'].strip() or not isinstance(sound.get('path'),str)
                or type(sound.get('gain_db')) not in (int,float) or not math.isfinite(sound['gain_db'])):
            raise ValueError('효과음 이름·용도·파일·음량을 입력하세요.')
        from .media import probe_sound_effect, MediaProbeError
        try:
            checked_sounds.append({**sound, **probe_sound_effect(sound['path'])})
        except (MediaProbeError, OSError) as error:
            raise ValueError(str(error)) from error
    if 'sound_effects' in settings:
        settings = {**settings,'sound_effects':checked_sounds}
    for key in ('bgm_gain_db','bgm_fade_in_sec','bgm_fade_out_sec','transition_sec','zoom_ratio'):
        if key in settings and not math.isfinite(float(settings[key])):raise ValueError('편집 적용 값은 유한한 수여야 합니다.')
    if settings.get('bgm_path'):
        if not Path(settings['bgm_path']).is_file():raise ValueError('BGM 파일을 찾을 수 없습니다.')
        if any(key not in settings for key in ('bgm_gain_db','bgm_fade_in_sec','bgm_fade_out_sec')):raise ValueError('BGM 음량과 페이드 시간을 입력하세요.')
        if verify_bgm:
            _verify_bgm_audio(settings['bgm_path'])
    if any(float(settings.get(key,0))<0 for key in ('bgm_fade_in_sec','bgm_fade_out_sec','transition_sec')):raise ValueError('편집 시간은 음수일 수 없습니다.')
    if 'zoom_ratio' in settings and not 1<=float(settings['zoom_ratio'])<=1.5:raise ValueError('현재 확대 적용 범위는 1~1.5배입니다.')
    if settings.get('zoom_motion') not in (None,'static','push_in'):raise ValueError('확대 움직임은 고정 또는 점점 확대만 선택할 수 있습니다.')
    from .visual_effects import (VisualEffectError, validate_color_grade, validate_cross_transition_setting,
                                 validate_overlay)
    try:
        if settings.get('subtitle_emphasis') is not None:
            emphasis = settings['subtitle_emphasis']
            import re as _re
            if (not isinstance(emphasis, dict) or set(emphasis) - {'color', 'scale_percent'}
                    or not isinstance(emphasis.get('color'), str) or not _re.fullmatch(r'#[0-9A-Fa-f]{6}', emphasis['color'])
                    or type(emphasis.get('scale_percent', 100)) not in (int, float)
                    or not 100 <= emphasis.get('scale_percent', 100) <= 200):
                raise ValueError('자막 강조는 #RRGGBB 색과 100~200% 크기로 지정하세요.')
            settings = {**settings, 'subtitle_emphasis': {'color': emphasis['color'].upper(),
                                                          'scale_percent': float(emphasis.get('scale_percent', 100))}}
        if settings.get('cross_transition') is not None:
            settings = {**settings, 'cross_transition': validate_cross_transition_setting(settings['cross_transition'])}
        if settings.get('color_grade') is not None:
            settings = {**settings, 'color_grade': validate_color_grade(settings['color_grade'])}
        if settings.get('overlays') is not None:
            overlays = settings['overlays']
            if not isinstance(overlays, list):
                raise VisualEffectError('그래픽 오버레이 목록이 올바르지 않습니다.')
            checked = []
            for overlay in overlays:
                item = validate_overlay(overlay)
                if not str(item.get('name') or '').strip() or not str(item.get('description') or '').strip():
                    raise VisualEffectError('그래픽 오버레이마다 이름과 용도를 입력하세요.')
                checked.append(item)
            settings = {**settings, 'overlays': checked}
    except VisualEffectError as error:
        raise ValueError(str(error)) from error
    if settings.get('playback_rate') is not None:
        rate = settings['playback_rate']
        if type(rate) not in (int, float) or not math.isfinite(rate) or not 0.25 <= rate < 1:
            raise ValueError('편집법의 느린 재생 속도는 0.25배 이상 1배 미만이어야 합니다.')
    if subtitle:
        AssStyle.from_dict(subtitle)
        scale_subtitle_style(subtitle, 1920, 1080)
        for key in ('font_size','margin_v'):
            if not math.isfinite(float(subtitle[key])): raise ValueError('자막 크기와 여백은 유한한 수여야 합니다.')
    return {**value,'name':name,'category':category,'rules':rules,'subtitle_style':subtitle or None,
            'render_settings':settings}


def list_styles(database, *, connection=None):
    with nullcontext(connection) if connection is not None else database.connect() as c:
        return [json.loads(r[0]) for r in c.execute('SELECT profile_json FROM editing_styles ORDER BY rowid DESC')]


def style_pair_ids(style):
    pairs = style.get('pair_ids', [])
    if not isinstance(pairs, list) or any(not isinstance(p, str) or not p for p in pairs):
        raise ValueError('편집법의 학습 자료 목록이 올바르지 않습니다.')
    return list(dict.fromkeys([*pairs, *([style['pair_id']] if style.get('pair_id') else [])]))


def merge_learning_render_settings(previous, incoming):
    """Additional learning retains existing assets; the profile editor replaces settings."""
    merged={**previous, **incoming}
    if 'sound_effects' in incoming:
        sounds=incoming['sound_effects']
        if not isinstance(sounds,list) or any(not isinstance(s,dict) or not isinstance(s.get('path'),str)
                                            or not isinstance(s.get('name'),str) for s in sounds):
            raise ValueError('효과음 목록이 올바르지 않습니다.')
        assets={}
        for sound in [*previous.get('sound_effects',[]), *sounds]:
            key=(sound['name'],os.path.normcase(str(Path(sound['path']).expanduser().resolve())))
            assets[key]=sound
        merged['sound_effects']=list(assets.values())
    return merged


def save_style(database, value, *, connection=None):
    value=validate_style(value)
    value={**value,'style_id':value.get('style_id') or str(uuid.uuid4()),'human_reviewed':True}
    from contextlib import nullcontext
    with (nullcontext(connection) if connection is not None else database.connect()) as c:
        if connection is None:c.execute('BEGIN IMMEDIATE')
        old = c.execute('SELECT profile_json FROM editing_styles WHERE style_id=?', (value['style_id'],)).fetchone()
        bgm=(value.get('render_settings') or {}).get('bgm_path')
        old_bgm=(json.loads(old[0]).get('render_settings') or {}).get('bgm_path') if old else None
        if bgm and bgm!=old_bgm:
            _verify_bgm_audio(bgm)
        if old:
            value.setdefault('excluded_pair_ids', json.loads(old[0]).get('excluded_pair_ids', []))
        value['pair_ids'] = list(dict.fromkeys([
            *(style_pair_ids(json.loads(old[0])) if old else []), *style_pair_ids(value)]))
        # Snapshots carry examples for another DB; local profiles resolve current reviewed pairs.
        value.pop('reviewed_editing_examples', None)
        c.execute('INSERT INTO editing_styles VALUES(?,?) ON CONFLICT(style_id) DO UPDATE SET profile_json=excluded.profile_json',
                  (value['style_id'],json.dumps(value,ensure_ascii=False,allow_nan=False)))
        from .database import ensure_content_category
        ensure_content_category(c, value['category'])
    # A caller-owned transaction must commit before another connection can export it.
    if connection is None:export_style_library(database)
    return value


def export_style_library(database):
    """Carry reviewed examples across the desktop/editor database boundary."""
    with _library_export_lock:
        # A desktop process and an editor adapter can export concurrently. Keep
        # their read and replacement under the same SQLite writer lock used by
        # profile changes, so an older snapshot cannot overwrite a newer one.
        with database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            styles = [{**style, 'reviewed_editing_examples': database.reviewed_editing_examples(style, connection=connection)}
                      for style in list_styles(database, connection=connection)]
            library=Path(database.path).parent/'editing-styles.json'
            temporary=library.with_name(f'.{library.name}.{uuid.uuid4().hex}.tmp')
            try:
                temporary.write_text(json.dumps(styles,ensure_ascii=False,allow_nan=False),encoding='utf-8')
                os.replace(temporary,library)
            finally:
                try: temporary.unlink(missing_ok=True)
                except OSError: pass
    return library


def update_style(database, style_id, changes):
    """Edit reviewed rules and explicitly selected examples without reanalyzing media."""
    if not isinstance(changes, dict):
        raise ValueError('수정할 편집법 설정이 올바르지 않습니다.')
    allowed = {'name', 'category', 'rules', 'subtitle_style', 'render_settings', 'pair_ids'}
    if set(changes) - allowed:
        raise ValueError('지원하지 않는 편집법 수정 항목입니다.')
    with database.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT profile_json FROM editing_styles WHERE style_id=?', (style_id,)).fetchone()
        if row is None:
            raise ValueError('수정할 편집법을 찾을 수 없습니다.')
        previous = json.loads(row[0])
        changed_render_settings=('render_settings' in changes and
                                 changes['render_settings'] != (previous.get('render_settings') or {}))
        value = validate_style({**previous, **changes},verify_bgm=changed_render_settings)
        if 'pair_ids' in changes:
            pairs = style_pair_ids({'pair_ids': changes['pair_ids']})
            if not set(pairs).issubset(style_pair_ids(previous)):
                raise ValueError('이 편집법에 연결된 학습 예시만 선택할 수 있습니다.')
            value['pair_ids'] = style_pair_ids(previous)
            value['excluded_pair_ids'] = [p for p in value['pair_ids'] if p not in pairs]
        value.pop('reviewed_editing_examples', None)
        c.execute('UPDATE editing_styles SET profile_json=? WHERE style_id=?',
                  (json.dumps(value, ensure_ascii=False, allow_nan=False), style_id))
        from .database import ensure_content_category
        ensure_content_category(c, value['category'])
    export_style_library(database)
    return value


def remove_reference_video(database, style_id, job_id):
    """Stop using one measured finished video in a style (the measurement job itself is kept)."""
    with database.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT profile_json FROM editing_styles WHERE style_id=?', (style_id,)).fetchone()
        if row is None:
            raise ValueError('편집법을 찾을 수 없습니다.')
        value = json.loads(row[0])
        kept = [entry for entry in value.get('reference_learning') or [] if entry.get('job_id') != job_id]
        if len(kept) == len(value.get('reference_learning') or []):
            raise ValueError('이 편집법에서 그 영상의 측정값을 찾을 수 없습니다.')
        value['reference_learning'] = kept
        c.execute('UPDATE editing_styles SET profile_json=? WHERE style_id=?',
                  (json.dumps(value, ensure_ascii=False, allow_nan=False), style_id))
    export_style_library(database)
    return value


def selected_style(database, project_id, *, connection=None, options=None):
    if options is None:
        options=database.run_options(project_id)
    from .reference_learning import apply as apply_reference_learning
    style=options.get('editing_style_snapshot')
    # Values measured in finished videos fill what the user left empty (backend/reference_learning.py).
    if style: return apply_reference_learning(validate_style(style))
    style_id=options.get('editing_style_id')
    if not style_id: return None
    value=next((s for s in list_styles(database, connection=connection) if s['style_id']==style_id),None)
    if value is None: raise ValueError('선택한 편집법을 찾을 수 없습니다.')
    return apply_reference_learning(validate_style(value))
