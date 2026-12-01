import test from 'node:test';
import assert from 'node:assert/strict';
import { bindCategoryManager, bindContentTypePanel, categoryManagerHtml, contentTypePanelHtml, contentTypeSelectHtml,
  parseRulesText, rulesText } from '../src/content-type.js';
import { api } from '../src/api.js';

const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const categories = [{category_id: 'general', name: '일반', description: '', rules: {}, builtin: true, style_count: 0},
  {category_id: 'cooking', name: '요리', description: '조리 과정', rules: {'조리 순서': '순서를 바꾸지 않는다.'}, builtin: true, style_count: 2},
  {category_id: 'c-kids', name: '<키즈>', description: '', rules: {}, builtin: false, style_count: 0}];

test('category select lists auto and every category, and keeps a removed choice visible', () => {
  const html = contentTypeSelectHtml('content-type', categories, 'auto', false, escape);
  assert.match(html, /value="auto" selected>자동 \(AI가 추정\)/);
  assert.match(html, /value="c-kids" >&lt;키즈>/);
  assert.match(contentTypeSelectHtml('x', categories, 'cooking'), /value="cooking" selected>요리/);
  assert.match(contentTypeSelectHtml('x', categories, 'c-gone'), /value="c-gone" selected>지워진 카테고리/);
  for (const name of ['contentCategories', 'createContentCategory', 'updateContentCategory', 'deleteContentCategory',
    'restoreContentCategories', 'contentType', 'setContentType']) assert.equal(typeof api[name], 'function', name);
});

test('rules are edited as one rule per line', () => {
  assert.equal(rulesText({'조리 순서': '바꾸지 않는다.', 안전: '뺀다.'}), '조리 순서: 바꾸지 않는다.\n안전: 뺀다.');
  assert.deepEqual(parseRulesText(' 조리 순서 : 바꾸지 않는다: 절대\r\n\n안전: 뺀다. '), {'조리 순서': '바꾸지 않는다: 절대', 안전: '뺀다.'});
  assert.deepEqual(parseRulesText(''), {});
  assert.throws(() => parseRulesText('콜론 없는 줄'), /항목: 내용/);
  assert.throws(() => parseRulesText('항목:'), /항목: 내용/);
});

test('project panel shows the estimate, the rules it used and the learned styles of that category', () => {
  const html = contentTypePanelHtml({requested: 'auto', categories, resolved: {kind: 'cooking', label: '요리', source: 'ai', confidence: .72,
    reasons: ['<도마>와 칼이 보임'], rules: {'조리 순서': '순서를 바꾸지 않는다.'}}},
  [{name: '○○님 편집', category: '요리'}, {name: '게임 편집', category: '게임'}], escape);
  assert.match(html, /<strong>요리<\/strong> \(AI 추정 · 모델 스스로 매긴 확신 72%\)/);
  assert.match(html, /&lt;도마>와 칼이 보임/);
  assert.match(html, /기획에 쓴 기본 규칙: 조리 순서 — 순서를 바꾸지 않는다\./);
  assert.match(html, /이 카테고리로 학습한 편집법: ○○님 편집 ·/);
  assert.doesNotMatch(html, /게임 편집/);
  assert.match(html, /value="c-kids"/);
  assert.match(contentTypePanelHtml({requested: 'auto', resolved: null, categories}, [], escape), /아직 정해지지 않았습니다/);
});

