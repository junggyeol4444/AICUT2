// Learn an editing style from one finished video (YouTube link or local file): measure, review, save.
const plain = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
const STATUS = {QUEUED: '대기 중', RUNNING: '재는 중', REVIEW_PENDING: '확인 필요', APPROVED: '편집법에 넣음',
  FAILED: '실패', CANCELLED: '중지됨'};
export const PARTS = [['cuts', '컷 편집'], ['captions', '자막'], ['speech', '말 사이 공백'], ['sound_effects', '효과음']];
const BANDS = {top: '위', middle: '가운데', bottom: '아래'};
const ENTRANCES = {none: '효과 없이 바로', pop: '작게 시작해 커지며(팝)', slide_up: '아래에서 올라오며', slide_down: '위에서 내려오며',
  rotate: '기울어진 채 나와 바로 서며(회전)', pop_rotate: '작고 기울어진 채 커지며 바로 서며(팝+회전)',
  shake: '좌우로 흔들리다 멈추며(흔들림)', shake_vertical: '위아래로 흔들리다 멈추며(흔들림)',
  fade: '흐리게 시작해 또렷해지며(페이드)', typing: '한 글자씩 나타나며(타자)', other: '그 밖의 방식'};
const KINDS = {hard: '일반 컷', jump: '점프 컷', punch_in: '확대 컷', punch_out: '축소 컷', dissolve: '디졸브',
  fade_black: '검은 화면 전환', fade_white: '흰 화면 전환'};

const number = (value, digits = 1) => (typeof value === 'number' && Number.isFinite(value) ? Number(value.toFixed(digits)).toString() : '—');
const percent = value => (typeof value === 'number' ? `${Math.round(value * 100)}%` : '—');

export function cutsText(cuts) {
  if (!cuts) return '측정하지 않았습니다.';
  const length = cuts.shot_length_sec || {};
  const kinds = Object.entries(cuts.per_minute || {}).map(([kind, rate]) => `${KINDS[kind] || kind} ${number(rate)}회/분`).join(', ');
  const zoom = cuts.punch_in_zoom ? ` 확대 컷 배율 중간 ${number(cuts.punch_in_zoom.median, 2)}배.` : '';
  return `컷 ${number(cuts.cuts_per_minute)}회/분, 장면 길이 중간 ${number(length.median)}초 (짧은 10% ${number(length.p10)}초, 긴 10% ${number(length.p90)}초).`
    + (kinds ? ` 종류: ${kinds}.` : '') + zoom;
}

function captionGroupText(group, label) {
  if (!group) return `${label}: 없음.`;
  const look = group.look || {};
  const shape = look.kind === 'box' ? `${look.fill_color} 글자에 ${look.box_color} 상자`
    : look.kind === 'outline' ? `${look.fill_color} 글자에 ${look.outline_color} 테두리 ${number(look.outline_px, 0)}px`
      : `${look.fill_color || '—'} 글자(테두리 없음)`;
  const emphasis = group.emphasis?.share ? ` 강조 단어가 있는 자막 ${percent(group.emphasis.share)} (색 ${Object.keys(group.emphasis.colors || {}).join(', ')}; 예: ${(group.emphasis.examples || []).slice(0, 5).join(', ')}).` : ' 강조 단어 없음.';
  const offset = group.start_after_speech_sec ? ` 말보다 ${number(group.start_after_speech_sec.median, 2)}초 ${group.start_after_speech_sec.median >= 0 ? '늦게' : '먼저'} 나옴.` : '';
  return `${label}: ${group.count}개 (${number(group.per_minute)}개/분), 화면 ${BANDS[group.band] || '—'}쪽 (아래 여백 ${percent(group.bottom_margin)}), `
    + `글자 높이 화면의 ${number((group.glyph_height_ratio || 0) * 100)}%, 글자 수 중간 ${number(group.characters?.median, 0)}자, `
    + `표시 시간 중간 ${number(group.duration_sec?.median)}초 (초당 ${number(group.characters_per_sec)}자). 모양: ${shape}.${emphasis}${offset}${entranceText(group.entrance)}`;
}

