// Refresh only when approval committed but the editor-library export failed.
// Ordinary validation errors retain the user's unsaved review and error notice.
export async function refreshPendingExportAfterFailure({jobId,fetchJobs,fetchStyles,onReady}) {
  let jobs;
  try { jobs=await fetchJobs(); } catch { return false; }
  if(!jobs.some(job=>job.job_id===jobId && job.status==='APPROVED' && job.result?.style_export_pending))return false;
  let styles;
  try { styles=await fetchStyles(); } catch { /* The retry button still works with the existing list. */ }
  onReady(jobs,styles);
  return true;
}
