import test from 'node:test';
import assert from 'node:assert/strict';
import { approvalPayload, bindReferenceLearning, captionsText, cutsText, effectsText, referenceFormHtml, referenceJobsHtml,
  referenceOptions, speechText } from '../src/reference-learning.js';
import { api } from '../src/api.js';

const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');

const result = {
  video: {duration_sec: 600, width: 1920, height: 1080}, timings: {total_sec: 420},
  cuts: {cuts_per_minute: 14.2, shot_length_sec: {median: 3.1, p10: 0.8, p90: 9.4}, per_minute: {hard: 9, jump: 4.2, punch_in: 1},
    punch_in_zoom: {median: 1.3}},
  captions: {transcript_available: true, speech_covered_share: 0.92, fixed_text: [{text: '채널 로고'}],
    speech_captions: {count: 120, per_minute: 12, band: 'bottom', bottom_margin: 0.07, glyph_height_ratio: 0.045,
      characters: {median: 11}, duration_sec: {median: 2.4}, characters_per_sec: 4.6,
      look: {kind: 'outline', fill_color: '#FFFFFF', outline_color: '#000000', outline_px: 4},
      emphasis: {share: 0.25, colors: {'#FFFF00': 20}, examples: ['진짜', '대박']}, start_after_speech_sec: {median: 0.12}},
    other_captions: {count: 8, per_minute: 0.8, band: 'top', bottom_margin: 0.8, glyph_height_ratio: 0.08, characters: {median: 3},
      duration_sec: {median: 1.5}, characters_per_sec: 2, look: {kind: 'box', fill_color: '#000000', box_color: '#FFFF00'},
      emphasis: {share: 0}}},
  speech: {pause_sec: {median: 0.18, p90: 0.42}, long_pause_share: 0.04, cuts_inside_words_share: 0.1},
  sound_effects: {count: 30, per_minute: 3, at_cut_share: 0.4, at_caption_share: 0.3, during_speech_share: 0.5,
    kinds: {'휘익(바람 가르는 소리)': 12}, sudden_sounds: 400},
  limitations: ['<한계>'],
};

