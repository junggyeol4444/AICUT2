import test from 'node:test';
import assert from 'node:assert/strict';
import { createEpisodeVersion } from '../src/episode-version.js';

test('retrying a failed start keeps the same draft and pins the selected style and folder',async()=>{
  const values=new Map();
  const storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
  let generated=0,runs=0;const calls=[];
  const create=async(source,payload)=>{calls.push({source,payload});return {episode_id:'new-episode'}};
  const run=async(project,payload)=>{
    assert.equal(project,'project');assert.equal(payload.only_incomplete,true);
    assert.deepEqual(payload.options.render_episode_ids,['new-episode']);
    assert.equal(payload.options.editing_style_id,'style');assert.equal(payload.options.render_output_directory,'E:\\Videos');
    assert.equal(payload.options.compose_longform,false);
    if(++runs===1)throw Error('작업 중');
  };
  const args={project:'project',source:'original',style:'style',directory:'E:\\Videos',storage,
    newId:()=>`request-${++generated}`,create,run};
  await assert.rejects(createEpisodeVersion(args),error=>error.versionId==='new-episode');
  assert.equal(values.size,1);
  assert.equal((await createEpisodeVersion(args)).episode_id,'new-episode');
  assert.equal(calls[0].payload.request_id,calls[1].payload.request_id);
  assert.equal(generated,1);assert.equal(values.size,0);
});
