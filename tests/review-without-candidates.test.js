import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

// Exercise the desktop page renderer with its surrounding panels substituted.
// Loading the whole entry point would also attach global navigation and start polling the server.
const entry = readFileSync(new URL('../src/main.js', import.meta.url), 'utf8');
const reviewView = entry.match(/^function reviewView\(\) \{[\s\S]*?^\}/m)[0];

function render(episodes, reviewTab) {
  const state = {episodes,reviewTab,selectedProject:'p',memoryDetails:new Set(),memoryEvidence:new Map()};
  return runInNewContext(reviewView + '\nreviewView()', {
    state, projects:()=>[{id:'p',file:'방송.mkv'}], candidates:()=>[],
    pageHeader:(section,title,description,actions='')=>[title,description,actions].join(' '),
    pipeline:()=>'',broadcastMemoryHtml:()=>'',escapeHtml:String,formatDuration:String,
    outputPanel:()=>'<article>저장된 영상 재생</article>',
  });
}

test('an episode without discovery candidates remains reachable, and its candidates tab allows evaluation', () => {
  const episodes = [{episode_id:'e',render_status:'COMPLETE',output_mp4_path:'output.mp4'}];
  assert.match(render(episodes,'output'), /저장된 영상 재생/);
  const candidates = render(episodes,'candidates');
  assert.match(candidates, /data-review-tab="output"/);
  assert.match(candidates, /현재 발견된 콘텐츠 후보가 없습니다/);
  assert.match(candidates, /data-evaluate-discovery="p"/);
  const empty = render([],'output');
  assert.match(empty, /data-evaluate-discovery="p"/);
  assert.doesNotMatch(empty, /저장된 영상 재생/);
});
