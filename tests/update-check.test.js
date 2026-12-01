import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { updatePanelHtml, updateResultHtml, startupUpdateNotice } from '../src/update-check.js';

const { parseRepository, compareVersions, checkForUpdate, releasePage } = createRequire(import.meta.url)('../desktop/update.cjs');
const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');

function fakeFetch(status, body) {
  const calls = [];
  const request = async (url, options) => { calls.push([url, options]); return {status, ok: status >= 200 && status < 300, json: async () => body}; };
  return {calls, request};
}

test('repository and version parsing', () => {
  assert.equal(parseRepository(' https://github.com/junggyeol4444/AICUT2.git '), 'junggyeol4444/AICUT2');
  assert.throws(() => parseRepository('junggyeol4444'), /owner\/repo/);
  assert.throws(() => parseRepository('a/b/c'), /owner\/repo/);
  assert.equal(compareVersions('v1.2.0', '1.1.9'), 1);
  assert.equal(compareVersions('1.0.0', '1.0.0'), 0);
  assert.equal(compareVersions('1.0.0-beta', '1.0.0'), -1);
  assert.equal(compareVersions('1.0.10', '1.0.9'), 1);
  assert.equal(compareVersions('latest', '1.0.0'), null);
  assert.equal(releasePage('o/r', 'https://github.com/o/r/releases/tag/v2.0.0'), 'https://github.com/o/r/releases/tag/v2.0.0');
  assert.throws(() => releasePage('o/r', 'https://github.com/other/r/releases/tag/v2'), /릴리스 주소/);
  assert.throws(() => releasePage('o/r', 'https://evil.example/o/r/releases/x'), /릴리스 주소/);
});

test('a newer release is reported with its page; nothing is downloaded', async () => {
  const {calls, request} = fakeFetch(200, {tag_name:'v1.1.0', name:'1.1', html_url:'https://github.com/o/r/releases/tag/v1.1.0',
    body:'<변경>', published_at:'2026-12-01T00:00:00Z', assets:[{name:'AICUT.zip', size:10485760, browser_download_url:'https://x'}]});
  const result = await checkForUpdate({repository:'o/r', current:'1.0.0', fetch:request});
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'https://api.github.com/repos/o/r/releases/latest');
  assert.deepEqual([result.newer, result.latest, result.assets], [true, '1.1.0', [{name:'AICUT.zip', size:10485760}]]);
  const html = updateResultHtml(result, escape);
  assert.match(html, /새 버전 1\.1\.0/);
  assert.match(html, /&lt;변경>/);
  assert.match(html, /AICUT\.zip \(10\.0 MB\)/);
  const same = await checkForUpdate({repository:'o/r', current:'1.1.0', fetch:fakeFetch(200, {tag_name:'1.1.0', html_url:'https://github.com/o/r/releases/tag/1.1.0'}).request});
  assert.equal(same.newer, false);
  assert.match(updateResultHtml(same, escape), /새 버전이 없습니다/);
});

test('missing releases, rate limits and odd tags give a reason instead of a guess', async () => {
  await assert.rejects(checkForUpdate({repository:'o/r', current:'1.0.0', fetch:fakeFetch(404, {}).request}), /비공개 저장소/);
  await assert.rejects(checkForUpdate({repository:'o/r', current:'1.0.0', fetch:fakeFetch(403, {}).request}), /한도/);
  await assert.rejects(checkForUpdate({repository:'o/r', current:'1.0.0', fetch:fakeFetch(200, {tag_name:'nightly', html_url:'https://github.com/o/r/releases/tag/nightly'}).request}), /x\.y\.z/);
});

test('start-up check runs only when the user turned it on', async () => {
  let checks = 0;
  const desktop = settings => ({updateSettings: async () => settings, checkUpdate: async () => { checks++; return {newer:true, latest:'2.0.0'}; }});
  assert.equal(await startupUpdateNotice(desktop({repository:'o/r', check_on_start:false})), null);
  assert.equal(await startupUpdateNotice(desktop({repository:'', check_on_start:true})), null);
  assert.equal(checks, 0);
  assert.match(await startupUpdateNotice(desktop({repository:'o/r', check_on_start:true})), /2\.0\.0/);
  assert.equal(checks, 1);
  assert.match(updatePanelHtml({repository:'<o>/r', check_on_start:true}, escape), /value="&lt;o>\/r"/);
  assert.match(updatePanelHtml(undefined, escape), /placeholder="예: junggyeol4444\/AICUT2"/);
});
