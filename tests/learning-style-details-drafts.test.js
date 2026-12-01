import test from 'node:test';
import assert from 'node:assert/strict';
import {captureLearningStyleDetails,switchLearningStyleDetails} from '../src/learning-style-details-drafts.js';
import {bindSoundEffects} from '../src/sound-effects.js';

function fixture(){
  const fields=[
    {className:'style-name',dataset:{},value:''},
    {className:'style-category',dataset:{},value:''},
    {className:'style-bgm',dataset:{},value:''},
    {className:'',dataset:{styleRule:'subtitle'},value:''},
    {className:'',dataset:{renderSetting:'zoom_ratio'},value:''},
  ];
  const add={},file={},remove={};
  const container={_html:'',rows:[],parentElement:{querySelector:()=>add},
    querySelectorAll(selector){if(selector==='[data-sound-file]')return this.rows.length?[file]:[];
      if(selector==='[data-sound-remove]')return this.rows.length?[remove]:[];
      if(selector==='[data-sound-row]')return this.rows;return[];},
    set innerHTML(html){this._html=html;const inputs=[...html.matchAll(/data-sound-field="([^"]+)"[^>]*value="([^"]*)"/g)];
      this.rows=[];for(let i=0;i<inputs.length;i+=4){const row=inputs.slice(i,i+4).map(m=>({dataset:{soundField:m[1]},value:m[2]}));
        this.rows.push({querySelectorAll:()=>row});}},get innerHTML(){return this._html;}};
  const panel={querySelectorAll(selector){if(selector==='[data-sound-effects]')return [container];
    if(selector==='[data-sound-row]')return container.rows;return fields;},
    querySelector(selector){return selector==='[data-sound-effects]'?container:null;}};
  return {panel,fields,container,add,file,remove};
}

test('learning edits and assets stay with each style including the new-style draft',()=>{
  const f=fixture(),defaults=captureLearningStyleDetails(f.panel);
  const book={defaults,profiles:new Map([['',defaults]]),active:''};
  f.fields[0].value='새 이름';f.fields[1].value='새 분류';
  switchLearningStyleDetails(book,'','a',f.panel);
  assert.equal(f.fields[0].value,'');assert.equal(f.fields[1].value,'');
  f.fields[0].value='A 이름';f.fields[1].value='A 분류';f.fields[2].value='E:/A.mp3';
  f.fields[3].value='A 규칙';f.fields[4].value='1.2';
  f.container.innerHTML='<input data-sound-field="name" value="A 효과"><input data-sound-field="description" value="상황"><input data-sound-field="path" value="E:/A.wav"><input data-sound-field="gain_db" value="-2">';
  switchLearningStyleDetails(book,'a','b',f.panel);
  assert.deepEqual(f.fields.map(el=>el.value),['','','','','']);
  assert.equal(f.container.rows.length,0);
  f.fields[0].value='B 이름';f.fields[3].value='B 규칙';
  switchLearningStyleDetails(book,'b','a',f.panel);
  assert.deepEqual(f.fields.map(el=>el.value),['A 이름','A 분류','E:/A.mp3','A 규칙','1.2']);
  assert.match(f.container.innerHTML,/E:\/A.wav/);
  // Newly rendered effect rows regain all action handlers after the switch.
  bindSoundEffects(f.panel,async callback=>callback());
  assert.equal(typeof f.add.onclick,'function');
  assert.equal(typeof f.file.onclick,'function');
  assert.equal(typeof f.remove.onclick,'function');
  switchLearningStyleDetails(book,'a','',f.panel);
  assert.deepEqual(f.fields.slice(0,2).map(el=>el.value),['새 이름','새 분류']);
  switchLearningStyleDetails(book,'','b',f.panel);
  assert.equal(f.fields[0].value,'B 이름');assert.equal(f.fields[3].value,'B 규칙');
});

test('after refreshed fields are restored, switching profiles still retains the current draft',()=>{
  const first=fixture(),defaults=captureLearningStyleDetails(first.panel);
  const book={defaults,profiles:new Map([['',defaults]]),active:''};
  switchLearningStyleDetails(book,'','a',first.panel);
  first.fields[0].value='A 초안';first.fields[2].value='E:/music.mp3';
  // The learning view recreates the DOM and restores the active fields before binding.
  const refreshed=fixture();refreshed.fields[0].value='A 초안';refreshed.fields[2].value='E:/music.mp3';
  switchLearningStyleDetails(book,'a','b',refreshed.panel);
  assert.equal(refreshed.fields[0].value,'');assert.equal(refreshed.fields[2].value,'');
  switchLearningStyleDetails(book,'b','a',refreshed.panel);
  assert.equal(refreshed.fields[0].value,'A 초안');assert.equal(refreshed.fields[2].value,'E:/music.mp3');
});