export function entranceText(entrance) {
  if (!entrance) return '';
  const kinds = Object.entries(entrance.kinds || {}).map(([kind, count]) => `${ENTRANCES[kind] || kind} ${count}`).join(', ');
  const detail = [entrance.duration_sec ? `${number(entrance.duration_sec, 2)}초` : '',
    ['pop', 'pop_rotate'].includes(entrance.kind) && entrance.start_scale ? `시작 크기 ${percent(entrance.start_scale)}` : '',
    entrance.kind?.startsWith('slide') && entrance.shift_frame_ratio ? `화면 높이의 ${number(entrance.shift_frame_ratio * 100)}% 이동` : '',
    entrance.kind === 'typing' && entrance.chars_per_sec ? `초당 ${number(entrance.chars_per_sec)}자` : '',
    ['rotate', 'pop_rotate'].includes(entrance.kind) && entrance.start_degrees ? `시작 각도 ${number(Math.abs(entrance.start_degrees))}도` : '',
    ['shake', 'shake_vertical'].includes(entrance.kind) && entrance.shake_frame_ratio
      ? `폭 화면 ${entrance.kind === 'shake_vertical' ? '높이' : '너비'}의 ${number(entrance.shake_frame_ratio * 100)}%` : '',
    ['shake', 'shake_vertical'].includes(entrance.kind) && entrance.shake_hz ? `초당 ${number(entrance.shake_hz)}번` : '']
    .filter(Boolean).join(', ');
  return ` 등장: ${ENTRANCES[entrance.kind] || entrance.kind}${detail ? ` (${detail})` : ''} — 잰 자막 ${entrance.measured}개 중 ${percent(entrance.share)}${kinds ? ` [${kinds}]` : ''}.`;
}

export function captionsText(captions) {
  if (!captions) return '측정하지 않았습니다.';
  const covered = typeof captions.speech_covered_share === 'number' ? ` 말한 시간의 ${percent(captions.speech_covered_share)}에 자막이 있음.` : '';
  const fixed = (captions.fixed_text || []).length ? ` 계속 떠 있는 글자(로고 등): ${(captions.fixed_text || []).map(item => item.text ?? item).join(', ')}.` : '';
  const split = captions.transcript_available === false ? ' (말을 알아듣지 못해 말 자막과 다른 자막을 나누지 않았습니다.)' : '';
  return `${captionGroupText(captions.speech_captions, '말 자막')} ${captionGroupText(captions.other_captions, '그 밖의 자막')}${covered}${fixed}${split}`;
}

export function speechText(speech) {
  if (!speech) return '말을 알아듣지 못해 재지 않았습니다.';
  return `말 사이 공백 중간 ${number(speech.pause_sec?.median, 2)}초 (긴 10% ${number(speech.pause_sec?.p90, 2)}초), 0.5초 넘는 공백 ${percent(speech.long_pause_share)}. `
    + `컷 가운데 말하는 도중에 자른 비율 ${percent(speech.cuts_inside_words_share)}.`;
}

export function effectsText(effects) {
  if (!effects) return '소리가 없어 재지 않았습니다.';
  if (!effects.count) return `효과음으로 보이는 소리가 없었습니다 (갑자기 커진 소리 ${effects.sudden_sounds || 0}곳 중).`;
  const kinds = Object.entries(effects.kinds || {}).map(([kind, count]) => `${kind} ${count}`).join(', ');
  return `효과음 ${effects.count}개 (${number(effects.per_minute)}개/분): 컷에 맞춘 것 ${percent(effects.at_cut_share)}, 자막이 나올 때 ${percent(effects.at_caption_share)}, `
    + `말하는 도중 ${percent(effects.during_speech_share)}. 비슷한 소리(모델 추정): ${kinds || '—'}.`;
}

const TEXTS = {cuts: cutsText, captions: captionsText, speech: speechText, sound_effects: effectsText};

