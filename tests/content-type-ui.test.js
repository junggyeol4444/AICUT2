import test from 'node:test';
import assert from 'node:assert/strict';
import { CONTENT_KINDS, STYLE_CATEGORIES, bindContentTypePanel, contentTypePanelHtml, contentTypeSelectHtml } from '../src/content-type.js';
import { api } from '../src/api.js';

const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');

test('kind select offers auto and the four kinds, and categories match the kind labels', () => {
  const html = contentTypeSelectHtml('content-type');
  assert.deepEqual(CONTENT_KINDS.map(([kind]) => kind), ['auto', 'game', 'vlog', 'asmr', 'general']);
  assert.match(html, /value="auto" selected/);
  assert.match(contentTypeSelectHtml('x', 'asmr'), /value="asmr" selected>ASMR/);
  assert.deepEqual(STYLE_CATEGORIES, CONTENT_KINDS.slice(1).map(([, label]) => label));
  assert.equal(typeof api.contentType, 'function');
  assert.equal(typeof api.setContentType, 'function');
});

test('panel shows the estimate with its reasons and the learned styles of that kind', () => {
  const html = contentTypePanelHtml({requested: 'auto', resolved: {kind: 'game', label: '게임', source: 'ai', confidence: .72,
    reasons: ['<체력 바>가 보임']}}, [{name: '○○님 편집', category: '게임'}, {name: '브이로그 편집', category: '브이로그'}], escape);
  assert.match(html, /<strong>게임<\/strong> \(AI 추정 · 모델 스스로 매긴 확신 72%\)/);
  assert.match(html, /&lt;체력 바>가 보임/);
  assert.match(html, /이 종류로 학습한 편집법: ○○님 편집 ·/);
  assert.doesNotMatch(html, /브이로그 편집/);
  assert.match(contentTypePanelHtml({requested: 'vlog', resolved: null}, [], escape), /아직 정해지지 않았습니다/);
});

test('saving the kind for the next edit calls the API and reports it', async () => {
  const message = {textContent: ''};
  const select = {value: 'vlog'};
  const button = {};
  const panel = {innerHTML: '', textContent: '', querySelector: selector => ({'[data-action="save-content-type"]': button,
    '[data-content-message]': message, '#project-content-type': select})[selector]};
  const calls = [];
  const fakeApi = {contentType: async id => ({requested: 'auto', resolved: null, id}),
    setContentType: async (id, kind) => { calls.push([id, kind]); return {requested: kind}; }};
  await bindContentTypePanel({querySelector: () => panel}, fakeApi, 'p1', [], escape);
  assert.match(panel.innerHTML, /다음 편집에 이 종류 쓰기/);
  await button.onclick();
  assert.deepEqual(calls, [['p1', 'vlog']]);
  assert.match(message.textContent, /'브이로그' 규칙으로/);
  select.value = 'auto';
  await button.onclick();
  assert.match(message.textContent, /AI가 종류를 추정/);
  const failing = {innerHTML: '', textContent: ''};
  await bindContentTypePanel({querySelector: () => failing}, {contentType: async () => { throw new Error('끊김'); }}, 'p1', [], escape);
  assert.match(failing.textContent, /불러오지 못했습니다: 끊김/);
});
