import test from 'node:test';
import assert from 'node:assert/strict';
import { soundRows, soundEffectsPayload, soundEffectPlanHtml } from '../src/sound-effects.js';
import { captureLearningDrafts, restoreLearningDrafts } from '../src/learning-drafts.js';

const sound={name:'반응 <소리>',description:'놀라는 순간',path:'E:/내 효과음.wav',gain_db:'-6'};
const fields=()=>Object.entries(sound).map(([key,value])=>({tagName:'INPUT',type:'text',id:'',name:'',className:'',readOnly:false,
  dataset:{soundField:key,soundIndex:'0'},value,checked:false}));
test('sound files and usage survive refresh as editable rows',()=>{
  const inputs=fields(),container={innerHTML:''}, row={querySelectorAll:()=>inputs};
  const panel={tagName:'DETAILS',open:true,dataset:{styleEditor:'example'},
    querySelector:s=>s==='[data-sound-effects]'?container:null,
    querySelectorAll:s=>s==='details'?[]:s==='[data-sound-row]'?[row]:inputs};
  const root={querySelectorAll:()=>[panel]}, drafts=new Map();
  captureLearningDrafts(root,drafts);
  for(const input of inputs)input.value='';
  restoreLearningDrafts(root,drafts);
  assert.match(container.innerHTML,/E:\/내 효과음.wav/);
  assert.deepEqual(soundEffectsPayload(panel),[{...sound,gain_db:-6}]);
});
test('sound names and model reasons are escaped; missing usage is rejected',()=>{
  assert.match(soundRows([sound]),/반응 &lt;소리&gt;/);
  const html=soundEffectPlanHtml({sound_effect_cues:[{name:'<script>',reason:'<img>',start_sec:2,end_sec:3}]});
  assert.ok(!html.includes('<script>')&&!html.includes('<img>'));
  const inputs=fields();inputs.find(e=>e.dataset.soundField==='description').value='';
  assert.throws(()=>soundEffectsPayload({querySelectorAll:()=>[{querySelectorAll:()=>inputs}]}),/사용할 상황/);
});

test('a sound effect that comes with a screen caption says so', async () => {
  const { soundEffectPlanHtml } = await import('../src/sound-effects.js');
  const html = soundEffectPlanHtml({sound_effect_cues: [
    {name: '뿅', start_sec: 1, end_sec: 1.4, reason: '다람쥐 등장', with_screen_caption: '헉!'},
    {name: '뿅', start_sec: 5, end_sec: 5.4, reason: '레벨'}]});
  assert.match(html, /완성 영상 1\.00–1\.40초 · 화면 자막 “헉!”과 함께<br>다람쥐 등장/);
  assert.doesNotMatch(html.split('<p>')[2], /화면 자막/);
});

test('a sound effect timed to an emphasized subtitle says so', async () => {
  const { soundEffectPlanHtml } = await import('../src/sound-effects.js');
  const html = soundEffectPlanHtml({sound_effect_cues: [
    {name: '띠링', start_sec: 5.6, end_sec: 6, reason: '클리어 순간', with_subtitle_emphasis: '<클리어>'},
    {name: '띠링', start_sec: 1, end_sec: 1.4, reason: '다람쥐'}]});
  assert.match(html, /완성 영상 5\.60–6\.00초 · 강조 자막 “&lt;클리어&gt;”이 나올 때<br>클리어 순간/);
  assert.doesNotMatch(html.split('<p>')[2], /강조 자막/);
});