export function referenceFormHtml(state, escape = plain) {
  const input = state || {};
  return `<section class="panel reference-learning"><h3>완성 영상 하나로 편집법 배우기</h3>
    <p>원본 없이 유튜브에 올라온 영상(또는 로컬 완성 영상) 하나에서 컷 편집, 자막 다는 방식(위치·크기·색·테두리·강조 단어·나오는 시간), 효과음이 들어간 곳, 말 사이 공백을 잽니다. 결과를 확인한 뒤 고른 카테고리의 편집법(사람별)에 넣습니다.</p>
    <label>영상<select data-reference-kind><option value="youtube" ${input.kind !== 'local' ? 'selected' : ''}>유튜브 링크</option><option value="local" ${input.kind === 'local' ? 'selected' : ''}>로컬 파일</option></select></label>
    <input data-reference-video value="${escape(input.value || '')}" ${input.kind === 'local' ? 'readonly' : ''} placeholder="${input.kind === 'local' ? '영상 파일을 선택하세요' : 'https://www.youtube.com/watch?v=…'}">
    ${input.kind === 'local' ? '<button type="button" data-action="reference-file">파일 선택</button>' : ''}
    <label>소리 트랙 (첫 트랙 0)<input type="number" min="0" step="1" data-reference-track value="${escape(input.track ?? 0)}"></label>
    <label><input type="checkbox" data-reference-read ${input.read === false ? '' : 'checked'}> 화면의 자막 읽기 (글자 읽기 모델 PP-OCRv5, 한국어)</label>
    <label><input type="checkbox" data-reference-text-download ${input.textDownload ? 'checked' : ''}> 글자 읽기 모델이 없으면 내려받기 (Hugging Face PaddlePaddle, 약 42MB)</label>
    <label>자막 읽는 간격 (초당 장 수)<input type="number" min="0.5" max="5" step="0.5" data-reference-rate value="${escape(input.rate ?? 2)}"></label>
    <label><input type="checkbox" data-reference-sound ${input.sound === false ? '' : 'checked'}> 효과음 종류 비교 (소리 모델 CLAP)</label>
    <label><input type="checkbox" data-reference-sound-download ${input.soundDownload ? 'checked' : ''}> 소리 모델이 없으면 내려받기 (약 600MB)</label>
    <small>학습 작업 폴더는 아래 원본·완성본 비교와 같은 폴더를 씁니다. 받은 유튜브 영상은 측정 뒤 지웁니다. 측정 시간은 영상 길이에 비례하며 CPU에서는 영상 1분에 수 분이 걸릴 수 있습니다.</small>
    <button type="button" class="accent-button" data-action="reference-start">재기 시작</button>
    <p data-reference-message aria-live="polite"></p></section>`;
}

