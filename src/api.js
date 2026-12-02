const API_ROOT = '/api';

export class ApiError extends Error {
  constructor(message, status = 0, code = 'network_error') {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export async function request(path, options = {}) {
  let response;
  try {
    if (globalThis.aicutDesktop) {
      const result = await globalThis.aicutDesktop.request(path, options);
      if (!result.ok) throw new ApiError(result.payload.message || result.payload.error, result.status, result.payload.error);
      return result.payload;
    }
    response = await fetch(`${API_ROOT}${path}`, {
      ...options,
      headers: { 'Content-Type': 'application/json', ...options.headers },
    });
  } catch (error) {
    if (error.status) throw new ApiError(error.message, error.status, error.code);
    throw new ApiError(`로컬 런타임에 연결할 수 없습니다: ${error.message}`);
  }
  const contentType = response.headers.get('content-type') || '';
  const payload = contentType.includes('application/json')
    ? await response.json()
    : { error: 'invalid_response', message: await response.text() || `HTTP ${response.status}` };
  if (!response.ok) {
    throw new ApiError(payload.message || payload.error || `HTTP ${response.status}`, response.status, payload.error);
  }
  return payload;
}

export const api = {
  modelInventory: () => request('/runtime/models'),
  modelStatus: () => request('/runtime/models/status'),
  compareModels: payload => request('/runtime/models/compare',{method:'POST',body:JSON.stringify(payload)}),
  downloadModels: ids => request('/runtime/models/download',{method:'POST',body:JSON.stringify({ids,compare_after:false})}),
  modelCatalog: () => request('/runtime/models/catalog'),
  cancelModels: () => request('/runtime/models/cancel',{method:'POST',body:'{}'}),
  manualModels: () => request('/runtime/models/manual',{method:'POST',body:'{}'}),
  accounts: () => request('/accounts'),
  configureYouTube: payload => request('/accounts/youtube/configure',{method:'POST',body:JSON.stringify(payload)}),
  connectYouTube: () => request('/youtube/oauth/start'),
  socialUploads: () => request('/social/uploads'),
  configureSocial: (name, payload) => request(`/social/${name}/configure`, {method:'POST', body:JSON.stringify(payload)}),
  connectSocial: name => request(`/social/${name}/oauth/start`),
  disconnectSocial: name => request(`/social/${name}/disconnect`, {method:'POST', body:'{}'}),
  createSocialUpload: payload => request('/social/uploads', {method:'POST', body:JSON.stringify(payload)}),
  runSocialUpload: id => request(`/social/uploads/${encodeURIComponent(id)}/run`, {method:'POST', body:'{}'}),
  cancelSocialUpload: id => request(`/social/uploads/${encodeURIComponent(id)}/cancel`, {method:'POST', body:'{}'}),
  disconnectYouTube: () => request('/accounts/youtube/disconnect',{method:'POST',body:'{}'}),
  learningJobs: () => request('/learning/compare'),
  editingStyles: () => request('/learning/styles'),
  updateEditingStyle: (id,payload) => request(`/learning/styles/${encodeURIComponent(id)}`,{method:'POST',body:JSON.stringify(payload)}),
  compareEditing: payload => request('/learning/compare', {method:'POST',body:JSON.stringify(payload)}),
  approveLearning: (id,payload) => request(`/learning/compare/${id}/approve`,{method:'POST',body:JSON.stringify(payload)}),
  previewLearningVisual: (id,index,role,sampleIndex) => request(`/learning/compare/${encodeURIComponent(id)}/visual-preview`,{method:'POST',body:JSON.stringify({observation_index:index,role,sample_index:sampleIndex})}),
  cancelLearning: id => request(`/learning/compare/${id}/cancel`,{method:'POST',body:'{}'}),
  environment: () => request('/runtime/environment'),
  ffmpegInstallStatus: () => request('/runtime/tools/ffmpeg'),
  installFfmpeg: () => request('/runtime/tools/ffmpeg', {method:'POST',body:'{}'}),
  cancelFfmpegInstall: () => request('/runtime/tools/ffmpeg/cancel', {method:'POST',body:'{}'}),
  settings: () => request('/runtime/settings'),
  saveSettings: payload => request('/runtime/settings', {method:'POST',body:JSON.stringify(payload)}),
  health: () => request('/health'),
  projects: () => request('/projects'),
  deleteProject: id => request(`/projects/${id}/delete`, {method:'POST',body:'{}'}),
  project: projectId => request(`/projects/${projectId}`),
  createProject: payload => request('/projects', { method: 'POST', body: JSON.stringify(payload) }),
  createEpisodeVersion: (id, payload) => request(`/episodes/${encodeURIComponent(id)}/versions`, { method: 'POST', body: JSON.stringify(payload) }),
  runProject: (projectId, options = {}) => request(`/projects/${projectId}/run`, {
    method: 'POST', body: JSON.stringify(options),
  }),
  cancelProject: projectId => request(`/projects/${projectId}/cancel`, { method: 'POST', body: '{}' }),
  importAnalysis: (projectId, manifest) => request(`/projects/${projectId}/analysis`, {
    method: 'POST', body: JSON.stringify(manifest),
  }),
  job: projectId => request(`/projects/${projectId}/job`),
  candidates: projectId => request(`/projects/${projectId}/candidates`),
  events: projectId => request(`/projects/${projectId}/events`),
  episodes: projectId => request(`/projects/${projectId}/episodes`),
  reviewCandidate: (candidateId, decision, feedback = '') => request(`/candidates/${candidateId}/review`, {
    method: 'POST', body: JSON.stringify({ decision, feedback }),
  }),
  timeline: episodeId => request(`/episodes/${episodeId}/timeline`),
  captionReview: (episodeId, reviewId, offset) => request(`/episodes/${encodeURIComponent(episodeId)}/caption-review?`+
    new URLSearchParams({review_id:reviewId, offset:String(offset)})),
  discoveryEvaluation: id => request(`/projects/${encodeURIComponent(id)}/discovery-evaluation`),
  saveDiscoveryEvaluation: (id,value) => request(`/projects/${encodeURIComponent(id)}/discovery-evaluation`, {
    method:'POST',body:JSON.stringify(value)}),
  renderEpisode: (episodeId, options = {}) => request(`/episodes/${episodeId}/render`, {
    method: 'POST', body: JSON.stringify(options),
  }),
  packageEpisode: (episodeId, options) => request(`/episodes/${episodeId}/package`, {
    method: 'POST', body: JSON.stringify(options),
  }),
  reviewEpisode: (episodeId, approved) => request(`/episodes/${episodeId}/review`, {
    method: 'POST', body: JSON.stringify({ approved }),
  }),
  publishEpisode: (episodeId, privacyStatus = 'PRIVATE') => request(`/episodes/${episodeId}/publish`, {
    method: 'POST', body: JSON.stringify({ privacy_status: privacyStatus }),
  }),
  uploads: () => request('/uploads'),
  uploadMetadata: (id,payload) => request(`/episodes/${id}/upload-metadata`,{method:'POST',body:JSON.stringify(payload)}),
  runUpload: uploadId => request(`/uploads/${uploadId}/run`, { method: 'POST', body: '{}' }),
  thumbnailDrafts: (id,payload) => request(`/episodes/${encodeURIComponent(id)}/thumbnail-drafts`,{method:'POST',body:JSON.stringify(payload)}),
  chooseThumbnail: (id,path) => request(`/episodes/${encodeURIComponent(id)}/thumbnail`,{method:'POST',body:JSON.stringify({path})}),
  uploadThumbnail: uploadId => request(`/uploads/${encodeURIComponent(uploadId)}/thumbnail`,{method:'POST',body:'{}'}),
  contentType: id => request(`/projects/${encodeURIComponent(id)}/content-type`),
  setContentType: (id,kind) => request(`/projects/${encodeURIComponent(id)}/content-type`,{method:'POST',body:JSON.stringify({content_type:kind})}),
  contentCategories: () => request('/content-categories'),
  referenceLearningJobs: () => request('/learning/reference-video'),
  startReferenceLearning: (video,options) => request('/learning/reference-video',{method:'POST',body:JSON.stringify({video,options})}),
  cancelReferenceLearning: id => request(`/learning/reference-video/${encodeURIComponent(id)}/cancel`,{method:'POST',body:'{}'}),
  approveReferenceLearning: (id,payload) => request(`/learning/reference-video/${encodeURIComponent(id)}/approve`,{method:'POST',body:JSON.stringify(payload)}),
  deleteReferenceLearning: id => request(`/learning/reference-video/${encodeURIComponent(id)}/delete`,{method:'POST',body:'{}'}),
  removeReferenceVideo: (styleId,jobId) => request(`/learning/styles/${encodeURIComponent(styleId)}/reference-videos/${encodeURIComponent(jobId)}/remove`,{method:'POST',body:'{}'}),
  createContentCategory: value => request('/content-categories',{method:'POST',body:JSON.stringify(value)}),
  updateContentCategory: (id,changes) => request(`/content-categories/${encodeURIComponent(id)}`,{method:'POST',body:JSON.stringify(changes)}),
  deleteContentCategory: id => request(`/content-categories/${encodeURIComponent(id)}/delete`,{method:'POST',body:'{}'}),
  restoreContentCategories: () => request('/content-categories/restore',{method:'POST',body:'{}'}),
  calibrations: () => request('/calibrations'),
  references: () => request('/references'),
  colorGrade: payload => request('/learning/color-grade', {method:'POST', body:JSON.stringify(payload)}),
  fontCandidates: payload => request('/learning/font-candidates', {method:'POST', body:JSON.stringify(payload)}),
  referenceJobs: () => request('/reference-queue'),
  referenceJob: id => request(`/reference-queue/${encodeURIComponent(id)}`),
  enqueueReferences: payload => request('/reference-queue', {method:'POST', body:JSON.stringify(payload)}),
  searchReferences: payload => request('/reference-search', {method:'POST', body:JSON.stringify(payload)}),
  approveReference: (id, patternIds) => request(`/reference-queue/${encodeURIComponent(id)}/approve`, {
    method:'POST', body:JSON.stringify({pattern_ids:patternIds})}),
  discardReference: id => request(`/reference-queue/${encodeURIComponent(id)}/discard`, {method:'POST',body:'{}'}),
  retryReference: id => request(`/reference-queue/${encodeURIComponent(id)}/retry`, {method:'POST',body:'{}'}),
  knowledgePatterns: kind => request(`/knowledge/patterns${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`),
  calibrate: payload => request('/calibrations', { method: 'POST', body: JSON.stringify(payload) }),
  sourceOutputPairs: () => request('/learning/source-output'),
  analyzeSourceOutput: payload => request('/learning/source-output', {
    method: 'POST', body: JSON.stringify(payload),
  }),
  performance: episodeId => request(`/episodes/${episodeId}/performance`),
  strategies: channel => request('/strategies?'+new URLSearchParams({channel_ref:channel})),
  analyzeStrategy: (channel,profile,attribution_profile) => request('/strategies/analyze', {method:'POST',
    body:JSON.stringify({channel_ref:channel,profile,attribution_profile})}),
  activateStrategy: id => request(`/strategies/${encodeURIComponent(id)}/activate`, {method:'POST',body:'{}'}),
  stopStrategy: id => request(`/strategies/${encodeURIComponent(id)}/deactivate`, {method:'POST',body:'{}'}),
  collectPerformance: (episodeId, payload) => request(`/episodes/${episodeId}/performance`, {
    method: 'POST', body: JSON.stringify(payload),
  }),
  preprocess: (projectId, payload) => request(`/projects/${projectId}/preprocess`, {
    method: 'POST', body: JSON.stringify(payload),
  }),
  createScanPlan: (projectId, payload) => request(`/projects/${projectId}/scan-plan`, {
    method: 'POST', body: JSON.stringify(payload),
  }),
  importTranscript: (projectId, segments) => request(`/projects/${projectId}/transcript`, {
    method: 'POST', body: JSON.stringify({ segments }),
  }),
  transcribe: (projectId, payload) => request(`/projects/${projectId}/transcribe`, {
    method: 'POST', body: JSON.stringify(payload),
  }),
  logs: projectId => request(projectId ? `/projects/${projectId}/logs` : '/logs'),
};

export async function withFallback(operation, fallback) {
  try { return await operation(); }
  catch (error) {
    console.info('AICUT local runtime unavailable; using prototype fixtures.', error.message);
    return typeof fallback === 'function' ? fallback() : fallback;
  }
}