test('measured numbers read as Korean sentences', () => {
  assert.match(cutsText(result.cuts), /컷 14\.2회\/분, 장면 길이 중간 3\.1초/);
  assert.match(cutsText(result.cuts), /점프 컷 4\.2회\/분, 확대 컷 1회\/분\. 확대 컷 배율 중간 1\.3배/);
  const captions = captionsText(result.captions);
  assert.match(captions, /말 자막: 120개 \(12개\/분\), 화면 아래쪽 \(아래 여백 7%\), 글자 높이 화면의 4\.5%/);
  assert.match(captions, /#FFFFFF 글자에 #000000 테두리 4px\. 강조 단어가 있는 자막 25% \(색 #FFFF00; 예: 진짜, 대박\)\. 말보다 0\.12초 늦게 나옴/);
  assert.match(captions, /그 밖의 자막: 8개 .* #000000 글자에 #FFFF00 상자/);
  assert.match(captions, /계속 떠 있는 글자\(로고 등\): 채널 로고/);
  assert.match(speechText(result.speech), /말 사이 공백 중간 0\.18초 .* 0\.5초 넘는 공백 4%\. 컷 가운데 말하는 도중에 자른 비율 10%/);
  assert.match(effectsText(result.sound_effects), /효과음 30개 \(3개\/분\): 컷에 맞춘 것 40%, 자막이 나올 때 30%, 말하는 도중 50%\. 비슷한 소리\(모델 추정\): 휘익/);
  assert.match(effectsText({count: 0, sudden_sounds: 5}), /효과음으로 보이는 소리가 없었습니다 \(갑자기 커진 소리 5곳 중\)/);
  assert.match(speechText(null), /재지 않았습니다/);
});

test('form, jobs and review render with escaping and the review lists only measured parts', () => {
  assert.match(referenceFormHtml({kind: 'youtube'}), /유튜브 링크/);
  assert.match(referenceFormHtml({kind: 'local', value: 'C:\\a.mp4'}), /data-action="reference-file"/);
  const jobs = [{job_id: 'j1', input: 'https://www.youtube.com/watch?v=abcdefghijk', status: 'REVIEW_PENDING', result: {...result, speech: null}},
    {job_id: 'j2', input: '<b>', status: 'RUNNING', result: {stage: '자막 읽는 중 40%'}, execution_owner: 'this_instance'},
    {job_id: 'j3', input: 'x.mp4', status: 'FAILED', error: '모델 없음', result: {}}];
  const html = referenceJobsHtml(jobs, [{style_id: 's1', name: '○○님', category: '게임'}], [{name: '요리'}], escape);
  assert.match(html, /data-reference-part="cuts" checked/);
  assert.doesNotMatch(html, /data-reference-part="speech"/);
  assert.match(html, /&lt;한계>/);
  assert.match(html, /게임 \/ ○○님에 추가/);
  assert.match(html, /<option value="요리">/);
  assert.match(html, /&lt;b><\/b> · 재는 중 · 자막 읽는 중 40%/);
  assert.match(html, /data-reference-cancel="j2"/);
  assert.match(html, /모델 없음/);
  assert.equal(referenceJobsHtml([], [], []), '');
  for (const name of ['referenceLearningJobs', 'startReferenceLearning', 'cancelReferenceLearning', 'approveReferenceLearning',
    'deleteReferenceLearning']) assert.equal(typeof api[name], 'function', name);
});

const field = values => ({querySelector: selector => {
  const key = selector.match(/\[([^\]]+)\]/)[1];
  return key in values ? values[key] : null;
}, querySelectorAll: selector => values[selector] || []});

test('options and approval payload check what the user entered', () => {
  const form = field({'data-reference-track': {value: '1'}, 'data-reference-rate': {value: '2.5'}, 'data-reference-read': {checked: true},
    'data-reference-text-download': {checked: true}, 'data-reference-sound': {checked: false}, 'data-reference-sound-download': {checked: false}});
  assert.deepEqual(referenceOptions(form), {audio_track_index: 1, caption_sample_fps: 2.5, read_captions: true,
    allow_text_model_download: true, use_sound_model: false, allow_sound_model_download: false});
  assert.throws(() => referenceOptions(field({'data-reference-track': {value: '-1'}})), /0 이상/);
  assert.throws(() => referenceOptions(field({'data-reference-rate': {value: '9'}})), /0\.5~5/);
  const parts = [{checked: true, dataset: {referencePart: 'cuts'}}, {checked: false, dataset: {referencePart: 'speech'}}];
  assert.deepEqual(approvalPayload(field({'[data-reference-part]': parts, 'data-reference-style': {value: 's1'}})),
    {target: {style_id: 's1'}, parts: ['cuts']});
  assert.deepEqual(approvalPayload(field({'[data-reference-part]': parts, 'data-reference-style': {value: ''},
    'data-reference-name': {value: ' ○○님 '}, 'data-reference-category': {value: '게임'}})), {target: {name: '○○님', category: '게임'}, parts: ['cuts']});
  assert.throws(() => approvalPayload(field({'[data-reference-part]': parts, 'data-reference-style': {value: ''}})), /이름과 카테고리/);
  assert.throws(() => approvalPayload(field({'[data-reference-part]': []})), /하나 이상/);
});

test('buttons start, approve and cancel through the API', async () => {
  const calls = [];
  const notes = [];
  const message = {textContent: ''};
  const video = {value: ' https://youtu.be/abcdefghijk '};
  const start = {};
  const section = {querySelector: selector => ({'[data-reference-message]': message, '[data-reference-kind]': null,
    '[data-reference-video]': video, '[data-action="reference-file"]': null, '[data-action="reference-start"]': start,
    '[data-reference-track]': {value: '0'}, '[data-reference-rate]': {value: '2'}, '[data-reference-read]': {checked: true},
    '[data-reference-text-download]': {checked: false}, '[data-reference-sound]': {checked: true},
    '[data-reference-sound-download]': {checked: false}})[selector] ?? null};
  const box = field({'[data-reference-part]': [{checked: true, dataset: {referencePart: 'captions'}}], 'data-reference-style': {value: 's1'}});
  const approve = {dataset: {referenceApprove: 'j1'}, closest: () => box};
  const cancel = {dataset: {referenceCancel: 'j2'}};
  const root = {querySelector: selector => selector === '.reference-learning' ? section : null,
    querySelectorAll: selector => ({'[data-reference-approve]': [approve], '[data-reference-cancel]': [cancel], '[data-reference-delete]': []})[selector] || []};
  const fakeApi = {
    startReferenceLearning: async (input, options) => { calls.push(['start', input, options]); return {job_id: 'j9'}; },
    approveReferenceLearning: async (id, payload) => { calls.push(['approve', id, payload]); return {name: '○○님', category: '게임'}; },
    cancelReferenceLearning: async id => { calls.push(['cancel', id]); return {}; }};
  let refreshed = 0;
  bindReferenceLearning(root, fakeApi, {state: {kind: 'youtube'}, workspace: () => 'D:\\work', pickFile: async () => null,
    refresh: async () => { refreshed += 1; }, notify: text => notes.push(text)});
  await start.onclick();
  assert.deepEqual(calls[0], ['start', 'https://youtu.be/abcdefghijk', {audio_track_index: 0, caption_sample_fps: 2, read_captions: true,
    allow_text_model_download: false, use_sound_model: true, allow_sound_model_download: false, workspace_directory: 'D:\\work'}]);
  await approve.onclick();
  assert.deepEqual(calls[1], ['approve', 'j1', {target: {style_id: 's1'}, parts: ['captions']}]);
  assert.match(notes.at(-1), /'게임 \/ ○○님' 편집법에 넣었습니다/);
  await cancel.onclick();
  assert.deepEqual(calls[2], ['cancel', 'j2']);
  assert.equal(refreshed, 3);
  video.value = '';
  await start.onclick();
  assert.match(message.textContent, /유튜브 영상 링크를 입력/);
});

test('style editor lists the measured videos, what they change, and a remove button', async () => {
  const { referenceVideosHtml } = await import('../src/style-library.js');
  const style = {style_id: 's1', reference_application: ['완성 영상 1개에서 잰 값의 <중간값>을 씁니다.'],
    reference_learning: [{job_id: 'j1', source: {value: 'https://youtu.be/x'}, measured_at: '2026-12-02T01:00:00', parts: {cuts: {}, captions: {}}}]};
  const html = referenceVideosHtml(style, escape);
  assert.match(html, /완성 영상에서 배운 값 \(영상 1개\)/);
  assert.match(html, /&lt;중간값>/);
  assert.match(html, /https:\/\/youtu\.be\/x · 2026-12-02 · 컷 편집, 자막/);
  assert.match(html, /data-remove-reference="s1" data-reference-job="j1"/);
  assert.equal(referenceVideosHtml({style_id: 's2'}, escape), '');
  assert.equal(typeof api.removeReferenceVideo, 'function');
});

test('pause tightening note says what was shortened and what was kept', async () => {
  const { pauseTighteningHtml } = await import('../src/reference-learning.js');
  const html = pauseTighteningHtml({applied: true, target_sec: 0.2, limit_sec: 0.45, removed: [[11.1, 12.5], [14.7, 15.9]],
    removed_sec: 2.6, kept_long_pauses: {busy: 1, protected: 0, short_piece: 2}});
  assert.match(html, /0\.45초보다 긴 공백을 0\.2초로/);
  assert.match(html, /2곳, 모두 2\.6초/);
  assert.match(html, /11\.1–12\.5초/);
  assert.match(html, /다른 소리나 화면 변화가 있는 곳 1곳/);
  assert.doesNotMatch(html, /화면 근거로 고른 구간/);
  assert.match(pauseTighteningHtml({applied: false, target_sec: 0.2, limit_sec: 0.45, reason: '재지 않아 <줄이지 않음>'}),
    /warning-text.*&lt;줄이지 않음/);
  assert.equal(pauseTighteningHtml(undefined), '');
});

test('caption entrance is described with how many captions showed it', async () => {
  const { entranceText, captionsText } = await import('../src/reference-learning.js');
  const text = entranceText({kind: 'pop', share: 0.9, measured: 10, kinds: {pop: 9, none: 1}, duration_sec: 0.2, start_scale: 0.52});
  assert.match(text, /작게 시작해 커지며\(팝\) \(0\.2초, 시작 크기 52%\)/);
  assert.match(text, /잰 자막 10개 중 90%/);
  assert.match(text, /효과 없이 바로 1/);
  assert.equal(entranceText(null), '');
  assert.match(captionsText({speech_captions: {count: 3, per_minute: 2, band: 'bottom', look: {}, emphasis: {},
    entrance: {kind: 'slide_up', share: 1, measured: 3, kinds: {slide_up: 3}, duration_sec: 0.3, shift_frame_ratio: 0.04}}}),
    /아래에서 올라오며 \(0\.3초, 화면 높이의 4% 이동\)/);
});

test('planned screen captions are listed with their source time and reason', async () => {
  const { screenCaptionPlanHtml } = await import('../src/reference-learning.js');
  const html = screenCaptionPlanHtml({screen_captions: [{text: '헉! <놀람>', kind: 'reaction', source_start_sec: 12.34, reason: '갑자기 나타남'}]});
  assert.match(html, /원본 12\.3초 · 리액션/);
  assert.match(html, /헉! &lt;놀람>/);
  assert.match(html, /갑자기 나타남/);
  assert.equal(screenCaptionPlanHtml({}), '');
  assert.match(screenCaptionPlanHtml({screen_captions_refused: [{text: '레벨 5', why: '그 컷의 대사·화면 설명에 없는 숫자·영어 낱말'}]}),
    /넣지 않은 화면 자막 1개: “레벨 5”\(그 컷의 대사·화면 설명에 없는 숫자·영어 낱말\)/);
});

test('cut tempo record shows the learned rate, the change and the jump cuts added', async () => {
  const { cutTempoHtml } = await import('../src/reference-learning.js');
  const html = cutTempoHtml({applied: true, learned_cuts_per_minute: 6, before_cuts: 0, before_cuts_per_minute: 0,
    goal_cuts: 3, after_cuts: 3, after_cuts_per_minute: 6.25, removed_sec: 1.2,
    added: [[8.45, 8.85], [14.45, 14.85], [23.45, 23.85]]});
  assert.match(html, /배운 컷 템포: 다른 내용으로 넘어가는 컷 분당 6회/);
  assert.match(html, /이 편집 분당 0회 → 6\.3회\. 문장 사이 공백 3곳에 점프 컷을 더했습니다\(모두 1\.2초 뺌, 원본 8\.4–8\.8초, 14\.4–14\.8초, 23\.4–23\.9초\)/);
  assert.match(cutTempoHtml({applied: true, learned_cuts_per_minute: 6, before_cuts: 4, goal_cuts: 3, before_cuts_per_minute: 8, added: []}),
    /이 편집 분당 8회로 이미 학습한 템포만큼 자릅니다/);
  assert.match(cutTempoHtml({applied: true, learned_cuts_per_minute: 6, before_cuts: 0, goal_cuts: 3, before_cuts_per_minute: 0, added: [],
    reason: '학습한 영상보다 컷이 적습니다'}), /더한 컷은 없습니다\.<br>학습한 영상보다 컷이 적습니다/);
  assert.match(cutTempoHtml({applied: false, learned_cuts_per_minute: 6, reason: '재지 않아'}), /warning-text.*재지 않아/);
  assert.equal(cutTempoHtml(null), '');
});

test('typing entrances are named with their speed and can be chosen in the style editor', async () => {
  const { entranceText } = await import('../src/reference-learning.js');
  assert.match(entranceText({kind: 'typing', measured: 5, share: 0.8, duration_sec: 0.6, chars_per_sec: 14.2, kinds: {typing: 4, none: 1}}),
    /등장: 한 글자씩 나타나며\(타자\) \(0\.6초, 초당 14\.2자\) — 잰 자막 5개 중 80%/);
  const { styleEditorHtml } = await import('../src/style-library.js');
  const html = styleEditorHtml({style_id: 's', name: 'n', category: 'c', subtitle_style: {animation: 'typing', typing_cps: 12}},
    {}, value => String(value));
  assert.match(html, /<option value="typing" selected>한 글자씩 나타나기\(타자, 초당 글자 수 필요\)<\/option>/);
  assert.match(html, /타자 속도\(초당 글자 수\)<input type="number" step="any" data-editor-subtitle="typing_cps" value="12">/);
});

test('punch-in record shows the learned rate, the zoom and the zoomed pieces', async () => {
  const { punchInHtml } = await import('../src/reference-learning.js');
  const html = punchInHtml({learned_per_minute: 4, zoom: 1.25, goal_changes: 4, changes: 4, zoomed: [[10.4, 20], [110.5, 115]]});
  assert.match(html, /배운 확대 컷: 화면 크기 바뀜 분당 4회, 1\.25배 · 점프 컷 사이 2곳을 확대했습니다\(원본 10\.4–20초, 110\.5–115초, 크기 바뀜 4번\)/);
  assert.match(punchInHtml({learned_per_minute: 6, zoom: 1.3, changes: 0, zoomed: [], reason: '확대가 적습니다'}),
    /확대할 점프 컷 사이 장면이 없었습니다\.<br>확대가 적습니다/);
  assert.equal(punchInHtml(undefined), '');
});

test('font candidates are offered per caption group and a confirmed one goes with the approval', async () => {
  const { fontChoiceHtml } = await import('../src/reference-learning.js');
  const captions = {speech_captions: {font_candidates: {measured: 3, candidates: [
    {font_name: 'Noto Sans CJK JP Bold', similarity: 0.62}, {font_name: '맑은 고딕 Bold', similarity: 0.55}]}},
    other_captions: {font_candidates: {measured: 0, candidates: []}}};
  const html = fontChoiceHtml(captions);
  assert.match(html, /말 자막 글꼴 \(자막 3개 비교\)<select data-reference-font="speech_captions"><option value="">고르지 않음<\/option><option value="Noto Sans CJK JP Bold">Noto Sans CJK JP Bold · 모양 비슷함 0\.62<\/option>/);
  assert.doesNotMatch(html, /other_captions/);
  assert.equal(fontChoiceHtml({}), '');
  const parts = [{checked: true, dataset: {referencePart: 'captions'}}];
  const fonts = [{value: 'Noto Sans CJK JP Bold', dataset: {referenceFont: 'speech_captions'}}, {value: '', dataset: {referenceFont: 'other_captions'}}];
  assert.deepEqual(approvalPayload(field({'[data-reference-part]': parts, '[data-reference-font]': fonts, 'data-reference-style': {value: 's1'}})),
    {target: {style_id: 's1'}, parts: ['captions'], fonts: {speech_captions: 'Noto Sans CJK JP Bold'}});
  // Without the captions part a chosen font is not sent.
  const cuts = [{checked: true, dataset: {referencePart: 'cuts'}}];
  assert.deepEqual(approvalPayload(field({'[data-reference-part]': cuts, '[data-reference-font]': fonts, 'data-reference-style': {value: 's1'}})),
    {target: {style_id: 's1'}, parts: ['cuts']});
});

test('screen captions say when only titled names could be checked', async () => {
  const { screenCaptionPlanHtml } = await import('../src/reference-learning.js');
  const item = {text: '헉!', kind: 'reaction', source_start_sec: 1, reason: '놀람'};
  assert.match(screenCaptionPlanHtml({screen_captions: [item], screen_captions_name_check: 'titles_only'}),
    /형태소 분석기\(kiwipiepy\)가 없어/);
  assert.doesNotMatch(screenCaptionPlanHtml({screen_captions: [item], screen_captions_name_check: 'proper_nouns'}),
    /kiwipiepy/);
});

test('turned and shaking entrances are named with their size and can be chosen in the style editor', async () => {
  const { entranceText } = await import('../src/reference-learning.js');
  assert.match(entranceText({kind: 'rotate', measured: 4, share: 1, duration_sec: 0.3, start_degrees: -25, kinds: {rotate: 4}}),
    /등장: 기울어진 채 나와 바로 서며\(회전\) \(0\.3초, 시작 각도 25도\)/);
  assert.match(entranceText({kind: 'shake', measured: 4, share: 1, duration_sec: 0.5, shake_frame_ratio: 0.0104, shake_hz: 6,
    kinds: {shake: 4}}), /등장: 좌우로 흔들리다 멈추며\(흔들림\) \(0\.5초, 폭 화면 너비의 1%, 초당 6번\)/);
  const { styleEditorHtml } = await import('../src/style-library.js');
  const html = styleEditorHtml({style_id: 's', name: 'n', category: 'c',
    subtitle_style: {animation: 'shake', shake_px: 20, shake_hz: 6, rotate_degrees: 0}}, {}, value => String(value));
  assert.match(html, /<option value="shake" selected>흔들리다 멈추기/);
  assert.match(html, /<option value="slide_down" >위에서 내려오기/);
  assert.match(html, /흔들림 폭\(px\)<input type="number" step="any" data-editor-subtitle="shake_px" value="20">/);
  assert.match(html, /회전 시작 각도\(도, \+는 시계 반대 방향\)<input/);
});

test('a caption growing while it turns and a shake up and down are named and kept by the style editor', async () => {
  const { entranceText } = await import('../src/reference-learning.js');
  assert.match(entranceText({kind: 'pop_rotate', measured: 3, share: 1, duration_sec: 0.4, start_scale: 0.5, start_degrees: -35,
    kinds: {pop_rotate: 3}}), /등장: 작고 기울어진 채 커지며 바로 서며\(팝\+회전\) \(0\.4초, 시작 크기 50%, 시작 각도 35도\)/);
  assert.match(entranceText({kind: 'shake_vertical', measured: 3, share: 1, duration_sec: 0.5, shake_frame_ratio: 0.019,
    shake_hz: 6, kinds: {shake_vertical: 3}}), /등장: 위아래로 흔들리다 멈추며\(흔들림\) \(0\.5초, 폭 화면 높이의 1\.9%, 초당 6번\)/);
  const { styleEditorHtml, styleEditorPayload } = await import('../src/style-library.js');
  const html = styleEditorHtml({style_id: 's', name: 'n', category: 'c',
    subtitle_style: {animation: 'shake', shake_px: 20, shake_hz: 6, shake_axis: 'y'}}, {}, value => String(value));
  assert.match(html, /<option value="pop_rotate" >작고 기울어진 채 커지며 바로 서기/);
  assert.match(html, /흔들림 방향<select data-editor-subtitle-shake-axis><option value="x" >좌우<\/option><option value="y" selected>위아래/);
  const field = (value, extra = {}) => ({value, dataset: {}, ...extra});
  const panel = animation => {
    const one = {'[data-editor-name]': field('n'), '[data-editor-category]': field('c'),
      '[data-editor-subtitle-enabled]': {checked: true}, '[data-editor-subtitle-animation]': field(animation),
      '[data-editor-subtitle-shake-axis]': field('y'), '[data-editor-bgm]': field('')};
    const all = {'[data-editor-subtitle]': [field('20', {type: 'number', dataset: {editorSubtitle: 'shake_px'}}),
      field('6', {type: 'number', dataset: {editorSubtitle: 'shake_hz'}})]};
    return {querySelector: selector => one[selector] ?? null, querySelectorAll: selector => all[selector] ?? []};
  };
  const shaking = styleEditorPayload(panel('shake')).subtitle_style;
  assert.deepEqual([shaking.animation, shaking.shake_axis, shaking.shake_px], ['shake', 'y', 20]);
  assert.equal('shake_axis' in styleEditorPayload(panel('pop_rotate')).subtitle_style, false);
  assert.equal('shake_axis' in styleEditorPayload(panel('none')).subtitle_style, false);
});
