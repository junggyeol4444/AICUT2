import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {EventEmitter} from 'node:events';
const {createLocalAI,needsLocalAI,requiredLocalModels}=createRequire(import.meta.url)('../desktop/local-ai.cjs');
const ready=()=>({ok:true,json:async()=>({models:[]})});
test('running AI is reused without launching or changing its storage',async()=>{
  const ai=createLocalAI({home:'C:/user',fetch:async()=>ready(),spawn:()=>assert.fail('already running')});
  await ai.ensure();
});
test('offline AI launches only the hidden server with the existing model store',async()=>{
  let probes=0,launches=0;
  const ai=createLocalAI({home:'C:/user',exists:()=>true,sleep:async()=>{},resolveDirectory:()=> 'D:/existing-models',
    fetch:async()=>{if(++probes===1)throw Error('refused');return ready();},
    spawn:(exe,args,options)=>{
      launches++;assert.match(exe,/ollama\.exe$/);assert.deepEqual(args,['serve']);
      assert.equal(options.shell,false);assert.equal(options.windowsHide,true);
      assert.equal(options.env.OLLAMA_MODELS,'D:/existing-models');
      assert.equal(options.env.OLLAMA_HOST,'127.0.0.1:11434');
      const p=new EventEmitter();p.unref=()=>{};queueMicrotask(()=>p.emit('spawn'));return p;
    }});
  await Promise.all([ai.ensure(),ai.ensure()]);assert.equal(launches,1);
});
test('missing Ollama returns an actionable error before submitting production',async()=>{
  const ai=createLocalAI({home:'C:/user',exists:()=>false,fetch:async()=>{throw Error('refused');}});
  await assert.rejects(ai.ensure(),/Ollama를 찾지 못했습니다/);
  assert.equal(needsLocalAI('/projects/p/run',{method:'POST'},{ollama_model:'local'}),true);
  assert.equal(needsLocalAI('/projects/p/delete',{method:'POST'},{ollama_model:'local'}),false);
  assert.equal(needsLocalAI('/projects/p/run',{method:'POST'},{}),false);
});

test('production rejects only models absent from the existing running server',async()=>{
  let launches=0;
  const ai=createLocalAI({home:'C:/user',fetch:async()=>ready(),spawn:()=>{launches++;}});
  await assert.rejects(ai.ensure([{name:'qwen3.5:4b',label:'내용 분석'}]), error=>{
    assert.match(error.message,/내용 분석 모델.*qwen3\.5:4b/);
    assert.match(error.message,/실행 중인.*서버/);
    return true;
  });
  assert.equal(launches,0);
});

test('installed selected tags are accepted and a missing visual model is reported separately',async()=>{
  const ai=createLocalAI({home:'C:/user',fetch:async()=>({ok:true,json:async()=>({models:[{name:'qwen3:latest'},{model:'vision:4b'}]})})});
  await ai.ensure([{name:'qwen3',label:'내용 분석'},{name:'vision:4b',label:'화면 분석'}]);
  await assert.rejects(ai.ensure([{name:'qwen3',label:'내용 분석'},{name:'other:4b',label:'화면 분석'}]),/화면 분석 모델.*other:4b/);
});

test('a failed model-list query is not treated as an empty or valid selection',async()=>{
  let calls=0;
  const ai=createLocalAI({home:'C:/user',fetch:async()=>++calls===1?ready():({ok:true,json:async()=>({models:null})})});
  await assert.rejects(ai.ensure([{name:'text:latest',label:'내용 분석'}]),/모델 목록을 확인하지 못했습니다/);
});

test('malformed entries are not reported as a missing installed model',async()=>{
  const ai=createLocalAI({home:'C:/user',fetch:async()=>({ok:true,json:async()=>({models:[{}]})})});
  await assert.rejects(ai.ensure([{name:'text',label:'내용 분석'}]),/모델 목록을 확인하지 못했습니다/);
});

test('a selected model with surrounding whitespace cannot pass using a different tag',async()=>{
  const settings={ollama_model:' qwen3:14b ',vision_model:''};
  const required=requiredLocalModels('/projects/p/run',{method:'POST',body:'{}'},settings);
  const ai=createLocalAI({home:'C:/user',fetch:async()=>({ok:true,json:async()=>({models:[{name:'qwen3:14b'}]})})});
  await assert.rejects(ai.ensure(required),/모델 이름의 앞뒤 공백/);
});

test('only actual model-consuming actions require chosen models',()=>{
  const settings={ollama_model:'text:14b',vision_model:'default-vision:4b'};
  const post=body=>({method:'POST',body:JSON.stringify(body)});
  assert.deepEqual(requiredLocalModels('/projects/p/run',post({}),settings),[
    {name:'text:14b',label:'내용 분석'},{name:'default-vision:4b',label:'화면 분석'}]);
  assert.deepEqual(requiredLocalModels('/projects/p/run',post({render_only:true,options:{ensure_basic_edit:true}}),settings),[]);
  assert.deepEqual(requiredLocalModels('/projects/p/run',post({render_only:true,options:{compose_longform:true}}),settings),[
    {name:'text:14b',label:'내용 분석'},{name:'default-vision:4b',label:'화면 분석'}]);
  assert.deepEqual(requiredLocalModels('/learning/compare',post({analysis:{vision_model:'chosen:8b'}}),settings),[
    {name:'text:14b',label:'내용 분석'},{name:'chosen:8b',label:'화면 분석'}]);
  assert.deepEqual(requiredLocalModels('/learning/compare',post({analysis:{vision_model:'chosen:8b'}}),{}),[
    {name:'chosen:8b',label:'내용 분석 및 화면 분석'}]);
  assert.deepEqual(requiredLocalModels('/runtime/models/compare',post({}),settings),[]);
  assert.deepEqual(requiredLocalModels('/runtime/models/download',post({}),settings),[]);
  assert.deepEqual(requiredLocalModels('/learning/compare',post({}),settings),[]);
  assert.equal(needsLocalAI('/learning/compare',post({analysis:{vision_model:'chosen:8b'}}),{}),true);
});
