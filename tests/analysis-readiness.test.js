import test from 'node:test';
import assert from 'node:assert/strict';
import { analysisConfigurationError } from '../src/analysis-readiness.js';

test('visual analysis can start without speech recognition',()=>{
  assert.equal(analysisConfigurationError({ollama_model:'text',vision_model:'vision',stt_enabled:false}),'');
  assert.equal(analysisConfigurationError({ollama_model:'text',vision_model:'',stt_enabled:true}),'');
  assert.equal(analysisConfigurationError({ollama_model:'text',vision_model:'',stt_enabled:false},true),'');
});
test('missing reasoning or both evidence providers stays an actionable error',()=>{
  assert.match(analysisConfigurationError({ollama_model:' ',vision_model:'vision'}),/내용 분석 모델/);
  assert.match(analysisConfigurationError({ollama_model:'text',vision_model:' ',stt_enabled:false}),/음성 인식/);
});