export function referenceJobsHtml(jobs, styles, categories, escape = plain) {
  if (!jobs.length) return '';
  const names = [...new Set([...categories.map(item => item.name), ...styles.map(style => style.category)])];
  return `<section class="panel reference-jobs"><h3>완성 영상 배우기 작업</h3>${jobs.map(job => {
    const result = job.result || {};
    const head = `<p><b>${escape(job.input)}</b> · ${STATUS[job.status] || escape(job.status)}${result.stage && job.status === 'RUNNING' ? ` · ${escape(result.stage)}` : ''}</p>`;
    const error = job.error ? `<p class="modal-error">${escape(job.error)}</p>` : '';
    const buttons = job.status === 'RUNNING' || job.status === 'QUEUED'
      ? (job.execution_owner === 'this_instance' ? `<button type="button" data-reference-cancel="${escape(job.job_id)}">중지</button>` : '')
      : `<button type="button" data-reference-delete="${escape(job.job_id)}">목록에서 지우기</button>`;
    if (job.status !== 'REVIEW_PENDING') return `<div class="reference-job" data-reference-job="${escape(job.job_id)}">${head}${error}${buttons}</div>`;
    const parts = PARTS.filter(([part]) => result[part] !== undefined && result[part] !== null).map(([part, label]) =>
      `<label class="reference-part"><input type="checkbox" data-reference-part="${part}" checked> <b>${label}</b> — ${escape(TEXTS[part](result[part]))}</label>`).join('');
    const limits = (result.limitations || []).length ? `<details><summary>측정의 한계</summary><ul>${result.limitations.map(item => `<li>${escape(item)}</li>`).join('')}</ul></details>` : '';
    return `<div class="reference-job" data-reference-job="${escape(job.job_id)}">${head}
      <p>영상 ${number(result.video?.duration_sec, 0)}초, ${escape(result.video?.width)}×${escape(result.video?.height)} · 측정 ${number(result.timings?.total_sec, 0)}초 걸림</p>
      ${parts}${fontChoiceHtml(result.captions, escape)}${limits}
      <label>넣을 편집법<select data-reference-style><option value="">새 편집법 만들기</option>${styles.map(style => `<option value="${escape(style.style_id)}">${escape(style.category)} / ${escape(style.name)}에 추가</option>`).join('')}</select></label>
      <label>새 편집법 이름<input data-reference-name placeholder="예: ○○님 편집"></label>
      <label>카테고리<input data-reference-category list="reference-categories" placeholder="예: 게임 / 브이로그"></label>
      <datalist id="reference-categories">${names.map(name => `<option value="${escape(name)}">`).join('')}</datalist>
      <button type="button" class="accent-button" data-reference-approve="${escape(job.job_id)}">고른 항목을 편집법에 넣기</button>${buttons}</div>`;
  }).join('')}</section>`;
}

// Fonts the measurement found closest in shape, per caption group: the user may confirm one to use.
export function fontChoiceHtml(captions, escape = plain) {
  const groups = [['speech_captions', '말 자막'], ['other_captions', '화면 자막(리액션·설명)']]
    .filter(([key]) => captions?.[key]?.font_candidates?.candidates?.length);
  if (!groups.length) return '';
  return `<div class="reference-fonts"><p>자막 글꼴 후보 — 설치된 글꼴로 같은 글자를 그려 모양을 비교한 순위입니다. 원본 글꼴을 확정하지 않으니, 맞는 것을 직접 확인하고 고르세요(고르지 않으면 맑은 고딕).</p>${groups.map(([key, label]) => {
    const found = captions[key].font_candidates;
    return `<label>${label} 글꼴 (자막 ${Number(found.measured) || 0}개 비교)<select data-reference-font="${key}"><option value="">고르지 않음</option>${found.candidates.map(item =>
      `<option value="${escape(item.font_name)}">${escape(item.font_name)} · 모양 비슷함 ${number(item.similarity, 2)}</option>`).join('')}</select></label>`;
  }).join('')}</div>`;
}

export function referenceOptions(root) {
  const value = selector => root.querySelector(selector);
  const track = Number(value('[data-reference-track]')?.value ?? 0);
  const rate = Number(value('[data-reference-rate]')?.value ?? 2);
  if (!Number.isInteger(track) || track < 0) throw Error('소리 트랙 번호는 0 이상의 정수로 입력하세요.');
  if (!(rate >= 0.5 && rate <= 5)) throw Error('자막 읽는 간격은 초당 0.5~5장으로 입력하세요.');
  return {audio_track_index: track, caption_sample_fps: rate, read_captions: Boolean(value('[data-reference-read]')?.checked),
    allow_text_model_download: Boolean(value('[data-reference-text-download]')?.checked),
    use_sound_model: Boolean(value('[data-reference-sound]')?.checked),
    allow_sound_model_download: Boolean(value('[data-reference-sound-download]')?.checked)};
}

export function approvalPayload(box) {
  const parts = [...box.querySelectorAll('[data-reference-part]')].filter(input => input.checked).map(input => input.dataset.referencePart);
  if (!parts.length) throw Error('편집법에 넣을 항목을 하나 이상 고르세요.');
  const fonts = Object.fromEntries([...box.querySelectorAll('[data-reference-font]')]
    .filter(select => select.value && parts.includes('captions')).map(select => [select.dataset.referenceFont, select.value]));
  const extra = Object.keys(fonts).length ? {fonts} : {};
  const styleId = box.querySelector('[data-reference-style]')?.value;
  if (styleId) return {target: {style_id: styleId}, parts, ...extra};
  const name = box.querySelector('[data-reference-name]')?.value.trim();
  const category = box.querySelector('[data-reference-category]')?.value.trim();
  if (!name || !category) throw Error('새 편집법의 이름과 카테고리를 입력하세요.');
  return {target: {name, category}, parts, ...extra};
}