test('saving the category for the next edit calls the API and names it', async () => {
  const message = {textContent: ''};
  const select = {value: 'cooking'};
  const button = {};
  const panel = {innerHTML: '', textContent: '', querySelector: selector => ({'[data-action="save-content-type"]': button,
    '[data-content-message]': message, '#project-content-type': select})[selector]};
  const calls = [];
  const fakeApi = {contentType: async () => ({requested: 'auto', resolved: null, categories}),
    setContentType: async (id, value) => { calls.push([id, value]); return {requested: value}; }};
  await bindContentTypePanel({querySelector: () => panel}, fakeApi, 'p1', [], escape);
  assert.match(panel.innerHTML, /다음 편집에 이 카테고리 쓰기/);
  await button.onclick();
  assert.deepEqual(calls, [['p1', 'cooking']]);
  assert.match(message.textContent, /'요리' 카테고리로/);
  select.value = 'auto';
  await button.onclick();
  assert.match(message.textContent, /AI가 카테고리를 추정/);
  const failing = {innerHTML: '', textContent: ''};
  await bindContentTypePanel({querySelector: () => failing}, {contentType: async () => { throw new Error('끊김'); }}, 'p1', [], escape);
  assert.match(failing.textContent, /불러오지 못했습니다: 끊김/);
});

test('category manager edits, adds, removes and restores categories', async () => {
  const html = categoryManagerHtml(categories, escape);
  assert.match(html, /요리 · 기본 규칙 1개 · 학습한 편집법 2개 · 기본 목록/);
  assert.match(html, /&lt;키즈> · 기본 규칙 0개 · 학습한 편집법 0개<\/summary>/);
  assert.equal((html.match(/data-category-delete=/g) || []).length, 2);
  assert.match(html, /조리 순서: 순서를 바꾸지 않는다\./);

  const field = values => ({querySelector: selector => ({value: values[selector.match(/"(.+)"/)[1]]})});
  const box = field({name: ' 요리 방송 ', description: '조리 과정', rules: '조리 순서: 바꾸지 않는다.'});
  const newBox = field({name: '키즈', description: '', rules: ''});
  box.dataset = {categoryName: '요리', styleCount: '2'};
  const buttons = {save: {dataset: {categorySave: 'cooking'}, closest: () => box}, remove: {dataset: {categoryDelete: 'c-kids'}},
    add: {}, restore: {}};
  const message = {textContent: ''};
  const section = {querySelector: selector => ({'[data-category-message]': message, '[data-action="add-category"]': buttons.add,
      '[data-action="restore-categories"]': buttons.restore, '[data-category-new]': newBox})[selector],
    querySelectorAll: selector => ({'[data-category-save]': [buttons.save], '[data-category-delete]': [buttons.remove]})[selector] || []};
  const calls = [];
  const changed = [];
  const fakeApi = {
    updateContentCategory: async (id, value) => { calls.push(['update', id, value]); return {category: {name: value.name}, renamed_styles: 2}; },
    deleteContentCategory: async id => { calls.push(['delete', id]); return {deleted: true, reset_projects: 1}; },
    createContentCategory: async value => { calls.push(['create', value]); return {name: value.name}; },
    restoreContentCategories: async () => ({added: 0})};
  let allow = false;
  const asked = [];
  bindCategoryManager({querySelector: () => section}, fakeApi, text => changed.push(text), text => { asked.push(text); return allow; });
  await buttons.save.onclick();
  assert.equal(calls.length, 0);
  assert.match(asked[0], /편집법 2개의 카테고리도 새 이름으로/);
  await buttons.remove.onclick();
  assert.equal(calls.length, 0);
  allow = true;
  await buttons.save.onclick();
  assert.deepEqual(calls[0], ['update', 'cooking', {name: '요리 방송', description: '조리 과정', rules: {'조리 순서': '바꾸지 않는다.'}}]);
  assert.match(changed[0], /편집법 2개도 새 이름으로/);
  await buttons.remove.onclick();
  assert.match(changed[1], /프로젝트 1개는 자동/);
  await buttons.add.onclick();
  assert.deepEqual(calls[2], ['create', {name: '키즈', description: '', rules: {}}]);
  await buttons.restore.onclick();
  assert.match(changed[3], /다시 넣을 기본 카테고리가 없습니다/);
  box.querySelector = selector => ({value: selector.includes('rules') ? '잘못된 줄' : 'x'});
  await buttons.save.onclick();
  assert.match(message.textContent, /항목: 내용/);
  assert.equal(changed.length, 4);
});
