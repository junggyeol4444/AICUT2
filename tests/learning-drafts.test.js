import test from 'node:test';
import assert from 'node:assert/strict';
import { captureLearningDrafts, restoreLearningDrafts, discardLearningJobDraft } from '../src/learning-drafts.js';

const field=(key,value,more={})=>({tagName:'INPUT',type:'text',id:'',name:'',className:'',readOnly:false,dataset:{subtitle:key},value,checked:false,...more});
const panel=(id,fields)=>({tagName:'SECTION',dataset:{learningJob:id},
  querySelectorAll:selector=>selector==='details'?[]:fields,querySelector:()=>null});
const root=items=>({querySelectorAll:()=>items});

test('refresh retains independent learning edits and clears only the saved panel',()=>{
  const drafts=new Map();
  const first=panel('first',[field('font_name','내 폰트')]);
  const second=panel('second',[field('selected','',{type:'checkbox',checked:true})]);
  captureLearningDrafts(root([first,second]),drafts);
  const updatedFont=field('font_name','기본 폰트'),updatedSelection=field('selected','',{type:'checkbox'});
  restoreLearningDrafts(root([panel('first',[updatedFont]),panel('second',[updatedSelection])]),drafts);
  assert.equal(updatedFont.value,'내 폰트');
  assert.equal(updatedSelection.checked,true);
  first.dataset.discardDraft='true';
  captureLearningDrafts(root([first,second]),drafts);
  assert.equal(drafts.has('job:first'),false);
  assert.equal(drafts.has('job:second'),true);
});

test('changing a file input to a URL input does not restore the local file path into it',()=>{
  const drafts=new Map();
  captureLearningDrafts(root([panel('same',[field('source','E:/source.mkv',{readOnly:true})])]),drafts);
  const link=field('source','https://www.youtube.com/watch?v=chosen');
  restoreLearningDrafts(root([panel('same',[link])]),drafts);
  assert.equal(link.value,'https://www.youtube.com/watch?v=chosen');
});

test('refresh keeps the user-chosen subtitle reference size instead of replacing it with the sample size',()=>{
  const drafts=new Map();
  const chosen=[field('reference_width','1080',{type:'number'}),field('reference_height','1920',{type:'number'})];
  captureLearningDrafts(root([panel('job',chosen)]),drafts);
  const refreshed=[field('reference_width','960',{type:'number'}),field('reference_height','1706',{type:'number'})];
  restoreLearningDrafts(root([panel('job',refreshed)]),drafts);
  assert.deepEqual(refreshed.map(item=>item.value),['1080','1920']);
});

test('observation and source-output selections remain with their own jobs after refresh and reordered panels',()=>{
  const select=(kind,index,checked=false)=>field('', 'on', {type:'checkbox',dataset:{[kind]:String(index)},checked});
  const drafts=new Map();
  const first=[select('styleObservation',0,true),select('styleObservation',1,false),select('match',0,false),select('match',1,true)];
  const second=[select('styleObservation',0,false),select('styleObservation',1,true),select('match',0,true),select('match',1,false)];
  captureLearningDrafts(root([panel('job-a',first),panel('job-b',second)]),drafts);
  const firstReloaded=first.map(item=>select(Object.keys(item.dataset)[0],Object.values(item.dataset)[0]));
  const secondReloaded=second.map(item=>select(Object.keys(item.dataset)[0],Object.values(item.dataset)[0]));
  restoreLearningDrafts(root([panel('job-b',secondReloaded),panel('job-a',firstReloaded)]),drafts);
  assert.deepEqual(firstReloaded.map(item=>item.checked),[true,false,false,true]);
  assert.deepEqual(secondReloaded.map(item=>item.checked),[false,true,true,false]);
});

test('saving clears only the saved job even if its panel was recreated during the request',()=>{
  const stale=panel('a',[]),current=panel('a',[]),other=panel('b',[]);
  const drafts=new Map([['job:a',{}],['job:b',{}]]);
  const subtitles=new Map([['a',{}],['b',{}]]),details=new Map([['a',{}],['b',{}]]);
  const page=root([current,other]);
  discardLearningJobDraft(page,stale,drafts,subtitles,details);
  assert.equal(stale.dataset.discardDraft,'true');assert.equal(current.dataset.discardDraft,'true');
  assert.equal(other.dataset.discardDraft,undefined);
  assert.deepEqual([...drafts.keys()],['job:b']);
  assert.deepEqual([...subtitles.keys()],['b']);assert.deepEqual([...details.keys()],['b']);
  captureLearningDrafts(page,drafts);
  assert.equal(drafts.has('job:a'),false);
});