export function bindReferenceLearning(root, api, {state, workspace, pickFile, refresh, notify}) {
  const section = root.querySelector('.reference-learning');
  if (section) {
    const message = section.querySelector('[data-reference-message]');
    const kind = section.querySelector('[data-reference-kind]');
    const video = section.querySelector('[data-reference-video]');
    if (kind) kind.onchange = async () => { state.kind = kind.value; state.value = ''; await refresh(); };
    if (video) video.oninput = () => { state.value = video.value; };
    const file = section.querySelector('[data-action="reference-file"]');
    if (file) file.onclick = async () => { const path = await pickFile(); if (path) { state.value = path; video.value = path; } };
    const start = section.querySelector('[data-action="reference-start"]');
    if (start) start.onclick = async () => {
      try {
        if (!video.value.trim()) throw Error(state.kind === 'local' ? '영상 파일을 선택하세요.' : '유튜브 영상 링크를 입력하세요.');
        const options = {...referenceOptions(section), workspace_directory: workspace() || ''};
        await api.startReferenceLearning(video.value.trim(), options);
        notify('완성 영상 재기를 시작했습니다. 진행 상황은 아래 작업 목록에서 볼 수 있습니다.');
        await refresh();
      } catch (error) { message.textContent = error.message; }
    };
  }
  root.querySelectorAll('[data-reference-cancel]').forEach(button => button.onclick = async () => {
    try { await api.cancelReferenceLearning(button.dataset.referenceCancel); await refresh(); } catch (error) { notify(error.message); }
  });
  root.querySelectorAll('[data-reference-delete]').forEach(button => button.onclick = async () => {
    try { await api.deleteReferenceLearning(button.dataset.referenceDelete); await refresh(); } catch (error) { notify(error.message); }
  });
  root.querySelectorAll('[data-reference-approve]').forEach(button => button.onclick = async () => {
    try {
      const payload = approvalPayload(button.closest('[data-reference-job]'));
      const style = await api.approveReferenceLearning(button.dataset.referenceApprove, payload);
      notify(`'${style.category} / ${style.name}' 편집법에 넣었습니다.`);
      await refresh();
    } catch (error) { notify(error.message); }
  });
}

// What the edit did with the learned pause length (backend/pause_tightening.py), per episode.
export function pauseTighteningHtml(record, escape = plain) {
  if (!record || typeof record !== 'object') return '';
  const head = `배운 말 사이 공백: ${number(record.limit_sec, 2)}초보다 긴 공백을 ${number(record.target_sec, 2)}초로 줄임`;
  if (record.applied === false) return `<p class="warning-text">${escape(head)} — ${escape(record.reason || '적용하지 않았습니다.')}</p>`;
  const removed = Array.isArray(record.removed) ? record.removed : [];
  const kept = record.kept_long_pauses || {};
  const notes = [['busy', '공백 안에 다른 소리나 화면 변화가 있는 곳'], ['protected', '화면 근거로 고른 구간'],
    ['short_piece', '자르면 너무 짧은 조각이 남는 곳']]
    .filter(([key]) => Number(kept[key]) > 0).map(([key, label]) => `${label} ${Number(kept[key])}곳`);
  const body = removed.length
    ? `${removed.length}곳, 모두 ${number(record.removed_sec, 1)}초를 뺐습니다(원본 ${removed.slice(0, 6).map(([a, b]) => `${number(a, 1)}–${number(b, 1)}초`).join(', ')}${removed.length > 6 ? ' 등' : ''}).`
    : '줄일 긴 공백이 없었습니다.';
  return `<p>${escape(head)} · ${escape(body)}${notes.length ? escape(` 그대로 둔 긴 공백: ${notes.join(', ')}.`) : ''}</p>`;
}

