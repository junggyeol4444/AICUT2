import test from 'node:test';
import assert from 'node:assert/strict';
import {captureSubtitleStyleDraft, switchSubtitleStyleDraft} from '../src/subtitle-style-drafts.js';
import {mergeSubtitleLearningEdits} from '../src/subtitle-learning.js';

const input=(key,value,type='text')=>({dataset:{subtitle:key},value,checked:false,type,tagName:type==='select'?'SELECT':'INPUT'});
const makeControls=()=>[
  input('reference_width','960','number'),input('reference_height','540','number'),
  input('font_name',''),input('font_size','','number'),input('position_x','','number'),
  input('primary_color','#ffffff','color'),input('alignment','1','select'),input('bold','on','checkbox')
];
const by=(controls,key)=>controls.find(el=>el.dataset.subtitle===key);

test('switching profiles displays saved resolution and colors and preserves independent drafts',()=>{
  const controls=makeControls(),defaults=captureSubtitleStyleDraft(controls);
  const book={defaults,profiles:new Map([['',defaults]]),active:''};
  by(controls,'font_name').value='새 편집법 초안';by(controls,'font_name').dataset.subtitleTouched='true';
  const a={reference_width:1920,reference_height:1080,font_name:'기존 글꼴',font_size:42,position_x:300,primary_color:'&H00112233',alignment:5,bold:true};
  let note=switchSubtitleStyleDraft(book,'','a',controls,'새 초안 메모',a);
  assert.equal(by(controls,'reference_width').value,'1920');
  assert.equal(by(controls,'reference_height').value,'1080');
  assert.equal(by(controls,'font_name').value,'기존 글꼴');
  assert.equal(by(controls,'font_size').value,'42');
  assert.equal(by(controls,'primary_color').value,'#332211');
  assert.equal(by(controls,'alignment').value,'5');
  assert.equal(by(controls,'bold').checked,true);
  assert.equal(mergeSubtitleLearningEdits(a,controls),null);
  assert.match(note,/저장된 편집법/);
  // White was also the form default, but now differs from A's stored color.
  by(controls,'primary_color').value='#ffffff';by(controls,'primary_color').dataset.subtitleTouched='true';
  by(controls,'font_name').value='A에서 바꾼 글꼴';by(controls,'font_name').dataset.subtitleTouched='true';
  const b={reference_width:1080,reference_height:1920,font_name:'B 글꼴',font_size:80,primary_color:'&H00FF0000'};
  switchSubtitleStyleDraft(book,'a','b',controls,'A 메모',b);
  assert.equal(by(controls,'reference_width').value,'1080');
  assert.equal(by(controls,'font_name').value,'B 글꼴');
  assert.equal(by(controls,'primary_color').value,'#0000ff');
  assert.equal(by(controls,'position_x').value,'');
  note=switchSubtitleStyleDraft(book,'b','a',controls,'B 메모',a);
  assert.equal(note,'A 메모');
  assert.equal(by(controls,'font_name').value,'A에서 바꾼 글꼴');
  assert.equal(by(controls,'primary_color').value,'#ffffff');
  assert.equal(mergeSubtitleLearningEdits(a,controls).primary_color,'&H00ffffff');
  note=switchSubtitleStyleDraft(book,'a','',controls,note,null);
  assert.equal(note,'새 초안 메모');
  assert.equal(by(controls,'font_name').value,'새 편집법 초안');
  assert.equal(by(controls,'reference_width').value,'960');
});

test('unknown old reference remains empty and refresh-restored edits survive a style round trip',()=>{
  const controls=makeControls(),defaults=captureSubtitleStyleDraft(controls);
  const book={defaults,profiles:new Map([['',defaults]]),active:''};
  const old={font_name:'옛 글꼴',font_size:40};
  const note=switchSubtitleStyleDraft(book,'','old',controls,'',old);
  assert.match(note,/기준 해상도가 없습니다/);
  assert.equal(by(controls,'reference_width').value,'');
  assert.equal(by(controls,'font_size').value,'40');
  // Simulate fields restored by learning-drafts after the screen is refreshed.
  const refreshed=makeControls();
  by(refreshed,'font_name').value='새로고침 후 내 초안';by(refreshed,'font_name').dataset.subtitleTouched='true';
  by(refreshed,'reference_width').value='';by(refreshed,'reference_height').value='';
  switchSubtitleStyleDraft(book,'old','',refreshed,note,null);
  switchSubtitleStyleDraft(book,'','old',refreshed,'',old);
  assert.equal(by(refreshed,'font_name').value,'새로고침 후 내 초안');
  assert.equal(by(refreshed,'font_name').dataset.subtitleTouched,'true');
});
