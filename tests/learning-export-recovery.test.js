import test from 'node:test';
import assert from 'node:assert/strict';
import { refreshPendingExportAfterFailure } from '../src/learning-export-recovery.js';

test('refreshes a committed approval after export failure without altering the error', async () => {
  const notice={text:'편집법은 저장됐지만 공유 파일 갱신에 실패했습니다.',visible:true};
  const jobs=[{job_id:'a',status:'APPROVED',result:{style_export_pending:true}}];
  let shown;
  const refreshed=await refreshPendingExportAfterFailure({jobId:'a',fetchJobs:async()=>jobs,
    fetchStyles:async()=>[{style_id:'style'}],onReady:(next,styles)=>{shown={next,styles};}});
  assert.equal(refreshed,true);
  assert.deepEqual(shown,{next:jobs,styles:[{style_id:'style'}]});
  assert.deepEqual(notice,{text:'편집법은 저장됐지만 공유 파일 갱신에 실패했습니다.',visible:true});
});

test('ordinary validation or refresh errors preserve the unfinished review', async () => {
  let rendered=0;
  const input={jobId:'a',fetchJobs:async()=>[{job_id:'a',status:'REVIEW_PENDING',result:{}}],
    fetchStyles:async()=>{throw Error('must not fetch styles');},onReady:()=>rendered++};
  assert.equal(await refreshPendingExportAfterFailure(input),false);
  assert.equal(await refreshPendingExportAfterFailure({...input,fetchJobs:async()=>{throw Error('offline');}}),false);
  assert.equal(rendered,0);
});

test('still exposes retry when fetching the updated style list fails', async () => {
  let shown;
  const refreshed=await refreshPendingExportAfterFailure({jobId:'a',
    fetchJobs:async()=>[{job_id:'a',status:'APPROVED',result:{style_export_pending:true}}],
    fetchStyles:async()=>{throw Error('offline');},onReady:(jobs,styles)=>{shown={jobs,styles};}});
  assert.equal(refreshed,true);
  assert.equal(shown.styles,undefined);
  assert.equal(shown.jobs[0].result.style_export_pending,true);
});