// What the edit did with the learned cut tempo (backend/pause_tightening.py tempo_episode), per episode.
export function cutTempoHtml(record, escape = plain) {
  if (!record || typeof record !== 'object') return '';
  const head = `배운 컷 템포: 다른 내용으로 넘어가는 컷 분당 ${number(record.learned_cuts_per_minute, 1)}회`;
  if (record.applied === false) return `<p class="warning-text">${escape(head)} — ${escape(record.reason || '적용하지 않았습니다.')}</p>`;
  const added = Array.isArray(record.added) ? record.added : [];
  const change = `이 편집 분당 ${number(record.before_cuts_per_minute, 1)}회` + (added.length
    ? ` → ${number(record.after_cuts_per_minute, 1)}회. 문장 사이 공백 ${added.length}곳에 점프 컷을 더했습니다(모두 ${number(record.removed_sec, 1)}초 뺌, 원본 ${added.slice(0, 6).map(([a, b]) => `${number(a, 1)}–${number(b, 1)}초`).join(', ')}${added.length > 6 ? ' 등' : ''}).`
    : (Number(record.before_cuts) >= Number(record.goal_cuts) ? '로 이미 학습한 템포만큼 자릅니다.' : '. 더한 컷은 없습니다.'));
  return `<p>${escape(head)} · ${escape(change)}${record.reason ? `<br>${escape(record.reason)}` : ''}</p>`;
}

// Pieces zoomed between jump cuts by the learned punch-in tempo (backend/pause_tightening.py punch_in_episode).
export function punchInHtml(record, escape = plain) {
  if (!record || typeof record !== 'object') return '';
  const zoomed = Array.isArray(record.zoomed) ? record.zoomed : [];
  const head = `배운 확대 컷: 화면 크기 바뀜 분당 ${number(record.learned_per_minute, 1)}회, ${number(record.zoom, 2)}배`;
  const body = zoomed.length
    ? `점프 컷 사이 ${zoomed.length}곳을 확대했습니다(원본 ${zoomed.slice(0, 6).map(([a, b]) => `${number(a, 1)}–${number(b, 1)}초`).join(', ')}${zoomed.length > 6 ? ' 등' : ''}, 크기 바뀜 ${Number(record.changes) || 0}번).`
    : '확대할 점프 컷 사이 장면이 없었습니다.';
  return `<p>${escape(head)} · ${escape(body)}${record.reason ? `<br>${escape(record.reason)}` : ''}</p>`;
}

// Reaction/explanation captions the effect planner wrote for one episode (style_edit_plan.screen_captions).
export function screenCaptionPlanHtml(plan, escape = plain) {
  const items = Array.isArray(plan?.screen_captions) ? plan.screen_captions : [];
  const refused = Array.isArray(plan?.screen_captions_refused) ? plan.screen_captions_refused : [];
  if (!items.length && !refused.length) return '';
  const kinds = {reaction: '리액션', explanation: '설명'};
  return `<div class="output-path-label">화면 자막(학습한 리액션·설명 글자)</div>${items.map(item =>
    `<p><b>원본 ${number(item.source_start_sec, 1)}초 · ${escape(kinds[item.kind] || item.kind)}</b> “${escape(item.text)}”<br>${escape(item.reason)}</p>`).join('')}${
    refused.length ? `<p>넣지 않은 화면 자막 ${refused.length}개: ${refused.map(item =>
      `“${escape(item.text || '')}”(${escape(item.why || '')})`).join(', ')}</p>` : ''}${
    plan?.screen_captions_name_check === 'titles_only'
      ? '<p>AI 실행 환경에 형태소 분석기(kiwipiepy)가 없어, 호칭이 붙은 이름(민수님, 지은 언니)만 걸렀습니다. 호칭 없이 쓴 이름은 거르지 못했습니다.</p>' : ''}`;
}
