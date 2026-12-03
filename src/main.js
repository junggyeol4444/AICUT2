import { analysisConfigurationError } from './analysis-readiness.js';
import { broadcastMemoryHtml } from './broadcast-memory.js';
import { candidateEvidenceHtml } from './candidate-evidence.js';
import { soundGroundingHtml, candidateSoundGroundingHtml } from './sound-grounding.js';
import { productionKnowledgeHtml, learningApplicationHtml, subtitleLearningApplicationHtml, topicComparisonNotice, audioDiscoveryErrorNotice, understandingContextNotice, understandingContextStatusNotice, pendingStyleEffectStatus, isCurrentVideoSaved, mixedCandidateComparisonNotice, jointSelectionNotice, replayOccurrenceNotice, learnedDialogueReuseNotice, mixedVisualSupportHtml, sourceRetrievalHtml, visualSourceComparisonLabel } from './production-knowledge.js';
import { soundEffectsHtml, soundEffectsPayload, bindSoundEffects, soundEffectPlanHtml } from './sound-effects.js';
import { failedPrincipleRangesHtml, audioCoverageNotice } from './learning-inference.js';
import { visualSearchOptions, visualAlignmentCoverageHtml, visualAlignmentCandidateHtml } from './visual-alignment.js';
import './styles.css';
import { PIPELINE } from './data.js';
import { api, withFallback } from './api.js';
import { selectEpisode, canPublish } from './episode.js';
import { subtitleGlyphHeightRatio, subtitleObservationDraft, subtitleReferenceDimensions, subtitleExistingStyleDraft, subtitleAssColor, mergeSubtitleLearningEdits } from './subtitle-learning.js';
import { styleEditorHtml, styleEditorPayload } from './style-library.js';
import { bindPictureEffects } from './picture-effects.js';
import { alignmentReferencePayload, alignmentResultSummary } from './alignment-reference.js';
import { socialAccountsHtml, socialUploadHtml, socialUploadPayload } from './social-accounts.js';
import { fontCandidatesPanel, bindFontCandidates, colorGradePanel, bindColorGrade } from './font-candidates.js';
import { captureLearningDrafts, restoreLearningDrafts, discardLearningJobDraft } from './learning-drafts.js';
import { captureSubtitleStyleDraft, switchSubtitleStyleDraft } from './subtitle-style-drafts.js';
import { captureLearningStyleDetails, switchLearningStyleDetails } from './learning-style-details-drafts.js';
import { formatLearningTime, learningMatchRow, fadeReviewHtml, fadeCoverageHtml } from './learning-review.js';
import { captionReviewPageHtml } from './caption-review.js';
import { strategyPanel, bindStrategyPanel } from './channel-strategy.js';
import { referenceQueuePanel, bindReferenceQueue } from './reference-queue.js';
import { openDiscoveryEvaluation } from './discovery-evaluation.js';
import { refreshPendingExportAfterFailure } from './learning-export-recovery.js';
import { createEpisodeVersion } from './episode-version.js';
import { thumbnailDesignHtml, thumbnailUploadButton, bindThumbnailDesign } from './thumbnail-design.js';
import { updatePanelHtml, bindUpdatePanel, startupUpdateNotice } from './update-check.js';
import { contentTypeSelectHtml, bindContentTypePanel, categoryManagerHtml, bindCategoryManager } from './content-type.js';
import { referenceFormHtml, referenceJobsHtml, bindReferenceLearning, pauseTighteningHtml, cutTempoHtml, punchInHtml, screenCaptionPlanHtml } from './reference-learning.js';

const state = {
  learningDrafts: new Map(),
  subtitleStyleDrafts: new Map(),
  learningStyleDetailsDrafts: new Map(),
  profile: {name:'로컬 워크스페이스',language:'ko'}, accounts: null, profileEpisodes: [], uploadJobs: [], profileProject: '', view: 'workspace', outputFolders: {}, reviewTab: 'output', outputDetails: new Set(), memoryDetails: new Set(), memoryEvidence: new Map(), candidateEvidence: new Set(), selectedCandidate: '01', selectedProject: null, filter: '전체', modal: null,
  toastTimer: null, runtimeOnline: false, projects: [], candidates: [], events: [], episodes: [], logs: [], projectChosen: false,
  job: null, timeline: null, busy: false, references: [], knowledge: [], selectedEpisode: null, calibrations: [], environment: null, settings: null, learningJobs: [], learningAudioTrack:0, learningSkipAudio:false, learningWorkspace:'', visualSearchEnabled:false, visualSearchInterval:'', visualSearchCount:'', editingStyles: [], contentCategories: [], referenceInput: {kind:'youtube', value:''}, referenceJobs: [], styleCategory:"", learningInputs: {source:{kind:"local",local:"",youtube:"",track:null},output:{kind:"local",local:"",youtube:"",track:0}},
};
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const icons = { workspace:'⌂', projects:'▣', knowledge:'◇', learning:'↔', calibration:'◉', settings:'⚙', logs:'≡', search:'⌕', plus:'＋', check:'✓' };

function shell() {
  return `<aside class="sidebar">
    <button class="brand" data-view="workspace"><span class="logo">A<i>/</i></span><span><b>AICUT</b><small>STUDIO</small></span></button>
    <nav class="primary-nav">
      ${navItem('workspace','워크스페이스')}${navItem('projects','프로젝트')}${navItem('learning','편집법 학습')}${navItem('knowledge','콘텐츠 지식')}
    </nav>
    <p class="nav-label">SYSTEM</p><nav>${navItem('calibration','캘리브레이션')}${navItem('logs','처리 로그')}${navItem('settings','실행 환경')}</nav>
    <section class="system-card"><div><span></span><b id="runtime-status">런타임 확인 중</b></div><small id="runtime-detail">Local API · Queue —</small></section>
    <button class="profile" data-view="profile" aria-label="프로필 및 계정 열기"><span class="avatar">나</span><span><b id="profile-name">로컬 워크스페이스</b><small>프로필 · 계정 · 언어</small></span><span aria-hidden="true">›</span></button>
  </aside><main><header><div class="breadcrumb"><span>AICUT Studio</span><i>/</i><b id="page-title">워크스페이스</b></div>
    <div class="header-actions"><button class="accent-button" data-action="new-project">${icons.plus} 새 프로젝트</button></div>
  </header><section id="media-guide" role="status" style="margin:20px 36px;padding:22px;border:2px solid #d6ff4b;border-radius:12px"><h2>프로젝트와 영상을 선택해 주세요.</h2><p>기존 프로젝트를 직접 선택하거나 새 프로젝트에 원본 영상을 등록하면 이 안내가 사라집니다.</p><button class="accent-button" data-action="new-project">영상 선택</button> <button data-view="projects">기존 프로젝트 선택</button></section><div id="page"></div></main><div id="modal-root"></div><div id="toast"></div>`;
}

const menuEnglish={'워크스페이스':'Workspace','프로젝트':'Projects','편집법 학습':'Editing styles','콘텐츠 지식':'Knowledge','캘리브레이션':'Calibration','처리 로그':'Activity log','실행 환경':'Runtime','프로필 및 계정':'Profile and accounts','내 영상 만들기':'Video workspace','완성 영상':'Videos','편집 후보 검토':'Edit candidates','내 프로필':'My profile','이름':'Name','메뉴 언어':'Menu language','프로필 저장':'Save profile','연결된 계정':'Connected accounts','연결 상태 확인':'Refresh connections','앱 설정 필요':'App setup required','로그인 필요':'Sign in required','연결됨':'Connected','앱에서 연결 해제':'Disconnect from app','YouTube 연결':'Connect YouTube','YouTube 앱 설정':'YouTube app settings','클라이언트 ID':'Client ID','클라이언트 보안 비밀번호':'Client secret','앱 설정 저장':'Save app settings','연동 미완료':'Integration unavailable','YouTube 업로드':'YouTube upload','저장된 영상':'Saved video','업로드 제목':'Upload title','설명':'Description','공개 범위':'Visibility','비공개':'Private','일부 공개 · 링크로 볼 수 있음':'Unlisted · available through a link','YouTube에 업로드':'Upload to YouTube','업로드 상태 확인':'Refresh uploads','영상 저장 폴더':'Video output folder','폴더 선택':'Choose folder','영상 저장':'Save videos','재생':'Play','삭제':'Delete','저장 완료':'Saved','제작 중':'Rendering','대기 중':'Waiting','재시도 필요':'Retry needed','작업 중단':'Stop task','설치 상태 업데이트 확인':'Refresh installation status','설정 저장':'Save settings','프로필 · 계정 · 언어':'Profile · Accounts · Language'};
function applyMenuLanguage() {
  document.documentElement.lang=state.profile.language;
  if(state.profile.language!=='en'){$$('.nav-item span[data-original-label]').forEach(el=>el.textContent=el.dataset.originalLabel);return;}
  const walker=document.createTreeWalker(document.querySelector('main'),NodeFilter.SHOW_TEXT);
  let node;while(node=walker.nextNode()){const key=node.nodeValue.trim();if(menuEnglish[key]&&!['TEXTAREA','INPUT','CODE','PRE'].includes(node.parentElement.tagName))node.nodeValue=node.nodeValue.replace(key,menuEnglish[key]);}
  $$('.nav-item').forEach(el=>{const span=el.querySelector('span');if(span){const key=span.dataset.originalLabel||span.textContent;span.dataset.originalLabel=key;span.textContent=menuEnglish[key]||key}});
}

function navItem(key, label, count='') { return `<button data-view="${key}" class="nav-item ${state.view===key?'active':''}"><i>${icons[key]}</i><span>${label}</span>${count?`<em>${count}</em>`:''}</button>`; }

function pageHeader(eyebrow, title, copy, actions='') {
  return `<section class="page-heading"><div><span class="eyebrow">${eyebrow}</span><h1>${title}</h1><p>${copy}</p></div>${actions}</section>`;
}

const projects = () => state.projects;
const candidates = () => state.candidates;
const escapeHtml = value => String(value ?? '').replace(/[&<>'"]/g, character => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
})[character]);

function formatDuration(seconds) {
  const value = Math.max(0, Math.floor(Number(seconds) || 0));
  return [Math.floor(value / 3600), Math.floor(value % 3600 / 60), value % 60]
    .map(part => String(part).padStart(2, '0')).join(':');
}

function normalizeProject(project) {
  const media = JSON.parse(project.media_info_json || '{}');
  return {
    id: project.project_id, name: project.name, file: project.file_path.split(/[\\/]/).pop(),
    duration: formatDuration(project.duration_sec),
    size: media.size_bytes ? `${(media.size_bytes / 1073741824).toFixed(1)} GB` : '크기 확인 전',
    tracks: media.audio_tracks || 0, status: project.status, progress: project.progress,
    candidates: project.candidate_count ?? project.candidates ?? 0,
    episodes: project.episode_count ?? project.episodes ?? 0,
    updated: new Date(project.updated_at).toLocaleString('ko-KR'), raw: project,
  };
}

function normalizeCandidate(candidate, index) {
  const decisions = { MAKE: '제작', COMBINE: '결합 검토', HOLD: '보류', REJECT: '제작 안함' };
  const colors = { MAKE: '#d6ff4b', COMBINE: '#ffb44b', HOLD: '#a28bff', REJECT: '#6b7584' };
  return {
    id: candidate.candidate_id, displayId: String(index + 1).padStart(2, '0'),
    title: candidate.core_summary, summary: candidate.required_context || candidate.decision_reason,
    score: Math.round(candidate.independence_score * 100), decision: decisions[candidate.decision] || candidate.decision,
    color: colors[candidate.decision] || '#7c8797', tags: [`사건 ${candidate.related_event_ids?.length || 0}개 연결`],
    scenes: candidate.related_event_ids?.length || 0, people: ['분석 결과 참조'],
    context: candidate.required_context || '추가 맥락 없음', reason: candidate.decision_reason,
    time: '사건 언급 구간', raw: candidate,
  };
}

function projectCard(project) {
  const label = PIPELINE.find(x=>x.key===project.status)?.label || (project.status==='NO_CONTENT'?'콘텐츠 없음':project.status);
  return `<article class="project-card" data-project="${escapeHtml(project.id)}"><div class="project-thumb"><i>▶</i><span>${project.duration}</span></div><div class="project-body"><div class="project-title"><h3>${escapeHtml(project.name)}</h3><span class="status ${project.status.toLowerCase()}">${escapeHtml(label)}</span></div><p>${escapeHtml(project.file)} · ${project.size} · 오디오 ${project.tracks}트랙</p><div class="project-numbers"><span><b>${project.candidates}</b> 후보</span><span><b>${project.episodes}</b> 에피소드</span><small>${escapeHtml(project.updated)}</small></div><div class="mini-progress"><i style="width:${project.progress}%"></i></div><button class="delete-project" data-delete-project="${escapeHtml(project.id)}" aria-label="${escapeHtml(project.name)} 프로젝트 삭제">삭제</button></div></article>`;
}

function workspaceView() {
  const active = projects().find(project=>!['NO_CONTENT','PUBLISHED','REVIEW_PENDING','FAILED'].includes(project.status));
  const activeSummary = active ? `<article class="active-project"><div class="active-top"><div><span class="pulse"></span><b>최근 작업</b></div><button data-project="${escapeHtml(active.id)}">상세 보기 →</button></div><h2>${escapeHtml(active.name)}</h2><p>${escapeHtml(PIPELINE.find(stage=>stage.key===active.status)?.description||active.status)}</p><div class="active-progress"><i style="width:${active.progress}%"></i></div><div class="active-meta"><span><b>${active.progress}%</b> 전체 진행률</span><span><b>${active.candidates}</b> 발견 후보</span><span><b>${active.episodes}</b> 에피소드</span></div></article>` : `<article class="active-project"><div class="active-top"><div><b>대기 중</b></div></div><h2>실행 중인 분석이 없습니다</h2><p>새 방송을 등록하면 실제 처리 상태가 여기에 표시됩니다.</p></article>`;
  return `<div class="page">${pageHeader('AUTONOMOUS CONTENT PRODUCER','좋은 방송을, 완성된 콘텐츠로.','긴 생방송에서 사건을 이해하고 독립적인 YouTube 콘텐츠를 발견합니다.',`<button class="accent-button large" data-action="new-project">${icons.plus} 방송 가져오기</button>`)}
    <section class="hero-grid">${activeSummary}
      <article class="quick-upload" data-action="new-project"><span>＋</span><h3>새 방송 분석</h3><p>로컬 MP4 또는 MKV 경로를 입력하세요</p><small>멀티트랙 방송 원본 지원</small></article></section>
    <div class="section-heading"><div><h2>최근 프로젝트</h2><p>진행 중이거나 최근 완료된 방송입니다</p></div><button data-view="projects">전체 보기 →</button></div>
    <section class="project-grid">${projects().map(projectCard).join('')}</section>
    <section class="dashboard-grid"><article class="panel"><h3>저장된 제작 지식</h3><p>레퍼런스 ${state.references.length}개 · 제작 패턴 ${state.knowledge.length}개</p></article>
    <article class="panel"><h3>캘리브레이션</h3><p>${state.calibrations.length}개 프로파일</p><button data-view="calibration">측정 결과 보기</button></article></section>
  </div>`;
}

function projectsView() {
  return `<div class="page">${pageHeader('PROJECT LIBRARY','프로젝트','저장된 방송 프로젝트입니다.')}<p>전체 ${projects().length}개</p><section class="project-grid">${projects().map(projectCard).join('')||'<p>아직 등록된 프로젝트가 없습니다.</p>'}</section></div>`;
}

function pipeline(project) {
  const index = PIPELINE.findIndex(stage => stage.key === project.status);
  const terminal = ['NO_CONTENT', 'PUBLISHED'].includes(project.status);
  const current = index >= 0 ? index : terminal ? PIPELINE.length : -1;
  const step = state.job?.steps?.findLast(s=>s.status==='RUNNING')?.step || '';
  const friendlyStep = step.startsWith('STT_') ? `음성을 글로 변환 중 · ${Number(step.slice(4))+1}번째 구간`
    : step.startsWith('VISION_ANALYSIS') ? '원본 화면을 분석하는 중'
    : step.startsWith('UNDERSTANDING_') ? `앞선 사건과 이어지는 맥락 분석 중 · ${Number(step.slice(14))+1}번째 구간`
    : step.startsWith('RENDER_') ? '선택한 폴더에 편집 영상을 만드는 중'
    : step.startsWith('SUBTITLES_') ? '발화 시각과 자막을 맞추는 중'
    : step.startsWith('SUBTITLE_STYLE_') ? '새 영상의 대사와 학습한 자막 예시를 비교하는 중'
    : ({LONGFORM_COMPOSE:'전체 주제에 맞춰 사건을 연결하고 롱폼을 편집하는 중',PROBE:'원본 영상 정보 확인 중',PREPROCESS:'원본의 음성 트랙 추출 중',SCAN_PLAN:'원본 전체 분석 구간 준비 중',AI_PRODUCER:'대사를 바탕으로 사건을 연결하고 편집 구간을 고르는 중'})[step] || step;
  const rawError = project.status === 'FAILED' && !state.job?.running
    ? (project.raw?.error_message || state.job?.steps?.findLast(s=>s.status==='FAILED')?.error_message || '') : '';
  const errorSummary = rawError ? String(rawError).trim().split(/\r?\n/).filter(Boolean).at(-1).replace(/^[\w.]+(?:Error|Exception):\s*/, '') : '';
  const message = errorSummary
    || (state.job?.running && state.job?.model_progress)
    || (state.job?.running && project.status==='PLANNING' && !step ? '선택한 후보의 대사를 편집하고 맥락을 검토하는 중' : '')
    || (!state.job?.running && project.status==='EVALUATING'
      ? (state.logs.find(row=>row.stage==='EVALUATING')?.message || '후보별 제작 보류 이유를 확인하세요.') : '')
    || (project.status === 'REVIEW_PENDING' ? (state.episodes.some(e=>e.render_status!=='COMPLETE')?'선택한 영상 저장 완료 · 나머지 영상은 아직 제작되지 않았습니다.':'영상 생성 완료 · 실제 영상을 재생하고 검수해 주세요.') : friendlyStep)
    || (project.status === 'NO_CONTENT' ? '제작 가치가 있는 콘텐츠가 없어 정상 종료되었습니다.' : `현재 상태 · ${project.status}`);
  return `<section class="pipeline panel"><div class="pipeline-row">${PIPELINE.map((s,i)=>`<div class="stage ${i<current||terminal?'done':i===current?'current':''}"><i>${i<current||terminal?'✓':i+1}</i><span>${s.label}</span></div>${i<PIPELINE.length-1?'<hr>':''}`).join('')}</div><div class="progress-copy"><span><b>${escapeHtml(message)}</b></span><span>전체 진행률 <b>${project.progress}%</b></span></div>${rawError?`<details><summary>오류 상세</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${escapeHtml(rawError)}</pre></details>`:''}${understandingContextStatusNotice(project.status,state.job?.running,state.logs)}<div class="progress"><i style="width:${project.progress}%"></i></div>${state.job?.external_owner?'<p>다른 창에서 작업을 실행하거나 대기하고 있습니다. 중단하려면 작업을 시작한 창을 이용하세요.</p>':state.job?.running?'<button class="secondary-button cancel-job" data-action="cancel-analysis">작업 중단</button>':(['QUEUED','FAILED','UNDERSTANDING'].includes(project.status)?'<button class="secondary-button" data-action="resume-analysis">다시 실행 / 재개</button>':'')}</section>`;
}

function candidateCard(c) {
  return `<article class="candidate ${state.selectedCandidate===c.id?'selected':''}" data-candidate="${escapeHtml(c.id)}" tabindex="0"><div class="candidate-head"><span class="candidate-no">${escapeHtml(c.displayId || c.id)}</span><span class="decision" style="--tone:${c.color}"><i></i>${escapeHtml(c.decision)}</span><span class="score">독립성 <b>${c.score}</b></span></div><h3>${escapeHtml(c.title)}</h3><p>${escapeHtml(c.summary)}</p><div class="candidate-meta"><span>◷ ${escapeHtml(c.time)}</span><span>▱ 장면 ${c.scenes}개</span>${c.tags.map(t=>`<em>${escapeHtml(t)}</em>`).join('')}</div></article>`;
}

function candidateDetail(c) {
  const episode=selectEpisode(state.episodes,c.id,null);
  const ready=episode?.render_status==='COMPLETE'&&episode.output_mp4_path;
  return `<div class="detail-top"><div><span class="eyebrow">후보 ${escapeHtml(c.displayId)}</span><h2>${escapeHtml(c.title)}</h2></div></div>
  <div class="candidate-video-link"><div><b>연결된 완성 영상</b><p>${ready?'실제 출력된 영상으로 편집 결과를 확인하세요.':'영상 생성이 완료되면 이곳에서 재생할 수 있습니다.'}</p></div>${ready?`<button class="output-play" data-action="open-output" data-episode="${escapeHtml(episode.episode_id)}">▶ 재생</button>`:''}</div>
  <div class="section-title"><span>편집 판단 근거</span><b>연결된 사건 ${c.scenes}개</b></div>
  ${candidateSoundGroundingHtml(c.id,episode,escapeHtml)}
  <div class="fact-row"><span>주요 인물</span><b>${escapeHtml(c.people.join(' · '))}</b></div><div class="fact-row"><span>필요 맥락</span><b>${escapeHtml(c.context)}</b></div><div class="insight"><span>✦</span><div><b>AI 판단 근거</b><p>${escapeHtml(c.reason)}</p></div></div>${candidateEvidenceHtml(c.raw,state.events,escapeHtml,state.candidateEvidence.has(c.id))}${episode?'':'<p>이 후보의 편집안은 아직 없습니다. 후보 승인만으로 영상이 생성되지는 않습니다.</p>'}<div class="detail-actions"><button class="secondary" data-action="edit-plan" ${episode?'':'disabled'}>편집 계획 보기</button><button class="accent-button" data-action="approve">후보 승인 <span>→</span></button></div>`;
}

function outputStoryFlowHtml(episode) {
  const mixed=episode.metadata?.mixed_timeline;
  if(Array.isArray(mixed)&&mixed.length){
    return `<div class="output-path-label">롱폼 구성 흐름</div><ol>${mixed.map(item=>`<li><b>${item.kind==='visual'?'화면 장면':'대사 장면'} · ${escapeHtml(item.role||'')}</b>${item.connection?`<p>${escapeHtml(item.connection)}</p>`:''}</li>`).join('')}</ol>`+sourceRetrievalHtml(episode.metadata?.source_retrieval,escapeHtml);
  }
  const chapters=episode.metadata?.chapter_plan||[];
  const flow=chapters.length?`<div class="output-path-label">롱폼 구성 흐름</div><ol>${chapters.map(ch=>`<li><b>${escapeHtml(ch.role||ch.summary)}</b><p>${escapeHtml(ch.connection||'')}</p></li>`).join('')}</ol>`:'';
  return flow+sourceRetrievalHtml(episode.metadata?.source_retrieval,escapeHtml);
}

function mixedVisualReviewHtml(episode) {
  const comparisonNotice=mixedCandidateComparisonNotice(episode.metadata,escapeHtml)+jointSelectionNotice(episode.metadata,escapeHtml)+replayOccurrenceNotice(episode.metadata,escapeHtml)+learnedDialogueReuseNotice(episode.metadata,escapeHtml);
  const supportNotice=mixedVisualSupportHtml(episode.metadata,escapeHtml);
  const review=episode.metadata?.mixed_visual_review;
  const sequenceReview=episode.metadata?.mixed_sequence_review;
  const reuseOrderNote=sequenceReview?.dialogue_reuse_order_changed
    ? '<p>혼합 편집에서 대사 순서가 바뀌었습니다. 반복 대사의 최종 위치는 롱폼 구성 흐름에서 확인할 수 있습니다.</p>' : '';
  const sequenceNotice=sequenceReview
    ?`<p class="${sequenceReview.decision==='APPROVE'?'':'warning-text'}">${sequenceReview.decision==='APPROVE'?'대사·화면 순서 검토':'대사·화면 순서 재검토 필요'} · ${escapeHtml(sequenceReview.reason||'')}<br>이미 선택된 컷의 순서를 검토한 결과입니다. 장면 선택·제외는 별도입니다.</p>${reuseOrderNote}`:'';
  const reapply=episode.metadata?.mixed_style_reapply;
  const notice=reapply?.composition_replanned===false&&reapply.reason
    ?`<p class="warning-text">${escapeHtml(reapply.reason)}</p>`:'';
  const excluded=Array.isArray(reapply?.visual_decisions)?reapply.visual_decisions.filter(item=>item.decision==='EXCLUDE'):[];
  const excludedHtml=excluded.length?`<p>이전 화면 장면 제외</p><ul>${excluded.map(item=>`<li>원본 ${Number(item.start_sec).toFixed(1)}–${Number(item.end_sec).toFixed(1)}초 · ${escapeHtml(item.reason||'')}</li>`).join('')}</ul>`:'';
  if(!review)return comparisonNotice+supportNotice+sequenceNotice+notice+excludedHtml;
  const insertions=Array.isArray(episode.metadata?.mixed_visual_insertions)?episode.metadata.mixed_visual_insertions:[];
  const approved=review.decision==='APPROVE'&&insertions.length>0;
  const reason=review.reason?`<p>${escapeHtml(review.reason)}</p>`:'';
  const scope=episode.metadata?.mixed_visual_comparison_scope==='partial'
    ?'<p class="warning-text">화면 후보를 나누어 비교해 후보들 사이의 관계 일부를 놓쳤을 수 있습니다.</p>':'';
  const limited=Number(review.outside_selected_samples_omitted)>0
    ?'<p class="warning-text">선택된 구간 밖 화면 샘플은 이 검토에 포함하지 않았습니다.</p>':'';
  const details=approved?`<p>샘플 화면을 바탕으로 추가한 구간입니다. 실제 움직임과 컷 경계를 재생하며 확인해 주세요.</p><ul>${insertions.map(item=>`<li>원본 ${Number(item.start_sec).toFixed(1)}–${Number(item.end_sec).toFixed(1)}초 · ${escapeHtml(item.role||'')}<br>${escapeHtml(item.connection||'')}</li>`).join('')}</ul>`:'';
  const label=approved?'추가된 화면 장면 · 재생 검수 필요':review.decision==='APPROVE'&&excluded.length?'이전 화면 장면 제외':'화면 장면 추가 보류';
  return `${comparisonNotice}${supportNotice}<div class="output-path-label">${label}</div>${reason}${scope}${limited}${details}${sequenceNotice}${excludedHtml}${notice}`;
}

function audioContextNotice(episode) {
  const meta=episode.metadata||{};
  const used=meta.dialogue_audio_context_used
    ?'<p>대사 편집 판단에 같은 시간의 소리 관찰을 참고했습니다. 유사도 점수는 소리나 사건의 확정 근거가 아니며, 분석 누락은 무음이 아닙니다.</p>':'';
  const limited=meta.audio_context_scope==='partial'||meta.dialogue_audio_context_scope
    ?'<p class="warning-text">소리 관찰을 나누어 검토해 소리 사이의 연결을 일부 놓쳤을 수 있습니다.</p>':'';
  return audioDiscoveryErrorNotice(meta,escapeHtml)+used+limited+soundGroundingHtml(meta.sound_grounding,escapeHtml);
}

function alignmentWarningPanel(episode) {
  if (episode.render_status==='COMPLETE' && ['external','none'].includes(episode.metadata?.subtitle_source)) return '';
  const output=state.job?.steps?.find(s=>s.step==='SUBTITLES_'+episode.episode_id)?.output;
  const rows=output?.alignment_review_segments||[];
  const rechecks=output?.recognition_rechecks||[];
  const review=rows.length?`<div class="output-path-label">자막 확인 필요 · ${rows.length}개 문장</div><p>아래 문장은 인식 내용이나 발화 시각을 확인해야 합니다. 문장별 이유와 실제 영상의 소리를 비교해 주세요.</p>${rows.map(row=>`<p><b>원본 ${Number(row.start_sec).toFixed(2)}–${Number(row.end_sec).toFixed(2)}초</b> · ${escapeHtml(row.text)}<br>${escapeHtml(row.reason)}</p>`).join('')}`:'';
  const speechList=items=>(items||[]).map(row=>`<li>${Number(row.start_sec).toFixed(2)}–${Number(row.end_sec).toFixed(2)}초 · ${escapeHtml(row.text)}</li>`).join('');
  return review+rechecks.map(item=>`<details><summary>음성 재확인 전후 비교 · 원본 ${Number(item.start_sec).toFixed(2)}–${Number(item.end_sec).toFixed(2)}초</summary><p>${item.status==='retranscribed'?'앞뒤 음성을 다시 인식해 자막에 반영했습니다. 정확성을 보장하는 결과는 아니며, 변경된 대사를 확인해 주세요.':'재확인에 실패해 이전 대사를 보존했습니다. '+escapeHtml(item.reason||'')}</p><b>이전 인식</b><ul>${speechList(item.original_segments)}</ul>${item.status==='retranscribed'?`<b>다시 인식한 대사</b><ul>${speechList(item.revised_segments)}</ul>`:''}</details>`).join('');
}

function outputPanel() {
  const rows=state.episodes;
  const analysisWorkspace=projects().find(project=>project.id===state.selectedProject)?.raw?.analysis_workspace_directory;
  const complete=rows.filter(isCurrentVideoSaved).length;
  const failed=rows.filter(e=>['FAILED','CANCELLED'].includes(e.render_status)).length;
  const running=Boolean(state.job?.running);
  const rendering=running&&state.job.steps?.some(s=>s.status==='RUNNING'&&
    ['RENDER_','SUBTITLES_','SUBTITLE_STYLE_'].some(prefix=>s.step.startsWith(prefix)));
  const composing=running&&state.job.steps?.some(s=>s.status==='RUNNING'&&s.step==='LONGFORM_COMPOSE');
  const editing=running&&projects().find(p=>p.id===state.selectedProject)?.status==='PLANNING'&&!state.job.steps?.some(s=>s.status==='RUNNING');
  const outputMessage=composing?'저장된 사건을 전체 주제와 흐름에 맞춰 롱폼으로 구성하고 있습니다.':editing?'선택한 후보의 불필요한 대사를 정리하고 맥락을 검토하고 있습니다.':rendering?'자막을 준비하고 선택한 폴더에 영상을 저장하고 있습니다.':running?'새 분석을 진행 중입니다. 아래 목록은 아직 갱신되지 않은 이전 작업 결과입니다.':failed?'중단된 영상부터 이어서 만들 수 있습니다.':complete===rows.length&&rows.length?'영상을 재생하고 편집 결과를 확인해 주세요.':'편집 계획이 준비된 영상을 파일로 만듭니다.';
  const labels={COMPLETE:'저장 완료',RUNNING:'제작 중',FAILED:'재시도 필요',PENDING:'대기 중',CANCELLED:'중단됨'};
  return `<section class="output-panel panel" aria-label="완성 영상">
    <div class="output-heading"><div><span class="eyebrow">내 영상</span><h2>현재 편집본 저장 <span>${complete} / ${rows.length}</span></h2><p>${outputMessage}</p></div>
    <button class="accent-button" data-action="compose-longform" ${running?'disabled':''}>주제에 맞춰 롱폼 만들기</button><button class="secondary-button" data-action="render-incomplete" ${running||!rows.length?'disabled':''}>${composing?'롱폼 제작 중…':editing?'기본 편집 중…':rendering?'영상 제작 중…':running?'분석 진행 중…':'영상 저장'}</button></div>
    <div class="output-folder"><label for="project-output-folder">영상 저장 폴더</label><div><input id="project-output-folder" placeholder="저장할 폴더를 직접 입력하거나 선택하세요" value="${escapeHtml(state.outputFolders[state.selectedProject]||'')}" ${running?'disabled':''}><button data-action="choose-project-output" ${running?'disabled':''}>폴더 선택</button></div><small>선택한 폴더에 MP4로 저장합니다. 이미 저장한 영상을 다시 만들려면 아래 옵션을 사용하세요.${analysisWorkspace?`<br>분석 중간 파일 기준 폴더: ${escapeHtml(analysisWorkspace)} · AICUT-작업 / 프로젝트별 폴더`:''}</small></div>
    <div class="output-folder"><label for="project-editing-style">이번 편집에 적용할 편집법</label><select id="project-editing-style" ${running?'disabled':''}><option value="">기본 편집</option>${state.projectStyles?.[state.selectedProject]&&!state.editingStyles.some(s=>s.style_id===state.projectStyles[state.selectedProject])?`<option value="${escapeHtml(state.projectStyles[state.selectedProject])}" selected>기존 편집법 · 목록에서 확인 필요</option>`:""}${state.editingStyles.map(s=>`<option value="${escapeHtml(s.style_id)}" ${state.projectStyles?.[state.selectedProject]===s.style_id?'selected':''}>${escapeHtml(s.category)} / ${escapeHtml(s.name)}</option>`).join('')}</select><small>미출력 영상에 편집법을 적용하거나 각 영상에서 새 버전을 만들 수 있습니다. 기존 영상과 검토는 유지됩니다.</small></div>
    <div class="output-folder" data-content-type-panel></div>
    <div class="output-list">${rows.map((e,i)=>{
      const ready=e.render_status==='COMPLETE'&&e.output_mp4_path;
      const status=Object.hasOwn(labels,e.render_status)?e.render_status:'PENDING';
      const title=e.metadata?.title||`영상 ${i+1}`;
      const kind=e.metadata?.composition_mode==='longform'?'롱폼':'사건별 클립';
      const pendingEffect=pendingStyleEffectStatus(e.metadata,e.render_status,ready);
      const statusClass=pendingEffect&&status==='COMPLETE'?'pending':status.toLowerCase();
      return `<article class="output-card"><div class="output-number" aria-hidden="true">${String(i+1).padStart(2,'0')}</div><div class="output-body"><div class="output-meta"><span class="output-status ${statusClass}"><i></i>${e.metadata?.basic_edit_rejection?'제작 보류':pendingEffect?pendingEffect.label:!e.metadata?.basic_edit_version?'기본 편집 전':ready&&e.metadata?.subtitle_review_required?'저장 완료 · 자막 확인 필요':labels[status]}</span><span>${kind} ${i+1}</span></div><h3>${escapeHtml(title)}${e.metadata?.version_origin?' · 새 버전':''}</h3>${e.metadata?.version_origin?`<p>적용할 편집법: ${escapeHtml(e.metadata.version_origin.style?.name||'기본 편집')}</p>`:''}${pendingEffect?`<p class="warning-text">${escapeHtml(pendingEffect.message)}</p>`:''}${understandingContextNotice(e.metadata,escapeHtml)}${e.metadata?.basic_edit_rejection?`<p class="warning-text">제작 보류: ${escapeHtml(e.metadata.basic_edit_rejection)}</p>`:""}<details data-output-detail="${escapeHtml(e.episode_id)}" ${state.outputDetails.has(e.episode_id)?'open':''}><summary>편집 이유 · 내용 · 저장 위치</summary><p>${escapeHtml(title)}</p>${outputStoryFlowHtml(e)}${topicComparisonNotice(e.metadata?.topic_comparison_scope)}${mixedVisualReviewHtml(e)}${audioContextNotice(e)}${alignmentWarningPanel(e)}${soundEffectPlanHtml(e.metadata?.style_edit_plan)}${screenCaptionPlanHtml(e.metadata?.style_edit_plan,escapeHtml)}${productionKnowledgeHtml(e.metadata?.production_knowledge,escapeHtml,e.metadata?.chapter_plan || [])}${learningApplicationHtml(e.metadata?.learning_effect_application,escapeHtml)}${pauseTighteningHtml(e.metadata?.pause_tightening,escapeHtml)}${cutTempoHtml(e.metadata?.cut_tempo,escapeHtml)}${punchInHtml(e.metadata?.punch_in_tempo,escapeHtml)}${subtitleLearningApplicationHtml(e.metadata?.subtitle_learning_application,e.render_status,escapeHtml)}${e.metadata?.motion_review_required?`<p class="warning-text">녹화 끊김 완화 · ${Number(e.metadata.motion_repaired_frames||0)}프레임 보정. 움직이는 글자와 물체의 왜곡 여부를 확인하세요.</p>`:''}${(e.metadata?.edit_report||[]).map(d=>`<p><b>${d.action==='KEEP'?'남김':'제외'}</b> · 원본 ${Number(d.start_sec).toFixed(1)}–${Number(d.end_sec).toFixed(1)}초<br>${escapeHtml(d.reason)}</p>`).join('')}${(e.metadata?.visual_evidence||[]).length?`<div class="output-path-label">화면에서 확인한 근거</div><p>구간별 샘플 화면이며, 사이의 움직임 전체를 확인한 결과는 아닙니다.</p>${e.metadata.visual_evidence.map(v=>`<p><b>원본 ${Number(v.source_time_sec).toFixed(1)}초</b><br>${escapeHtml(v.visible)}${v.uncertain?`<br>불확실: ${escapeHtml(v.uncertain)}`:''}</p>`).join('')}`:''}<div class="output-path-label">저장 위치</div><code>${escapeHtml(e.output_mp4_path||'영상 생성이 완료되면 저장 위치가 표시됩니다.')}</code></details></div><div class="output-action"><button class="secondary-button" data-action="create-version" data-episode="${escapeHtml(e.episode_id)}" ${running?'disabled':''}>선택한 편집법으로 새 버전 만들기</button><button class="secondary-button" data-action="render-one" data-episode="${escapeHtml(e.episode_id)}" ${running?'disabled':''}>${e.metadata?.basic_edit_version?'이 영상만 저장':'기본 편집 후 저장'}</button>${ready?`<button class="output-play" data-action="open-output" data-episode="${escapeHtml(e.episode_id)}" aria-label="영상 ${i+1} ${pendingEffect?'기존 영상 재생':'재생'}"><span aria-hidden="true">▶</span> ${pendingEffect?'기존 영상 재생':'재생'}</button>`:`<span class="output-hint">${status==='RUNNING'?'파일 생성 중':['FAILED','CANCELLED'].includes(status)?'이어서 만들 수 있어요':'완료 후 재생'}</span>`}</div></article>`;
    }).join('')||'<div class="output-empty">편집 계획이 준비되면 이곳에 영상이 표시됩니다.</div>'}</div>
    <details class="output-options"><summary>저장 폴더와 다시 만들기 안내</summary><p>만들기를 누르면 저장 폴더를 선택할 수 있습니다. 같은 폴더의 완료 영상은 그대로 사용합니다. 다른 폴더를 선택하면 새 파일을 만듭니다.</p><button class="secondary-button" data-action="render-all" ${running||!rows.length?'disabled':''}>폴더 선택 후 전체 다시 만들기</button></details>
  </section>`;
}

function reviewView() {
  const project=projects().find(x=>x.id===state.selectedProject) || projects()[0];
  const visibleCandidates = candidates();
  const c=visibleCandidates.find(x=>x.id===state.selectedCandidate) || visibleCandidates[0];
  if (!project) return `<div class="page">${pageHeader('BROADCAST ANALYSIS','프로젝트 없음','먼저 방송 프로젝트를 등록하세요.')}</div>`;
  const evaluationButton=`<button class="secondary-button" data-evaluate-discovery="${escapeHtml(project.id)}">콘텐츠 발견 평가</button>`;
  if (!c && !state.episodes.length) return `<div class="page">${pageHeader('BROADCAST ANALYSIS','콘텐츠 후보 검토','현재 발견된 콘텐츠 후보가 없습니다.',evaluationButton)}${pipeline(project)}${broadcastMemoryHtml(state.job?.steps,escapeHtml,formatDuration,state.memoryDetails.has(project.id),state.memoryEvidence.get(project.id))}</div>`;
  const emptyCandidates = '<p>현재 발견된 콘텐츠 후보가 없습니다.</p>';
  return `<div class="page review-page">${pageHeader('영상 작업실','내 영상 만들기','진행 상황을 확인하고 완성된 영상을 검토하세요.',`<div class="source"><span>▶</span><div><b>${escapeHtml(project.file)}</b><small>${project.duration} · ${project.size} · 오디오 ${project.tracks}트랙</small></div></div>`)}${pipeline(project)}${broadcastMemoryHtml(state.job?.steps,escapeHtml,formatDuration,state.memoryDetails.has(project.id),state.memoryEvidence.get(project.id))}
    <nav class="review-tabs" aria-label="작업 보기"><button data-review-tab="output" class="${state.reviewTab==='output'?'active':''}" aria-pressed="${state.reviewTab==='output'}">완성 영상 <span>${state.episodes.filter(e=>e.render_status==='COMPLETE'&&e.output_mp4_path).length}</span></button><button data-review-tab="candidates" class="${state.reviewTab==='candidates'?'active':''}" aria-pressed="${state.reviewTab==='candidates'}">편집 후보 검토 <span>${visibleCandidates.length}</span></button></nav>
    ${state.reviewTab==='output'?outputPanel():evaluationButton+(!c ? emptyCandidates : `
    <section class="workspace"><div class="list-pane panel"><div class="list-header"><div><h2>발견된 후보 <span>${visibleCandidates.length}</span></h2><p>방송에서 발견한 사건 후보를 검토하세요</p></div><div class="filters">${['전체','제작','결합 검토','보류','제작 안함'].map(x=>`<button class="${state.filter===x?'active':''}" data-filter="${x}">${x}</button>`).join('')}</div></div><div id="candidate-list">${visibleCandidates.filter(c=>state.filter==='전체'||c.decision===state.filter).map(candidateCard).join('')}</div></div><aside class="candidate-detail panel">${candidateDetail(c)}</aside></section>`)}
  </div>`;
}

function knowledgeLibrary() {
  const cards=state.knowledge.map(pattern=>{
    const evidence=pattern.evidence || [];
    const samples=evidence.length && evidence.every(item=>Number.isFinite(item.at_sec) && item.observation);
    const details=samples ? `<ul>${evidence.map(item=>
      `<li>${formatLearningTime(item.at_sec)} · ${escapeHtml(item.observation)}</li>`).join('')}</ul>` :
      `<pre>${escapeHtml(JSON.stringify(evidence,null,2))}</pre>`;
    return `<article class="knowledge-card"><span>${escapeHtml(pattern.kind)}</span>
      <h3>${escapeHtml(pattern.title)}</h3><p>${escapeHtml(pattern.description)}</p>
      <p>${samples ? '모델이 추정한 신뢰도' : '신뢰도'} ${Math.round(pattern.confidence*100)}%</p>
      <details><summary>판단 근거</summary>${details}</details></article>`;
  });
  return `<p>레퍼런스 ${state.references.length}개 · 제작 패턴 ${state.knowledge.length}개</p>
    <section class="knowledge-grid">${cards.join('') || '<p>저장된 제작 패턴이 없습니다.</p>'}</section>`;
}

async function refreshKnowledgeLibrary() {
  const [references,knowledge]=await Promise.all([api.references(),api.knowledgePatterns()]);
  state.references=references;
  state.knowledge=knowledge;
  const library=$('[data-knowledge-library]');
  if(library) library.innerHTML=knowledgeLibrary();
}

function knowledgeView() {
  const channels=[...new Set(state.projects.map(p=>p.raw?.channel_ref).filter(Boolean))];
  return `<div class="page">${pageHeader('CONTENT INTELLIGENCE','콘텐츠 지식','저장된 공개 레퍼런스와 제작 패턴입니다.')}
    ${referenceQueuePanel()}
    ${strategyPanel(channels,escapeHtml)}
    <div data-knowledge-library>${knowledgeLibrary()}</div></div>`;
}

const styleKinds={subtitle:'자막 내용·폰트·크기·위치·등장 방식',audio:'BGM·효과음·음량·등장 순서',transition:'화면 전환',framing:'확대·크롭·화면 배치',overlay:'이미지·그래픽·강조 효과',color:'색감',pacing:'컷 선택·순서·속도',other:'기타 편집 의도'};
function readableStyleParameters(p){
 const parts=[];
 if(p.intent_status==='hypothesis')parts.push('제작 의도 추정 · 제작자의 실제 의도나 시청자 반응이 확인된 것은 아님');
 if(p.situation)parts.push('사용된 상황: '+p.situation);
 if(p.possible_purpose)parts.push('추정 목적: '+p.possible_purpose);
 if(p.when_not_to_apply)parts.push('적용하지 않을 상황: '+p.when_not_to_apply);
 if(Array.isArray(p.limitations)&&p.limitations.length)parts.push('분석 한계: '+p.limitations.join(' / '));
 if(p.text)parts.push('자막 내용: '+p.text);
 if(p.position)parts.push('위치: '+p.position);
 if(p.color_hex)parts.push('글자 색: '+p.color_hex);
 if(p.outline_color)parts.push('외곽선 색 추정: '+p.outline_color);
 const height=subtitleGlyphHeightRatio(p);
 if(height!==undefined)parts.push('글자 높이 추정: 화면 높이의 '+(height*100).toFixed(1)+'%');
 else if((!Number.isInteger(p.line_count)||p.line_count<1)&&(p.height_ratio!=null||p.approximate_height_ratio!=null))parts.push('줄 수가 확인되지 않아 전체 상자 높이로 글자 크기를 추정하지 않음');
 if(p.font_family_candidate)parts.push('폰트 계열 후보: '+p.font_family_candidate+' (정확한 폰트명은 확인 필요)');
 if(p.appearance_changes)parts.push('등장·변화 관찰: '+p.appearance_changes);
 if(p.rms_dbfs!==undefined)parts.push('평균 음량: '+(p.rms_dbfs===null?'무음':Number(p.rms_dbfs).toFixed(1)+' dBFS'));
 if(p.ranked_labels)parts.push('소리 후보 순위: '+p.ranked_labels.map(x=>x.label).join(' → ')+' (확률이 아님)');
 if(p.source_comparison){const c=p.source_comparison;if(c.source_ranked_labels)parts.push('대응 원본 '+Number(c.source_start_sec).toFixed(2)+'–'+Number(c.source_end_sec).toFixed(2)+'초의 소리 후보: '+c.source_ranked_labels.map(x=>x.label).join(' → '));if(c.limitation)parts.push(c.limitation);}
 if(p.position_validation)parts.push(p.position_validation);
 if(p.size_validation)parts.push(p.size_validation);
 if(Number(p.line_count)>1)parts.push('관찰한 자막 '+p.line_count+'줄 · 전체 상자 높이를 글자 크기로 사용하지 않음');
 return parts.join(' · ');
}
function styleReview(job){
 const analysis=job.result.style_analysis||{};
 const observations=analysis.observations||[];
 const reference=subtitleReferenceDimensions(analysis);
 const outputResolution=job.result.output_resolution;
 const originalSize=Number.isInteger(outputResolution?.width)&&outputResolution.width>0&&Number.isInteger(outputResolution?.height)&&outputResolution.height>0
   ?`파일에 기록된 영상 크기: ${outputResolution.width}×${outputResolution.height}. `:'';
 return `<div class="style-review"><h3>완성본 편집 분석과 편집법 저장</h3><p>${escapeHtml((analysis.limitations||[]).join(' · '))}</p>${audioCoverageNotice(analysis,escapeHtml,formatDuration)}${visualAlignmentCoverageHtml(analysis.coverage,escapeHtml)}${fadeCoverageHtml(analysis.coverage,observations)}${failedPrincipleRangesHtml(analysis.principle_inference,escapeHtml,formatDuration)}<details><summary>시간별 관찰 근거 ${observations.length}개</summary>${observations.map((o,index)=>o.kind==='transition'&&o.basis==='paired_fade_samples'?fadeReviewHtml(o,index,escapeHtml):o.kind==='visual_alignment_candidate'?visualAlignmentCandidateHtml(o,index,escapeHtml,formatLearningTime):`<p><label><input type="checkbox" data-style-observation="${index}"> 이 관찰을 다음 편집의 참고 예시로 사용</label><b>${formatLearningTime(o.start_sec)}–${formatLearningTime(o.end_sec)} · ${escapeHtml(o.kind==='production_principle'?'상황별 제작 의도 추정':styleKinds[o.kind]||o.kind)}</b><br>${escapeHtml(o.description||'')}<br>${escapeHtml(o.evidence||'')}<br>${escapeHtml(visualSourceComparisonLabel(o.source_comparison))}<br>${escapeHtml(readableStyleParameters(o.parameters||{}))}${o.kind==='subtitle'?`<br><button data-subtitle-draft="${index}">이 관찰로 자막 설정 초안 채우기</button>`:''}</p>`).join('')}</details>
 <label>학습을 저장할 편집법<select class="style-existing"><option value="">새 편집법 만들기</option>${state.editingStyles.map(s=>`<option value="${escapeHtml(s.style_id)}">${escapeHtml(s.category)} / ${escapeHtml(s.name)}에 학습 추가</option>`).join('')}</select></label>
 <p>기존 편집법을 선택하면 이전 학습 예시와 규칙을 유지하고 확인한 내용을 추가합니다. 이름·카테고리와 출력 설정을 비워 두면 기존 값을 유지합니다.</p>
 <label>편집법 이름<input class="style-name" placeholder="예: ○○님 편집법"></label><label>카테고리<input class="style-category" list="style-categories" placeholder="예: 게임 / 요리 / 토크·인터뷰 (새 이름은 카테고리 목록에 추가됨)"></label>
 <p>선택한 관찰을 AI가 다음 편집의 참고 자료로 사용합니다. 아래 규칙은 직접 지시하고 싶은 사항이 있을 때만 입력하세요. 선택하지 않은 관찰은 전달하지 않습니다. 관찰의 측정 한계는 그대로 유지됩니다.</p>
 ${Object.entries(styleKinds).map(([kind,label])=>`<label>${label}<textarea data-style-rule="${kind}"></textarea></label>`).join('')}
 <details><summary>자막 모양 직접 지정</summary><p>비워 두면 AI가 선택한 편집법의 검토된 예시와 새 영상의 대사를 비교해 구절마다 자막 모양을 고릅니다. 맞는 예시가 없으면 기본 자막을 사용합니다. 모든 구절에 같은 모양을 쓰려면 사용할 글꼴과 설정을 입력하세요. 크기·여백·위치는 아래 기준 해상도의 픽셀입니다. 가로·세로 위치를 모두 비우면 기본 정렬 위치를 사용합니다. 출력 해상도가 달라지면 비례 조정합니다.</p><p class="subtitle-draft-note" role="status"></p><p>${originalSize}${reference?`화면 분석 프레임: ${reference.width}×${reference.height}.`:"분석 화면 크기를 확인할 수 없어 기준 해상도를 직접 입력해 주세요."}</p><label>기준 가로 해상도<input type="number" min="1" data-subtitle="reference_width" value="${reference?.width??''}"></label><label>기준 세로 해상도<input type="number" min="1" data-subtitle="reference_height" value="${reference?.height??''}"></label><label>폰트 이름<input data-subtitle="font_name" placeholder="설치된 폰트 이름"></label>${[['max_phrase_characters','자막 한 묶음의 최대 글자 수 (선택)'],['position_x','자막 기준점 가로 위치(px, 선택)'],['position_y','자막 기준점 세로 위치(px, 선택)'],['font_size','글자 크기'],['margin_v','상하 여백'],['margin_l','왼쪽 여백'],['margin_r','오른쪽 여백'],['outline','외곽선 두께'],['shadow','그림자 두께'],['fade_in_ms','자막 등장 페이드(ms)'],['fade_out_ms','자막 퇴장 페이드(ms)']].map(([key,label])=>`<label>${label}<input type="number" min="0" data-subtitle="${key}"></label>`).join('')}<label>위치<select data-subtitle="alignment">${[[1,'왼쪽 아래'],[2,'아래 가운데'],[3,'오른쪽 아래'],[4,'왼쪽 중앙'],[5,'정중앙'],[6,'오른쪽 중앙'],[7,'왼쪽 위'],[8,'위 가운데'],[9,'오른쪽 위']].map(([v,l])=>`<option value="${v}">${l}</option>`).join('')}</select></label><label>글자 색<input type="color" data-subtitle="primary_color" value="#ffffff"></label><label>외곽선 색<input type="color" data-subtitle="outline_color" value="#000000"></label><label><input type="checkbox" data-subtitle="bold">굵게</label></details><details><summary>음악·화면 효과 실제 적용 설정</summary><p>새 영상의 사건과 편집 규칙에 따라 적용할 컷을 고릅니다. 새 편집법에서는 화면 페이드 시간을 비우면 승인한 예시의 방향과 길이를 참고합니다. 기존 편집법에 이미 지정한 길이는 편집법 수정 화면에서 지울 수 있습니다. 0을 입력하면 화면 페이드를 끕니다.</p><label>사용할 BGM 파일<input class="style-bgm" readonly></label><button data-style-audio>BGM 파일 선택</button>${soundEffectsHtml()}${[['bgm_gain_db','BGM 음량 조절(dB)'],['bgm_fade_in_sec','BGM 등장 페이드(초)'],['bgm_fade_out_sec','BGM 퇴장 페이드(초)'],['transition_sec','화면 검정 페이드(초)'],['zoom_ratio','확대 배율(현재 1~1.5)']].map(([key,label])=>`<label>${label}<input type="number" step="any" data-render-setting="${key}"></label>`).join('')}</details></div>`;
}
function stylePayload(panel){
 const style_id=$('.style-existing',panel)?.value;
 const previous=state.editingStyles.find(s=>s.style_id===style_id);
 if(style_id&&!previous)throw Error('학습을 추가할 편집법을 다시 선택하세요.');
 const name=$('.style-name',panel)?.value.trim()||previous?.name,category=$('.style-category',panel)?.value.trim()||previous?.category;
 if(!name||!category)throw Error('편집법 이름과 카테고리를 입력하세요.');
 const rules=Object.fromEntries($$('[data-style-rule]',panel).map(e=>[e.dataset.styleRule,e.value.trim()]));
 let subtitle_style=null;
 if(previous?.subtitle_style){
 subtitle_style=mergeSubtitleLearningEdits(previous.subtitle_style,$$('[data-subtitle]',panel));
 } else {
 if(!$('[data-subtitle="font_name"]',panel)?.value.trim() && $$('[data-subtitle]',panel).some(el=>!['reference_width','reference_height','font_name'].includes(el.dataset.subtitle)&&(el.dataset.subtitleTouched==='true'||(el.type==='number'&&el.value!==''))))throw Error('입력한 자막 설정을 적용하려면 사용할 폰트 이름을 입력하세요.');
 if($('[data-subtitle="font_name"]',panel)?.value.trim()){
 subtitle_style={};for(const el of $$('[data-subtitle]',panel)){let v=el.value;if(el.type==='number'){if(v===''&&['position_x','position_y','max_phrase_characters','margin_l','margin_r','outline','shadow','fade_in_ms','fade_out_ms'].includes(el.dataset.subtitle))continue;if(!v)throw Error('적용할 자막의 크기와 여백·효과 값을 입력하세요.');v=Number(v)}if(el.type==='checkbox')v=el.checked;if(el.type==='color')v=subtitleAssColor(v,previous?.subtitle_style?.[el.dataset.subtitle]);if(el.dataset.subtitle==='alignment')v=Number(v);subtitle_style[el.dataset.subtitle]=v;}}
 }
 const render_settings={};for(const el of $$('[data-render-setting]',panel)){if(el.value!=='')render_settings[el.dataset.renderSetting]=Number(el.value)}const bgm=$('.style-bgm',panel)?.value;if(bgm)render_settings.bgm_path=bgm;const sounds=soundEffectsPayload(panel);if(sounds.length)render_settings.sound_effects=sounds;return {name,category,rules,subtitle_style,render_settings,...(style_id?{style_id}:{})};
}
function learningView() {
  return `<div class="page">${pageHeader('EDITING EXAMPLES','편집법 학습','원본과 완성 영상을 비교하고, 확인한 편집 예시를 다음 자동 편집에 반영합니다.')}
  ${fontCandidatesPanel()}${colorGradePanel()}
  ${categoryManagerHtml(state.contentCategories,escapeHtml)}
  ${referenceFormHtml(state.referenceInput,escapeHtml)}${referenceJobsHtml(state.referenceJobs,state.editingStyles,state.contentCategories,escapeHtml)}
  <section class="panel style-library"><h3>저장된 편집법</h3><datalist id="style-categories">${[...new Set([...state.contentCategories.map(c=>c.name),...state.editingStyles.map(s=>s.category)])].map(c=>`<option value="${escapeHtml(c)}">`).join('')}</datalist>${state.editingStyles.map(s=>styleEditorHtml(s,styleKinds,escapeHtml)).join('')||'<p>비교 결과를 검토하고 이름·카테고리를 지정하면 여기에 저장됩니다.</p>'}</section>
  <section class="panel learning-form">${[['source','원본 영상'],['output','마음에 드는 완성 영상']].map(([role,label])=>{const input=state.learningInputs[role];return `<div class="learning-input"><label for="learning-${role}-kind">${label}</label><select id="learning-${role}-kind" data-learning-kind="${role}"><option value="local" ${input.kind==='local'?'selected':''}>로컬 파일</option><option value="youtube" ${input.kind==='youtube'?'selected':''}>유튜브 링크</option></select><input id="learning-${role}" data-learning-value="${role}" value="${escapeHtml(input[input.kind])}" ${input.kind==='local'?'readonly':''} placeholder="${input.kind==='local'?'영상 파일을 선택하세요':'https://www.youtube.com/watch?v=…'}" aria-label="${label} ${input.kind==='local'?'파일 경로':'유튜브 링크'}"><label>대사 오디오 트랙 (첫 트랙 0)<input type="number" min="0" step="1" data-learning-track="${role}" id="learning-${role}-track" value="${input.track??(role==='source'?(state.settings?.stt_track_index??0):0)}"></label>${input.kind==='local'?`<button data-learning-file="${role}">${label} 선택</button>`:''}</div>`}).join('')}
  <p>원본과 완성본에 로컬 파일과 유튜브 링크를 각각 선택할 수 있습니다. 유튜브는 최초 실행 시 가져오기 도구를 설치하며, 분석 후 다운로드한 임시 영상은 삭제하고 대사와 비교 결과를 남깁니다.</p>
  <label for="learning-workspace">학습 작업 폴더</label><div><input id="learning-workspace" value="${escapeHtml(state.learningWorkspace)}" readonly placeholder="임시 영상과 분석 파일을 둘 폴더 선택"><button data-action="choose-learning-workspace">폴더 선택</button></div><p>유튜브 영상을 가져올 때는 여유 공간이 있는 폴더를 선택해 주세요. 프로그램이 갑자기 종료되면 선택한 폴더의 AICUT-편집법-작업에 임시 파일이 남을 수 있습니다.</p>
  <label><input id="style-visual-search" type="checkbox" ${state.visualSearchEnabled?'checked':''}> 대사 없이도 원본 화면 후보 검색</label>
  <p>원본 전체를 직접 정한 간격으로 읽어 완성본과 흑백 화면 무늬를 비교합니다. 원본이 길거나 간격이 짧으면 시간이 오래 걸립니다. 비교에 사용한 화면 이미지는 별도로 저장하지 않습니다. 후보 순위는 일치 확률이 아니고 맞는 장면이 없을 수도 있습니다.</p>
  <label>원본 화면 검색 간격(초)<input id="source-visual-interval" type="number" min="0" step="any" value="${escapeHtml(state.visualSearchInterval)}" placeholder="직접 입력"></label><label>완성본 화면마다 표시할 후보 수<input id="source-visual-count" type="number" min="1" step="1" value="${escapeHtml(state.visualSearchCount)}" placeholder="직접 입력"></label><p>후보 수는 콘텐츠 개수가 아닌 검색 표시 수입니다. 같은 점수의 후보는 함께 표시합니다.</p>
  <div class="style-analysis-options"><label>원본의 음악·효과음 비교 트랙 (첫 트랙 0)<input id="style-source-audio-track" type="number" min="0" step="1" value="0"></label><label>완성본의 음악·효과음 분석 트랙 (첫 트랙 0)<input id="style-audio-track" type="number" min="0" step="1" value="${state.learningAudioTrack}"></label><p>각 영상에서 배경음악과 효과음이 함께 들리는 트랙을 선택하세요. 대사 비교 트랙과 따로 지정할 수 있습니다. 대응하는 원본 소리도 비교합니다.</p><label>화면 분석 Ollama 모델<input id="style-vision-model" value="${escapeHtml(state.settings?.vision_model||'')}" placeholder="실행 환경에서 화면 분석 모델을 선택하거나 이름을 입력하세요"></label><label>화면 확인 간격(초)<input id="style-interval" type="number" min="0.01" step="0.1" value="2"></label><label>소리 확인 간격(초)<input id="style-audio-interval" type="number" min="0.01" step="0.1" value="5"></label><p>완성본 전체에 걸쳐 화면과 소리를 일정 간격으로 확인합니다. 간격을 줄이면 짧은 효과를 더 자세히 확인하지만 시간이 늘어납니다. 화면·자막·전환 관찰과 음악·효과음 후보를 검토한 뒤 편집법으로 저장합니다.</p></div>
  <label><input id="style-audio-download" type="checkbox"> 소리 분석용 CLAP 모델이 없으면 다운로드</label><p>실행 환경에서 지정한 모델 저장 폴더를 사용합니다. 선택하지 않으면 설치된 모델만 사용합니다.</p>
  <label><input id="style-skip-audio" type="checkbox" ${state.learningSkipAudio?'checked':''}> 음악·효과음 분석 건너뛰고 화면만 비교</label><p>선택하면 음악·효과음은 학습하지 않습니다. 영상에 오디오가 있으면 대사 비교용 음성 인식은 계속 필요합니다.</p>
  <button data-action="compare-editing">두 영상 비교 시작</button><button data-action="refresh-learning">진행 상태 새로고침</button></section>
  ${state.learningJobs.map(job=>`<section class="panel" data-learning-job="${escapeHtml(job.job_id)}"><h3>${escapeHtml(job.output_path.split(/[\\/]/).pop())} · ${escapeHtml(job.execution_owner==='unknown'?'실행 여부 확인 필요':({QUEUED:'대기',RUNNING:'대사 비교 중',REVIEW_PENDING:'대응 구간 검토 필요',APPROVED:'학습 예시 저장됨',FAILED:'비교 실패',CANCELLED:'취소됨',INTERRUPTED:'중단됨'})[job.status]||job.status)}</h3><p>원본: ${escapeHtml(job.source_path)}</p><p>완성본: ${escapeHtml(job.output_path)}</p>${job.result.workspace_job_directory?`<p>학습 작업 위치: ${escapeHtml(job.result.workspace_job_directory)}</p>`:''}${job.execution_owner==='unknown'?'<p class="warning-text">이 앱에서 이전 작업의 실행 여부를 확인할 수 없어 임시 영상을 자동으로 삭제하지 않았습니다.</p>':''}<p role="status">${escapeHtml(job.error||job.result.cleanup_warning||job.result.stage||'')}</p>
  ${['QUEUED','RUNNING'].includes(job.status)&&job.execution_owner!=='unknown'?`<button data-cancel-learning="${escapeHtml(job.job_id)}">비교 취소</button>`:''}
  ${job.status==='APPROVED'&&job.result.style_export_pending?`<p class="warning-text">학습 예시는 저장됐지만 편집기 공유 파일을 갱신하지 못했습니다.</p><button data-retry-learning-export="${escapeHtml(job.job_id)}">편집기 공유 다시 시도</button>`:''}
  ${job.status==='REVIEW_PENDING'?`${styleReview(job)}<p>${escapeHtml(job.result.basis)} · 실제로 일치하는 행만 선택하세요.</p><div style="max-height:420px;overflow:auto"><table><thead><tr><th>확인</th><th>원본 시각 / 대사</th><th>완성본 시각 / 대사</th><th>대응 근거</th></tr></thead><tbody>${(job.result.matches||[]).map((match,index)=>learningMatchRow(match,index,escapeHtml)).join('')}</tbody></table></div><label>다음 편집에 참고할 편집 의도<textarea class="learning-feedback" placeholder="예: 상황 설명을 남긴 뒤 반응 장면으로 이어 주세요."></textarea></label><button data-approve-learning="${escapeHtml(job.job_id)}">확인한 편집법과 대응 구간 저장</button>`:''}</section>`).join('')}</div>`;
}

async function loadLearning() { await mutate(async()=>{let categories;[state.learningJobs,state.editingStyles,state.settings,categories,state.referenceJobs]=await Promise.all([api.learningJobs(),api.editingStyles(),api.settings(),api.contentCategories(),api.referenceLearningJobs()]);state.contentCategories=categories.categories;setView('learning')}); }

function calibrationView() {
  return `<div class="page">${pageHeader('CHANNEL CALIBRATION','캘리브레이션','저장된 측정 결과만 표시합니다.')}${state.calibrations.map(profile=>`<article class="panel"><h3>${escapeHtml(profile.name)}</h3><p>${escapeHtml(profile.channel_ref)} · ${escapeHtml(profile.measured_at)}</p><details><summary>측정 파라미터</summary><pre>${escapeHtml(JSON.stringify(profile.params,null,2))}</pre></details></article>`).join('')||'<p>측정된 프로파일이 없습니다.</p>'}</div>`;
}

async function loadProfile() {
  const [accounts,uploads,socialUploads]=await Promise.all([api.accounts(),api.uploads(),api.socialUploads().catch(()=>[])]);
  state.accounts=accounts;state.uploadJobs=uploads;state.socialUploads=socialUploads;
  state.profileProject=state.profileProject||state.selectedProject||state.projects[0]?.id||'';
  state.profileEpisodes=state.profileProject?await api.episodes(state.profileProject):[];
  if(state.view==='profile')setView('profile');
}
function profileView() {
  const yt=state.accounts?.youtube;
  return `<div class="page profile-page">${pageHeader('MY ACCOUNT','프로필 및 계정','이름, 메뉴 언어와 업로드 계정을 관리하세요.')}
  <section class="panel profile-settings"><h2>내 프로필</h2><label>이름<input id="account-name" maxlength="80" value="${escapeHtml(state.profile.name)}"></label><label>메뉴 언어<select id="account-language"><option value="ko" ${state.profile.language==='ko'?'selected':''}>한국어</option><option value="en" ${state.profile.language==='en'?'selected':''}>English</option></select></label><p>메뉴 언어를 변경합니다. 기존 영상 제목과 AI 분석 내용은 그대로 유지합니다.</p><button class="accent-button" data-action="save-profile">프로필 저장</button></section>
  <section class="panel profile-settings"><div class="output-heading"><h2>연결된 계정</h2><button data-action="refresh-accounts">연결 상태 확인</button></div>
  <article class="account-card"><div><h3>YouTube <span class="output-status ${yt?.connected?'complete':''}">${yt?.connected?'연결됨':yt?.configured?'로그인 필요':'앱 설정 필요'}</span></h3><p>완성된 영상을 검수한 뒤 비공개 또는 일부 공개로 업로드합니다.</p></div><button data-action="connect-youtube" ${!yt?.configured?'disabled':''}>YouTube 연결</button>${yt?.connected?'<button data-action="disconnect-youtube">앱에서 연결 해제</button>':''}</article>
  <details class="account-config"><summary>YouTube 앱 설정</summary><p>Google Cloud에서 만든 데스크톱 앱 OAuth 정보를 입력하세요. 비밀번호는 암호화해 저장하고 다시 표시하지 않습니다.</p><label>클라이언트 ID<input id="youtube-client" autocomplete="off"></label><label>클라이언트 보안 비밀번호<input id="youtube-secret" type="password" autocomplete="off"></label><button data-action="configure-youtube">앱 설정 저장</button></details>
  ${socialAccountsHtml(state.accounts?.social,escapeHtml)}</section>
  ${socialUploadHtml(state.accounts?.social,state.profileEpisodes||[],state.socialUploads||[],escapeHtml)}
  <section class="panel profile-settings"><h2>YouTube 업로드</h2><label>프로젝트<select id="upload-project">${state.projects.map(p=>`<option value="${escapeHtml(p.id)}" ${p.id===state.profileProject?'selected':''}>${escapeHtml(p.name)}</option>`).join('')}</select></label><label>저장된 영상<select id="upload-episode"><option value="">업로드할 영상을 선택하세요</option>${state.profileEpisodes.filter(e=>e.render_status==='COMPLETE'&&e.output_mp4_path).map((e,i)=>`<option value="${escapeHtml(e.episode_id)}">${i+1}. ${escapeHtml(e.metadata?.title||'영상')}</option>`).join('')}</select></label><label>업로드 제목<input id="upload-title" maxlength="100" placeholder="YouTube에 표시할 제목"></label><label>설명<textarea id="upload-description"></textarea></label>${thumbnailDesignHtml()}<label>공개 범위<select id="upload-privacy"><option value="PRIVATE">비공개</option><option value="UNLISTED">일부 공개 · 링크로 볼 수 있음</option></select></label><label class="review-consent"><input id="upload-reviewed" type="checkbox">영상을 확인했으며 선택한 계정으로 업로드하는 데 동의합니다.</label><button class="accent-button" data-action="profile-upload" ${yt?.connected?'':'disabled'}>YouTube에 업로드</button><p>${yt?.connected?'업로드 결과는 아래 목록에서 확인하세요.':'YouTube 계정을 먼저 연결하세요.'}</p><button data-action="refresh-accounts">업로드 상태 확인</button>${state.uploadJobs.map(j=>`<p>${escapeHtml(j.metadata?.title||'영상')} · ${escapeHtml(({QUEUED:'대기 중',UPLOADING:'업로드 중',RETRY_QUEUED:'재시도 대기',COMPLETE:'업로드 완료',FAILED:'실패'})[j.status]||j.status)} ${escapeHtml(j.error_message||'')} ${thumbnailUploadButton(j)}</p>`).join('')}</section></div>`;
}

const modelRoleNames={text:'내용 분석',vision:'화면 분석',speech:'음성 인식',alignment:'자막 음성 정렬'};
function modelDisplayName(m) { return m.roles.includes('speech') ? (m.id.match(/models--[^/\\]+--([^/\\]+)/)?.[1]||m.id.split(/[\\/]/).pop()) : m.id; }
let modelPollTimer;
function modelResultsHtml() {
  const report=state.modelReport||{}, inventory=state.modelInventory;
  const busy=['COMPARING','DOWNLOADING'].includes(report.status);
  const labels={IDLE:'비교 전',COMPARING:'비교 중',DOWNLOADING:'다운로드 중',COMPLETE:'완료',FAILED:'실패',CANCELLED:'취소됨',INTERRUPTED:'중단됨'};
  return `<p role="status"><strong>${labels[report.status]||'비교 전'}</strong> · ${escapeHtml(report.message||'설치된 모델을 확인한 뒤 비교할 수 있습니다.')}</p>
    ${report.total_bytes?`<progress max="${Number(report.total_bytes)}" value="${Number(report.downloaded_bytes||0)}"></progress><p>${(Number(report.downloaded_bytes||0)/1e9).toFixed(2)} / ${(Number(report.total_bytes)/1e9).toFixed(2)} GB</p>`:''}
    ${report.measured_at?`<p>비교 시각: ${escapeHtml(report.measured_at)} · 실행 및 모델 로딩 시간을 포함합니다.</p>`:''}
    ${Object.keys(report.selected||{}).length?`<p class="model-selected">자동 선택 결과: ${Object.entries(report.selected).map(([role,name])=>`${modelRoleNames[role]} — ${escapeHtml(name)}`).join('<br>')}</p>`:''}
    ${report.speech_note?`<p>${escapeHtml(report.speech_note)}</p>`:''}
    ${report.alignment_note?`<p>${escapeHtml(report.alignment_note)}</p>`:''}
    ${(report.results||[]).map((r,i)=>`<details data-model-result="${i}"><summary>${escapeHtml(r.model)} · ${modelRoleNames[r.role]} · ${r.error?'실행 실패':r.role==='speech'?`글자 오류율 ${(r.cer*100).toFixed(1)}%`:r.role==='alignment'?escapeHtml(alignmentResultSummary(r)):`${r.passed}/${r.total} 통과`} ${r.seconds!=null?`· ${r.seconds.toFixed(1)}초`:''}</summary>${r.error?`<p>${escapeHtml(r.error)}</p>`:r.role==='speech'?`<p>${escapeHtml(r.transcript)}</p>`:r.role==='alignment'?((r.words||[]).map(w=>`<p>${escapeHtml(w.word)} · ${w.aligned?`시작 ${escapeHtml(w.start_error_ms)}ms · 종료 ${escapeHtml(w.end_error_ms)}ms 차이`:'정렬하지 못함'}</p>`).join('')+(r.note?`<p>${escapeHtml(r.note)}</p>`:'')):(r.tests||[]).map(t=>`<p>${t.passed?'✓':'✗'} ${escapeHtml(t.test)} · ${t.seconds.toFixed(2)}초<br>정답: ${escapeHtml(JSON.stringify(t.expected))}<br>응답: ${escapeHtml(JSON.stringify(t.actual))}</p>`).join('')}</details>`).join('')}
    ${inventory?`<details><summary>설치 모델 ${inventory.models.length}개 · PC 정보</summary><p>${escapeHtml(inventory.hardware.detail)}</p>${inventory.models.map(m=>`<p>${escapeHtml(m.id)} · ${m.roles.map(r=>modelRoleNames[r]).join(', ')} · ${(m.size_bytes/1e9).toFixed(1)} GB</p>`).join('')}${inventory.errors.map(e=>`<p>${escapeHtml(e)}</p>`).join('')}</details>
    <h3>비교할 설치 모델 선택</h3><button data-model-action="select-all">전체 선택</button><button data-model-action="select-none">전체 해제</button>
    ${inventory.models.map(m=>`<label class="model-choice"><input type="checkbox" data-compare-model="${escapeHtml(m.id)}" ${state.modelChoices?.[m.id]!==false?'checked':''} ${busy?'disabled':''}>${escapeHtml(modelDisplayName(m))} · ${m.roles.map(r=>modelRoleNames[r]).join(' / ')}</label>`).join('')}
    <button data-model-action="compare" ${busy?'disabled':''}>선택한 모델 비교·적용</button>
    <h3>다운로드할 모델 직접 선택</h3><p>여러 모델을 체크한 뒤 다운로드하세요. 설치와 비교는 별도입니다. 미설치 모델의 실제 성능은 아직 측정되지 않았습니다.</p>
    <button data-model-action="catalog">공식 Ollama 전체 목록 불러오기</button>
    <label>모델 이름 또는 태그 직접 추가<input id="model-custom" value="${escapeHtml(state.modelCustom||'')}" placeholder="예: gemma3:4b, qwen3:8b"></label><button data-model-action="add-model">다운로드 후보에 추가</button>
    <p>공식 목록은 기본 태그(latest)입니다. 특정 크기·양자화 버전은 이름:태그로 추가하세요. 용량과 실행 가능 여부를 확인하고 선택하세요. 임베딩 전용 모델은 편집 기획 비교 대상이 아닙니다.</p>
    <label>다운로드 목록 검색<input id="model-filter" value="${escapeHtml(state.modelFilter||'')}" placeholder="예: qwen, gemma, whisper"></label>
    <div class="model-catalog">${[...new Map([...(inventory.downloads||[]),...(state.modelCatalog||[])].map(m=>[m.id,m])).values()].map(m=>`<label class="model-choice"><input type="checkbox" data-download-choice="${escapeHtml(m.id)}" ${state.modelDownloadChoices?.[m.id]?'checked':''} ${busy?'disabled':''}>${escapeHtml(m.id)} · ${m.installed?'설치됨':m.size_gb?`약 ${m.size_gb} GB`:'용량 미확인'}${m.roles.length?' · '+m.roles.map(r=>modelRoleNames[r]).join(' / '):''}</label>`).join('')}</div>
    <button class="accent-button" data-model-action="download" ${busy?'disabled':''}>선택한 모델 다운로드</button>
    ${report.status==='DOWNLOADING'?`<p>다운로드 ${report.queue_index||1}/${report.queue_total||1} · ${escapeHtml(report.model||'')}</p>`:''}
    ${(report.downloads||[]).map(d=>`<p>${escapeHtml(d.id)} · ${d.status==='COMPLETE'?'설치 완료':escapeHtml(d.error||d.status)}</p>`).join('')}
    <p>${escapeHtml(inventory.note)}</p>`:''}`;
}
function modelPanel() {
  return `<section class="panel model-selection"><h2>AI 모델 자동 선택</h2>
  <p>설치된 로컬 모델을 같은 문제로 비교하고, 기본 검사를 모두 통과한 모델 중 이 PC에서 빠른 모델을 자동 적용합니다. 내용 분석은 사건·시간·근거 확인 5문항, 화면 분석은 색·존재 여부 2문항으로 비교합니다. 실제 영상 편집 품질 전체를 평가하는 시험은 아닙니다.</p>
  <div class="model-actions"><button class="accent-button" data-model-action="compare">선택한 모델 비교·적용</button><button data-model-action="refresh">설치 모델 새로고침</button><button data-model-action="cancel">비교·다운로드 취소</button><button data-model-action="manual">다운로드 없이 직접 선택</button></div>
  <p>현재 방식: <strong id="model-mode">${state.settings?.model_selection==='auto'?'자동 비교 결과 사용':'직접 선택'}</strong>. 비교는 몇 분 이상 걸릴 수 있습니다. 비교 중에는 영상 분석을 시작할 수 없습니다.</p>
  <details><summary>음성 인식 정확도도 비교하기 · 선택 사항</summary><p>짧은 한국어 음성 파일과 사람이 확인한 정답 대사를 넣으세요. 같은 음성을 설치된 Whisper 모델에 입력해 글자 오류율이 가장 낮은 모델을 고릅니다. 비워 두면 기존 음성 모델을 유지합니다. 파일과 대사는 외부로 전송하지 않습니다.</p>
  <button data-model-action="sample">비교용 음성 파일 선택</button><label>음성 파일 경로<input id="model-sample" value="${escapeHtml(state.modelSample||'')}" placeholder="짧은 WAV 또는 MP3 파일"></label><label>정답 대사<textarea id="model-reference" placeholder="실제로 들리는 대사를 입력하세요">${escapeHtml(state.modelReference||'')}</textarea></label></details>
  <details><summary>자막 단어 경계 정확도도 비교하기 · 선택 사항</summary><p>짧은 음성에서 각 단어가 들리기 시작하고 끝나는 시각을 직접 듣고 입력하세요. 설치된 자막 정렬 모델이 같은 단어를 정렬한 시각과의 차이(ms)를 비교하고, 모든 단어를 정렬한 모델 중 평균 오차가 가장 작은 모델을 적용합니다. 비워 두면 기존 정렬 모델을 유지합니다.</p>
  <label>음성 파일 경로<input id="model-alignment-audio" value="${escapeHtml(state.modelAlignmentAudio||'')}" placeholder="짧은 WAV·MP3·영상 파일"></label><label>음성 트랙 번호 (첫 트랙 0)<input id="model-alignment-track" type="number" min="0" step="1" value="${escapeHtml(state.modelAlignmentTrack??'0')}"></label>
  <label>단어 경계 (한 줄에 "단어,시작초,종료초")<textarea id="model-alignment-words" rows="4" placeholder="안녕하세요,0.42,1.05">${escapeHtml(state.modelAlignmentWords||'')}</textarea></label></details>
  <div id="model-results">${modelResultsHtml()}</div></section>`;
}
async function refreshModels(inventory=false) {
  clearTimeout(modelPollTimer);
  try {
    state.modelReport=await api.modelStatus();
    if(inventory)state.modelInventory=await api.modelInventory();
    if(state.view==='settings') {
      const target=$('#model-results');
      if(target){const opened=[...target.querySelectorAll('details[open]')].map(el=>el.dataset.modelResult);target.innerHTML=modelResultsHtml();for(const el of target.querySelectorAll('details[data-model-result]'))el.open=opened.includes(el.dataset.modelResult);}
      const busy=['COMPARING','DOWNLOADING'].includes(state.modelReport.status);
      $$('[data-model-action="compare"], [data-model-action="download"]').forEach(el=>el.disabled=busy);
      bindModelActions();
    }
    if(['COMPARING','DOWNLOADING'].includes(state.modelReport.status))modelPollTimer=setTimeout(()=>refreshModels(),2000);
    else if(state.modelWasBusy){state.modelWasBusy=false;state.settings=await api.settings();state.modelInventory=await api.modelInventory();if(state.view==='settings'&&!state.modelManualOverride)setView('settings');}
  } catch(error){showActionError(error)}
}
function bindModelActions() {
  const filter=$('#model-filter');
  const filterModels=()=>$$('.model-catalog .model-choice').forEach(el=>{el.style.display=el.textContent.toLowerCase().includes((state.modelFilter||'').toLowerCase())?'':'none';});
  if(filter){filter.oninput=()=>{state.modelFilter=filter.value;filterModels();};filterModels();}
  $$('[data-compare-model]').forEach(el=>el.onchange=()=>{state.modelChoices||={};state.modelChoices[el.dataset.compareModel]=el.checked;});
  $$('[data-download-choice]').forEach(el=>el.onchange=()=>{state.modelDownloadChoices||={};state.modelDownloadChoices[el.dataset.downloadChoice]=el.checked;});
  const custom=$('#model-custom');if(custom)custom.oninput=()=>state.modelCustom=custom.value;
  const sample=$('#model-sample'),reference=$('#model-reference');
  if(sample)sample.oninput=()=>state.modelSample=sample.value;
  if(reference)reference.oninput=()=>state.modelReference=reference.value;
  for(const [id,key] of [['#model-alignment-audio','modelAlignmentAudio'],['#model-alignment-track','modelAlignmentTrack'],['#model-alignment-words','modelAlignmentWords']]){const field=$(id);if(field)field.oninput=()=>state[key]=field.value;}
  $$('[data-model-action]').forEach(el=>el.onclick=async()=>{
    const action=el.dataset.modelAction;
    if(action==='sample'){const path=await globalThis.aicutDesktop?.selectAudio();if(path){state.modelSample=path;$('#model-sample').value=path;}return;}
    if(action==='select-all'||action==='select-none'){state.modelChoices=Object.fromEntries((state.modelInventory?.models||[]).map(m=>[m.id,action==='select-all']));await refreshModels();return;}
    const result=await mutate(async()=>{
      if(action==='catalog'){state.modelCatalog=(await api.modelCatalog()).models;return true;}
      if(action==='add-model'){const id=(state.modelCustom||'').trim();if(!/^[a-z0-9][a-z0-9_.-]*:[a-z0-9][a-z0-9_.-]*$/.test(id)||id.includes('..')||id.includes('cloud'))throw new Error('로컬 모델 이름:태그를 입력하세요.');state.modelCatalog=[...(state.modelCatalog||[]),{id,roles:[]}];state.modelDownloadChoices||={};state.modelDownloadChoices[id]=true;state.modelCustom='';return true;}
      if(action==='download'){const ids=Object.entries(state.modelDownloadChoices||{}).filter(([,checked])=>checked).map(([id])=>id);if(!ids.length)throw new Error('다운로드할 모델을 선택하세요.');const result=await api.downloadModels(ids);state.modelWasBusy=true;return result;}
      if(action==='compare'){const alignment=alignmentReferencePayload(state.modelAlignmentAudio,state.modelAlignmentWords,state.modelAlignmentTrack??'0');const result=await api.compareModels({model_ids:(state.modelInventory?.models||[]).filter(m=>state.modelChoices?.[m.id]!==false).map(m=>m.id),audio:state.modelSample||'',reference:state.modelReference||'',...(alignment||{})});state.modelManualOverride=false;state.modelWasBusy=true;return result;}
      if(action==='cancel')return api.cancelModels();
      if(action==='manual'){state.modelManualOverride=true;state.settings=await api.manualModels();const mode=$('#model-mode');if(mode)mode.textContent='직접 선택';$('#env-ollama')?.scrollIntoView({block:'center'});$('#env-ollama')?.focus({preventScroll:true});toast('현재 모델을 유지합니다. 모델을 직접 지정하고 설정을 저장하세요.');return true;}
      return true;
    });
    if(result)await refreshModels(action==='refresh');
  });
}

function settingsView() {
  const settings=state.settings;
  if(!settings)return `<div class="page runtime-settings">${pageHeader('LOCAL RUNTIME','실행 환경','설치 상태를 확인하고 있습니다.')}<button data-action="check-environment">다시 확인</button></div>`;
  return `<div class="page runtime-settings">${pageHeader('LOCAL RUNTIME','실행 환경','설정은 사용자 데이터 폴더에 저장됩니다.')}
  ${modelPanel()}
  <section class="panel"><button data-action="check-environment">설치 상태 업데이트 확인</button><p role="status">${state.environmentCheckedAt?`마지막 확인: ${escapeHtml(state.environmentCheckedAt)}`:'설치 상태를 확인하세요.'}</p>
  ${Object.entries(state.environment?.tools||{}).map(([name,value])=>`<details><summary>${escapeHtml(name)} · ${value.ok?'확인됨':'확인 필요'}</summary><pre>${escapeHtml(value.detail)}</pre></details>`).join('')}
  <p id="install-progress"></p><details><summary>설치 도구 · 필요한 경우만 펼치기</summary><button data-action="install-ffmpeg">FFmpeg 다운로드 및 설치</button><button data-action="cancel-ffmpeg">설치 취소</button><p>공식 다운로드 페이지에서 안내하는 Gyan Windows 빌드를 SHA-256 확인 후 사용자 폴더에 설치합니다.</p></details>
  <p>NVIDIA GPU 표시는 하드웨어 확인 결과입니다. CUDA 모델 실행 성공을 보장하지 않습니다.</p></section>
  <section class="panel"><div class="form-grid">
  <label>음성·자막 모델 저장 폴더<input id="env-model-directory" value="${escapeHtml(settings.model_download_directory||'')}" placeholder="모델을 저장할 폴더의 절대 경로"></label><button class="btn" id="choose-model-directory" type="button">모델 저장 폴더 선택</button><p>다운로드 캐시도 이 폴더에 저장됩니다. Ollama 모델은 Ollama에 지정된 저장 위치를 사용합니다.</p>
  <label>FFmpeg 폴더<input id="env-ffmpeg" value="${escapeHtml(settings.ffmpeg_directory)}" placeholder="ffmpeg.exe와 ffprobe.exe가 있는 폴더"></label>
  <label>음성 인식용 Python<input id="env-python" value="${escapeHtml(settings.python_executable)}" placeholder="모델 실행 환경의 python.exe"></label>
  <label>음성 인식 실행기<select id="env-backend">${['whisperx','faster-whisper'].map(x=>`<option ${settings.stt_backend===x?'selected':''}>${x}</option>`).join('')}</select></label>
  <label>직접 선택 · Whisper 모델 폴더<input list="installed-speech-models" id="env-local-model" value="${escapeHtml(settings.local_model_path||'')}" placeholder="model.bin이 있는 폴더"></label><datalist id="installed-speech-models">${(state.modelInventory?.models||[]).filter(m=>m.roles.includes('speech')).map(m=>`<option value="${escapeHtml(m.id)}"></option>`).join('')}</datalist>
  <label>자막 정렬 모델 폴더 (선택 사항)<input id="env-alignment-model" list="installed-alignment-models" value="${escapeHtml(settings.subtitle_alignment_model||'')}" placeholder="비우면 기존 음성 인식 시각 사용"></label><datalist id="installed-alignment-models">${(state.modelInventory?.models||[]).filter(m=>m.roles.includes('alignment')).map(m=>`<option value="${escapeHtml(m.id)}"></option>`).join('')}</datalist><p>자막 정렬 모델은 선택한 출력 구간의 음성을 다시 비교합니다. 별도 다운로드 후 이 폴더를 선택하면 적용됩니다. 단어 시각은 검수가 필요하며, 일반 모델 비교 점수로 자동 적용하지 않습니다.</p><label>직접 선택 · 내용 분석 모델<input list="installed-text-models" id="env-ollama" value="${escapeHtml(settings.ollama_model||'')}" placeholder="예: qwen3:14b"></label>
  <label>직접 선택 · 화면 분석 모델<input list="installed-vision-models" id="env-vision" value="${escapeHtml(settings.vision_model)}"></label><datalist id="installed-text-models">${(state.modelInventory?.models||[]).filter(m=>m.roles.includes('text')).map(m=>`<option value="${escapeHtml(m.id)}"></option>`).join('')}</datalist><datalist id="installed-vision-models">${(state.modelInventory?.models||[]).filter(m=>m.roles.includes('vision')).map(m=>`<option value="${escapeHtml(m.id)}"></option>`).join('')}</datalist><label>음성 인식 트랙 번호(첫 트랙은 0)<input id="env-track" type="number" min="0" value="${settings.stt_track_index||0}"></label>
  <label>음성 인식 사용<input id="env-enabled" type="checkbox" ${settings.stt_enabled?'checked':''}></label>
  <label>WhisperX용 다운로드 모델<select id="env-model" ${settings.stt_backend==='faster-whisper'?'disabled':''}>${['tiny','base','small','medium','large-v3'].map(x=>`<option ${settings.model===x?'selected':''}>${x}</option>`).join('')}</select></label>
  <label>처리 장치<select id="env-device">${['cpu','cuda'].map(x=>`<option ${settings.device===x?'selected':''}>${x}</option>`).join('')}</select></label>
  <label>언어<input id="env-language" value="${escapeHtml(settings.language)}" placeholder="ko · 비우면 자동 감지"></label>
  <label>동시 처리 묶음 크기<input id="env-batch" type="number" min="1" max="64" value="${settings.batch_size}"></label>
  <label>재개 가능한 청크 길이(초)<input id="env-chunk" type="number" min="1" value="${settings.chunk_sec}"></label>
  <label>음성인식 모델 다운로드 허용<input id="env-download" type="checkbox" ${settings.allow_model_download?'checked':''}></label></div>
  <p><strong>위에서 자동 비교하거나 아래 값을 직접 지정할 수 있습니다.</strong> 자동 비교는 통과한 모델을 저장하며, 다운로드는 버튼을 눌렀을 때만 진행합니다. faster-whisper는 위의 ‘기존 Whisper 모델 폴더’를 사용하며, ‘WhisperX용 다운로드 모델’ 선택은 적용되지 않습니다. Ollama는 입력한 모델을 로컬에서 실행합니다.</p><p>기본 편집은 음성 대사와 선택한 화면 모델의 후보 구간 샘플을 함께 검토합니다. 화면 모델을 비우면 대사만 사용합니다. 샘플 사이의 행동과 사건 전체를 확인한 것은 아닙니다. 생성 영상은 검수가 필요합니다.</p>
  <div class="form-grid"><label>녹화 끊김 완화<input id="env-motion-enabled" type="checkbox" ${settings.motion_repair_enabled?'checked':''}></label><label>RIFE 실행 파일<input id="env-rife-executable" value="${escapeHtml(settings.rife_executable||'')}" placeholder="rife-ncnn-vulkan.exe 경로"></label><label>RIFE 모델 폴더<input id="env-rife-model" value="${escapeHtml(settings.rife_model_path||'')}" placeholder="rife-v4.6 폴더 경로"></label></div>
  <p>녹화 중 짧게 멈춘 화면을 찾아 GPU로 사이 프레임을 보정합니다. 영상 길이와 소리 시각은 유지합니다. 빠른 움직임·겹치는 물체는 왜곡될 수 있으므로 결과를 확인하세요. 설치된 모델만 사용하며 자동 다운로드하지 않습니다.</p>
  <button class="accent-button" data-action="save-environment">설정 저장</button></section>${updatePanelHtml(state.updateSettings,escapeHtml)}</div>`;
}

let installTimer;
async function watchInstallation() {
  clearTimeout(installTimer);
  try {
    const result=await api.ffmpegInstallStatus();
    const label=$('#install-progress');
    if(label)label.textContent=`${result.status} · ${(result.downloaded_bytes/1048576).toFixed(1)} MB ${result.error||''}`;
    if(['DOWNLOADING','VERIFYING'].includes(result.status))installTimer=setTimeout(watchInstallation,1000);
    else if(result.status==='COMPLETE'&&state.settings?.ffmpeg_directory!==result.directory)await loadEnvironment();
  } catch(error){showActionError(error)}
}

async function loadEnvironment() {
  if(state.environmentChecking)return;
  state.environmentChecking=true;
  $$('[data-action="check-environment"]').forEach(el=>{el.disabled=true;el.textContent='설치 상태 확인 중…'});
  try {
    state.environment=await api.environment();state.settings=state.environment.settings;state.environmentCheckedAt=new Date().toLocaleString('ko-KR');
    if(state.view==='settings'){setView('settings');watchInstallation();await refreshModels(true);}
  } catch(error){showActionError(error)}finally{state.environmentChecking=false; $$('[data-action="check-environment"]').forEach(el=>{el.disabled=false;el.textContent='설치 상태 업데이트 확인'});applyMenuLanguage()}
}

function logsView() {
  const rows = state.logs.map(log=>({time:new Date(log.created_at).toLocaleTimeString('ko-KR'),stage:log.stage,message:log.message,level:log.level||'INFO'}));
  return `<div class="page">${pageHeader('PROCESS OBSERVABILITY','처리 로그','멀티모달 분석과 콘텐츠 제작 파이프라인의 실행 기록입니다.',`<div class="live-indicator"><i></i>${state.runtimeOnline?'LIVE':'OFFLINE'}</div>`)}<div class="toolbar"><div class="search-field wide">${icons.search}<input placeholder="메시지 또는 상태 검색" /></div><div class="segmented"><button class="active">전체</button><button>정보</button><button>경고</button><button>오류</button></div><button class="secondary-button">로그 내보내기</button></div><section class="log-console"><header><span>TIME</span><span>STAGE</span><span>MESSAGE</span></header>${rows.map(log=>`<div><time>${escapeHtml(log.time)}</time><b>${escapeHtml(log.stage)}</b><p>${escapeHtml(log.message)}</p><span class="log-level ${log.level==='ERROR'?'error':log.level==='WARN'?'warn':''}">${escapeHtml(log.level)}</span></div>`).join('')}${rows.length?'':'<div class="empty-log">아직 기록된 작업 로그가 없습니다.</div>'}<footer><i></i> ${state.runtimeOnline?'새 이벤트를 기다리는 중...':'런타임 연결을 확인하세요.'}</footer></section></div>`;
}

function editPlanModal() {
  const source = state.timeline || [];
  const timeline = source.map(cut=>({
    order:cut.sequence_order, source:formatDuration(cut.source_start_sec), end:formatDuration(cut.source_end_sec),
    role:cut.scene_role, pacing:cut.pacing_mode, text:cut.pacing_reason||cut.speaker_tag,
    effect:cut.visual_effect?.type||'none', duration:cut.source_end_sec-cut.source_start_sec,
  }));
  const duration = timeline.reduce((total,cut)=>cut.pacing==='CUT'?total:total+(cut.duration||0),0);
  return `<div class="modal-backdrop"><section class="modal editor-modal"><header><div><span class="eyebrow">EDIT PLAN · ${escapeHtml(currentEpisode()?.episode_id || '')}</span><h2>비선형 편집 계획</h2><p>원본 시점과 관계없이 완성본 순서대로 구성됩니다.</p></div><button class="close" data-close>×</button></header><div class="editor-layout"><aside><h3>연결된 후보</h3><p>${escapeHtml(currentEpisode()?.candidate_ids?.join(', ') || '없음')}</p></aside><div class="timeline-editor"><div class="timeline-head"><span>순서</span><span>원본 구간</span><span>역할 / 대사</span><span>호흡</span><span>연출</span></div>${timeline.map(t=>`<article><i>⠿</i><b>${String(t.order).padStart(2,'0')}</b><time>${t.source}<small>${t.end}</small></time><span><b>${escapeHtml(t.role)}</b><small>${escapeHtml(t.text)}</small></span><em class="pacing ${t.pacing.toLowerCase()}">${t.pacing}</em><span class="effect">${escapeHtml(t.effect)}</span></article>`).join('')||'<p class="empty-state">생성된 편집 계획이 없습니다.</p>'}</div></div><footer><div><span>예상 길이</span><b>${formatDuration(duration)}</b><span>사용 장면</span><b>${timeline.filter(c=>c.pacing!=='CUT').length} / ${timeline.length}</b></div><button class="secondary-button" data-action="export-json">JSON 내보내기</button><button class="accent-button" data-action="package">검수 상태 확인 →</button></footer></section></div>`;
}

function packageModal() {
  const episode = currentEpisode();
  const metadata = episode?.metadata || {};
  return `<div class="modal-backdrop"><section class="modal package-modal"><header><h2>에피소드 검수</h2><button data-close>×</button></header>
    <p>렌더 상태: ${escapeHtml(episode?.render_status || '미생성')}</p>
    <p>결과 파일: ${escapeHtml(episode?.output_mp4_path || '없음')}</p>
    <p>제목: ${escapeHtml(metadata.title || metadata.title_options?.[0] || '미생성')}</p>
    <pre>${escapeHtml(metadata.description || '설명이 없습니다.')}</pre>
    <p>위 결과 파일을 재생해 확인한 뒤 승인하세요.</p>
    <label><input id="review-confirm" type="checkbox"> 실제 출력 영상을 확인했습니다.</label>
    <div class="modal-error" role="alert"></div>
    <footer><select id="privacy-status"><option value="PRIVATE">비공개</option><option value="UNLISTED">일부공개</option></select>
    <button data-action="publish" ${canPublish(episode)?'':'disabled'}>검수 승인 및 업로드 큐 등록</button></footer></section></div>`;
}

function newProjectModal() {
  return `<div class="modal-backdrop"><section class="modal new-project-modal"><header><h2>새 방송 분석</h2><button data-close>×</button></header>
  <div class="source-path-panel">${globalThis.aicutDesktop?'<button data-action="select-media">영상 파일 선택</button>':''}
  <label>원본 영상 경로<input class="source-path" placeholder="원본 영상의 절대 경로" autocomplete="off"></label></div>
  <div class="source-path-panel">${globalThis.aicutDesktop?'<button data-action="select-output">영상 저장 폴더 선택</button>':''}
  <label>완성 영상 저장 폴더<input class="output-path" placeholder="완성 영상을 저장할 폴더의 절대 경로" autocomplete="off"></label>
  <p>선택한 폴더에 편집 결과 MP4를 저장합니다. 원본 영상은 변경하지 않습니다.</p></div>
  <details class="source-path-panel"><summary>분석 작업 폴더 선택</summary>
  ${globalThis.aicutDesktop?'<button data-action="select-analysis-workspace">작업 폴더 선택</button>':''}
  <label>음성 추출과 분석 중간 파일을 저장할 폴더<input class="analysis-workspace-path" placeholder="비우면 완성 영상 저장 폴더 사용" autocomplete="off"></label>
  <p>선택한 폴더에 프로젝트별 AICUT-작업 폴더를 만듭니다. 장시간 영상의 오디오 중간 파일은 많은 공간을 사용할 수 있으며 프로젝트를 삭제해도 이 파일은 자동으로 지우지 않습니다.</p></details>
  <details class="source-path-panel"><summary>방송 소리 모델 분석 · CLAP</summary>
  <label><input type="checkbox" id="broadcast-sound-enabled"> 대사 외 웃음·음악 등 소리 후보도 로컬 모델로 분석</label>
  <label>소리 확인 간격(초)<input type="number" min="0.01" step="0.1" id="broadcast-sound-window" value="5"></label>
  <label><input type="checkbox" id="broadcast-sound-download"> 모델이 없으면 선택한 모델 폴더에 다운로드 허용</label>
  <label>기본 목록 대신 확인할 소리 설명 (선택 · 한 줄에 하나)<textarea id="broadcast-sound-labels" placeholder="비우면 말소리·웃음·박수·비명·환호·음악·효과음·게임 소리·폭발/총소리·불·괴물 울음·정적 등의 기본 후보 사용"></textarea></label>
  <p>실행 환경에서 선택한 모델 폴더·Python·CPU 또는 CUDA 장치를 사용합니다. 소리 점수는 후보와의 유사도이며 웃음이나 사건의 확정 결과가 아닙니다. 분석에는 시간과 저장 공간이 추가로 필요합니다.</p></details>
  <details class="source-path-panel"><summary>말 없는 구간 · 화면 변화와 소리 크기</summary>
  <label><input type="checkbox" id="activity-enabled" checked> 영상 전체의 화면 변화량과 소리 크기를 촘촘히 재서 갑자기 커지는 시각을 찾기</label>
  <p>1초에 4번 작은 화면끼리의 차이와 0.25초마다 소리 크기를 재고, 주변 1분보다 크게 튀는 시각을 '살펴볼 시각'으로 남깁니다. 화면 분석 모델이 있으면 정해진 간격 사이에 있는 그 시각의 화면도 추가로 봅니다. 무슨 일이 있었는지 판단하지는 않으며, 영상 전체를 한 번 더 읽으므로 시간이 걸립니다.</p></details>
  <details class="source-path-panel"><summary>화자 구분 · 목소리 묶기</summary>
  <label><input type="checkbox" id="speaker-diarization-enabled"> 음성 인식한 대사를 목소리 기준으로 화자별로 묶기</label>
  <label>같은 화자로 볼 유사도 기준 (0~1)<input type="number" min="0.01" max="0.99" step="0.01" id="speaker-threshold" value="0.9"></label>
  <label>최대 화자 수 (선택)<input type="number" min="1" step="1" id="speaker-max-count" placeholder="비우면 AI가 목소리로 판단"></label>
  <label><input type="checkbox" id="speaker-diarization-download"> 모델이 없으면 선택한 모델 폴더에 다운로드 허용 (약 400MB)</label>
  <p>대사 구간마다 목소리 특징을 비교해 SPEAKER_01, SPEAKER_02처럼 묶습니다. 사람 이름이나 신원은 확인하지 않습니다. 기본 기준 0.9는 영어 낭독 음성 4명 시험에서 네 명을 모두 나눈 값입니다(0.86은 두 명을 합침). 한국어 방송에서는 측정하지 않았으니 결과를 보고 조정하세요. 같은 사람이 여러 화자로 나뉘면 낮추고, 다른 사람이 합쳐지면 높이세요. 1초보다 짧은 대사는 화자를 정하지 않습니다.</p></details>
  <details class="source-path-panel"><summary>인물 기준 화면 · Shorts 세로 화면</summary>
  <label><input type="checkbox" id="framing-enabled"> 컷마다 주 인물 위치를 찾아 확대와 세로 화면의 기준으로 쓰기</label>
  <label>인물 검출 기준 점수 (0~1)<input type="number" min="0.01" max="0.99" step="0.01" id="framing-min-score" value="0.7"></label>
  <label><input type="checkbox" id="framing-download"> 모델이 없으면 선택한 모델 폴더에 다운로드 허용 (약 80MB)</label>
  <label>Shorts 세로 화면 구성<select id="shorts-vertical-mode">
    <option value="auto">자동: 인물이 있으면 인물 기준 자르기, 없으면 흐린 배경 채우기</option>
    <option value="subject_crop">인물 기준으로 세로 자르기 (사람이 없는 컷은 움직임이 몰린 곳 기준)</option>
    <option value="blur_fill">화면 전체 + 흐린 배경 채우기</option>
    <option value="split_facecam">위: 페이스캠 / 아래: 게임 화면</option></select></label>
  <fieldset id="shorts-facecam-region"><legend>원본 화면의 페이스캠 영역 (위아래 구성일 때, 0~1 비율)</legend>
    ${[['x','왼쪽 위치'],['y','위쪽 위치'],['width','너비'],['height','높이']].map(([key,label])=>`<label>${label}<input type="number" min="0" max="1" step="0.01" data-facecam="${key}"></label>`).join('')}</fieldset>
  <p>인물 위치는 사람 형태를 찾는 로컬 모델의 추정이며 누구인지 확인하지 않습니다. 여러 컷에서 같은 자리에 계속 잡히는 대상(버튜버 아바타·페이스캠)은 점수 0.3부터 인정하고 다른 대상보다 우선합니다. 그 밖의 대상은 위 기준 점수(기본 0.7)부터 인정합니다. 공개 자료로 잰 결과(2026-12-02), 게임 화면의 나무·마스코트를 사람으로 잘못 잡은 점수는 몇 장면에서 0.70~0.93까지 나왔지만 같은 자리에 되풀이되지 않았고, 게임 화면 12장 위 같은 자리에 올린 애니메이션풍 아바타(2D 10종·3D 10종)와 실제 사람 페이스캠은 대부분 0.3~0.97이었습니다. 이 방식에서 기준점이 아바타·페이스캠에 맞은 비율은 2D 93%·3D 85%·페이스캠 99%였습니다(0.5 하나만 쓸 때 66%·59%·87%). 화면 높이의 22%로 작은 아바타는 약 30%를 놓쳤고, 화면에 계속 떠 있는 다른 그림도 같은 자리에서 계속 잡히면 아바타처럼 다뤄질 수 있습니다. 실제 방송 영상으로는 재지 않았습니다. 사람을 찾지 못한 컷의 확대와 '인물 기준 세로 자르기'는 화면 움직임이 한쪽에 몰린 곳을 기준으로 합니다(인물 모델 없이도 동작). 움직임이 화면 전체에 퍼지거나 없으면 가운데를 씁니다. 채팅창처럼 계속 바뀌는 요소도 움직임으로 잡힐 수 있고, 페이스캠 영역을 입력하면 그 안의 움직임은 뺍니다. Shorts는 1080×1920 세로 영상으로 만듭니다.</p></details>
  <div class="form-grid"><label>목표 길이 힌트<input id="duration-hint" placeholder="AI가 결정 · 필요하면 원하는 방향 입력"></label>
  <label>채널 이름<input id="channel-ref" placeholder="내 채널"></label>
  <label>영상 카테고리${contentTypeSelectHtml('content-type',state.contentCategories,'auto',false,escapeHtml)}</label>
  <label>적용할 편집법<select id="editing-style"><option value="">선택 안 함</option>${state.editingStyles.map(s=>`<option value="${escapeHtml(s.style_id)}">${escapeHtml(s.category)} / ${escapeHtml(s.name)}</option>`).join('')}</select></label><label>캘리브레이션<select id="calibration-profile"><option value="">선택 안 함</option>${state.calibrations.map(p=>`<option value="${escapeHtml(p.profile_id)}">${escapeHtml(p.name)} · ${escapeHtml(p.channel_ref)}</option>`).join('')}</select></label></div>
  <p>실행 환경에서 내용 분석 모델과 음성 인식 또는 화면 분석 모델을 선택하세요. 대사가 없으면 관찰한 화면을 근거로 편집 초안을 만듭니다. 화면 사이의 움직임과 컷 경계는 결과를 재생해 확인하세요. 근거가 부족한 후보는 제작 보류로 남습니다.</p>
  <div class="modal-error" role="alert"></div><footer><button data-close>취소</button><button class="accent-button" data-action="start-analysis">방송 등록 및 분석 시작</button></footer></section></div>`;
}

function showModal(type) { state.modal=type; $('#modal-root').innerHTML=type==='edit'?editPlanModal():type==='package'?packageModal():newProjectModal(); bindCommon(); }

function openCaptionReview(button) {
  const episodeId=button.closest('[data-output-detail]').dataset.outputDetail;
  const reviewId=button.dataset.captionReview;
  const root=$('#modal-root');
  state.modal='caption-review';
  root.innerHTML='<div class="modal-backdrop"><section role="dialog" aria-modal="true" aria-labelledby="caption-review-title" class="modal caption-review"><header><h2 id="caption-review-title">구절별 자막 선택 이유</h2><button class="close" aria-label="닫기">×</button></header><div class="caption-review-body" aria-live="polite"></div></section></div>';
  const body=$('.caption-review-body',root);
  const close=$('.close',root);
  close.onclick=()=>{state.modal=null;root.replaceChildren();button.focus()};
  close.focus();
  async function load(offset) {
    body.textContent='자막 기록을 불러오는 중입니다.';
    try {
      const page=await api.captionReview(episodeId,reviewId,offset);
      if (!body.isConnected) return;
      body.innerHTML=captionReviewPageHtml(page,escapeHtml);
      body.closest('.modal').scrollTop=0;
      $$('[data-caption-offset]',body).forEach(el=>el.onclick=()=>load(Number(el.dataset.captionOffset)));
    } catch (error) {
      body.textContent=error.message;
    }
  }
  load(0);
}
function toast(message, persistent=false) { const el=$('#toast'); el.textContent=message; el.classList.add('show'); clearTimeout(state.toastTimer); if(!persistent)state.toastTimer=setTimeout(()=>el.classList.remove('show'),2800); }
function showActionError(error) {
  const target = $('.modal-error');
  if (target) { target.textContent = error.message; target.classList.add('show'); }
  else {
    toast(`오류 · ${error.message}`, true);
    const notice=$('#toast');
    notice.setAttribute('role','alert');
    const dismiss=document.createElement('button');
    dismiss.textContent='확인';
    dismiss.onclick=()=>notice.classList.remove('show');
    notice.append(document.createTextNode(' '),dismiss);
  }
}

async function mutate(action, success) {
  if (state.busy) return null;
  state.busy = true;
  const pendingMessage='요청을 처리하고 있습니다. 로컬 AI 준비가 필요한 경우 잠시 걸릴 수 있습니다.';
  toast(pendingMessage, true);
  try {
    const result = await action();
    if (success) toast(success);
    return result;
  } catch (error) {
    showActionError(error);
    return null;
  } finally {
    state.busy = false;
    if ($('#toast')?.textContent===pendingMessage) $('#toast').classList.remove('show');
  }
}

let projectRequestId=0;
async function openProject(projectId, refresh=false) {
  const requestId=++projectRequestId;
  state.selectedProject = projectId;
  state.projectChosen = true;
  const [projectRow, candidateRows, eventRows, episodeRows, logRows, job] = await Promise.all([
    api.project(projectId),
    api.candidates(projectId), api.events(projectId), api.episodes(projectId),
    api.logs(projectId), api.job(projectId),
  ]);
  if(requestId!==projectRequestId || state.selectedProject!==projectId || (refresh&&state.modal))return;
  if (projectRow) {
    if(!(projectId in state.outputFolders))state.outputFolders[projectId]=localStorage.getItem('aicut-output-'+projectId)??projectRow.render_output_directory??'';
    state.projectStyles??={};
    if(!(projectId in state.projectStyles))state.projectStyles[projectId]=projectRow.editing_style_id||'';
    const normalized = normalizeProject(projectRow);
    const existing = projects().find(project => project.id === projectId);
    normalized.candidates = candidateRows.length;
    normalized.episodes = episodeRows.length;
    state.projects = projects().map(project => project.id === projectId ? normalized : project);
  }
  state.candidates = candidateRows.map(normalizeCandidate);
  state.events = Array.isArray(eventRows)?eventRows:[];
  state.episodes = episodeRows;
  state.logs = logRows;
  state.job = job;
  state.timeline = [];
  state.selectedCandidate = state.candidates.some(item=>item.id===state.selectedCandidate)?state.selectedCandidate:state.candidates[0]?.id||null;
  if(!refresh||state.view==='review')setView('review');
}

const currentEpisode = () => selectEpisode(state.episodes, state.selectedCandidate, state.selectedEpisode);
const projectStyleOptions = () => ({editing_style_id:state.projectStyles?.[state.selectedProject]||null,editing_style_snapshot:null});
const currentEpisodeId = () => { const episode = currentEpisode(); if (!episode) throw new Error('이 후보에 연결된 편집 에피소드가 없습니다. 먼저 기획을 실행하세요.'); return episode.episode_id; };

function setView(view) {
  if(state.view==='learning')captureLearningDrafts($('#page'),state.learningDrafts);
  const savedScroll=state.view===view?window.scrollY:0;
  state.view=view; state.modal=null; $('#modal-root').innerHTML='';
  const pages={workspace:workspaceView,projects:projectsView,review:reviewView,knowledge:knowledgeView,learning:learningView,calibration:calibrationView,logs:logsView,settings:settingsView,profile:profileView};
  $('#media-guide').hidden = !['workspace','projects','review'].includes(view) || (state.projectChosen && Boolean(state.projects.find(project=>project.id===state.selectedProject)?.raw?.file_path));
  $('#page').innerHTML=(pages[view]||workspaceView)(); if(view==='learning')restoreLearningDrafts($('#page'),state.learningDrafts); $('#page-title').textContent={workspace:'워크스페이스',projects:'프로젝트',review:'내 영상 만들기',knowledge:'콘텐츠 지식',learning:'편집법 학습',calibration:'캘리브레이션',logs:'처리 로그',settings:'실행 환경',profile:'프로필 및 계정'}[view];
  $$('.nav-item').forEach(n=>n.classList.toggle('active',n.dataset.view===view)); bindCommon(); applyMenuLanguage(); window.scrollTo(0,savedScroll);
}

function bindCommon() {
  bindReferenceQueue($('[data-reference-queue]'),api,escapeHtml,refreshKnowledgeLibrary);
  bindStrategyPanel($('[data-strategy-panel]'),api,escapeHtml);
  $$('[data-evaluate-discovery]').forEach(el=>el.onclick=()=>{
    state.modal='discovery-evaluation';
    const root=$('#modal-root');
    openDiscoveryEvaluation(root,el.dataset.evaluateDiscovery,api,escapeHtml,()=>{
      state.modal=null;root.replaceChildren();el.focus();
    });
  });
  for(const detail of $$('[data-candidate-evidence]'))detail.querySelector('summary').onclick=event=>{
    event.preventDefault();detail.open=!detail.open;
    detail.open?state.candidateEvidence.add(detail.dataset.candidateEvidence):state.candidateEvidence.delete(detail.dataset.candidateEvidence);
  };
  const memoryPanel=$('[data-broadcast-memory]');
  if(memoryPanel)memoryPanel.querySelector('summary').onclick=event=>{event.preventDefault();memoryPanel.open=!memoryPanel.open;memoryPanel.open?state.memoryDetails.add(state.selectedProject):state.memoryDetails.delete(state.selectedProject)};
  for(const detail of $$('[data-memory-evidence]'))detail.querySelector('summary').onclick=event=>{
    event.preventDefault();detail.open=!detail.open;
    const opened=state.memoryEvidence.get(state.selectedProject)||new Set();
    detail.open?opened.add(detail.dataset.memoryEvidence):opened.delete(detail.dataset.memoryEvidence);
    state.memoryEvidence.set(state.selectedProject,opened);
  };
  bindModelActions();
  const backendSelect=$('#env-backend');if(backendSelect)backendSelect.onchange=()=>{$('#env-model').disabled=backendSelect.value==='faster-whisper'};
  $$('[data-action="save-profile"]').forEach(el=>el.onclick=async()=>{const value={name:$('#account-name').value.trim(),language:$('#account-language').value};const result=await mutate(async()=>{if(!value.name)throw Error('프로필 이름을 입력하세요.');if(globalThis.aicutDesktop?.profile)return globalThis.aicutDesktop.profile(value);localStorage.setItem('aicut-profile',JSON.stringify(value));return value},'프로필을 저장했습니다.');if(result){state.profile=result;$('#profile-name').textContent=result.name;setView('profile')}});
  $$('[data-action="refresh-accounts"]').forEach(el=>el.onclick=()=>loadProfile().catch(showActionError));
  $$('[data-action="configure-youtube"]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.configureYouTube({client_id:$('#youtube-client').value,client_secret:$('#youtube-secret').value}),'YouTube 앱 설정을 저장했습니다.');if(result)await loadProfile()});
  $$('[data-action="connect-youtube"]').forEach(el=>el.onclick=()=>mutate(async()=>{const result=await api.connectYouTube();if(!globalThis.aicutDesktop?.openAccountUrl)throw Error('새 실행 파일에서 계정 연결을 사용하세요.');await globalThis.aicutDesktop.openAccountUrl(result.authorization_url);return result},'브라우저에서 로그인한 뒤 연결 상태 확인을 누르세요.'));
  $$('[data-action="disconnect-youtube"]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.disconnectYouTube(),'앱의 계정 연결을 해제했습니다.');if(result)await loadProfile()});
  $$('[data-social-configure]').forEach(el=>el.onclick=async()=>{const name=el.dataset.socialConfigure;const payload=name==='tiktok'?{client_key:$('#social-tiktok-key').value,client_secret:$('#social-tiktok-secret').value}:{app_id:$('#social-meta-id').value,app_secret:$('#social-meta-secret').value,config_id:$('#social-meta-config').value};const result=await mutate(()=>api.configureSocial(name,payload),'앱 설정을 저장했습니다.');if(result)await loadProfile()});
  $$('[data-social-connect]').forEach(el=>el.onclick=()=>mutate(async()=>{const result=await api.connectSocial(el.dataset.socialConnect);if(!globalThis.aicutDesktop?.openAccountUrl)throw Error('새 실행 파일에서 계정 연결을 사용하세요.');await globalThis.aicutDesktop.openAccountUrl(result.authorization_url);return result},'브라우저에서 로그인한 뒤 연결 상태 확인을 누르세요. 개발자 앱에 등록할 리디렉션 URI는 연결 화면 주소의 redirect_uri와 같아야 합니다.'));
  $$('[data-social-disconnect]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.disconnectSocial(el.dataset.socialDisconnect),'앱의 계정 연결을 해제했습니다.');if(result)await loadProfile()});
  $$('[data-social-cancel]').forEach(el=>el.onclick=async()=>{await mutate(()=>api.cancelSocialUpload(el.dataset.socialCancel),'업로드 취소를 요청했습니다.');await loadProfile()});
  $$('[data-social-upload-run]').forEach(el=>el.onclick=async()=>{const result=await mutate(async()=>{const payload=socialUploadPayload({episode_id:$('#social-episode').value,platform:$('#social-platform').value,target_id:$('#social-target').value,caption:$('#social-caption').value,publish:$('#social-publish').checked,confirm_public:$('#social-public-consent').checked,reviewed:$('#social-reviewed').checked});await api.reviewEpisode(payload.episode_id,true);const job=await api.createSocialUpload(payload);await api.runSocialUpload(job.job_id);return job},'업로드를 요청했습니다. 진행 상황은 아래 목록에서 확인하세요.');if(result)await loadProfile()});
  bindThumbnailDesign(document,api,()=>$('#upload-episode')?.value,escapeHtml);
  $$('[data-upload-thumbnail]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.uploadThumbnail(el.dataset.uploadThumbnail),'썸네일을 YouTube에 올렸습니다.');if(result)await loadProfile()});
  const projectSelect=$('#upload-project');if(projectSelect)projectSelect.onchange=async()=>{state.profileProject=projectSelect.value;await loadProfile()};
  $$('[data-action="profile-upload"]').forEach(el=>el.onclick=async()=>{const result=await mutate(async()=>{const id=$('#upload-episode').value;if(!id)throw Error('영상을 선택하세요.');if(!$('#upload-reviewed').checked)throw Error('영상을 검수하고 업로드 동의를 선택하세요.');await api.uploadMetadata(id,{title:$('#upload-title').value,description:$('#upload-description').value});await api.reviewEpisode(id,true);const job=await api.publishEpisode(id,$('#upload-privacy').value);await api.runUpload(job.upload_id);return job},'YouTube 업로드를 요청했습니다.');if(result)await loadProfile()});

  const folderInput=$('#project-output-folder');if(folderInput)folderInput.oninput=()=>{state.outputFolders[state.selectedProject]=folderInput.value;localStorage.setItem('aicut-output-'+state.selectedProject,folderInput.value)};
  const projectStyle=$('#project-editing-style');if(projectStyle)projectStyle.onchange=()=>{state.projectStyles??={};state.projectStyles[state.selectedProject]=projectStyle.value;};
  bindContentTypePanel(document,api,state.selectedProject,state.editingStyles,escapeHtml);
  $$('[data-action="choose-project-output"]').forEach(el=>el.onclick=async()=>{const folder=await globalThis.aicutDesktop.selectOutput();if(folder){state.outputFolders[state.selectedProject]=folder;localStorage.setItem('aicut-output-'+state.selectedProject,folder);$('#project-output-folder').value=folder}});
  $$('[data-delete-project]').forEach(el=>el.onclick=async event=>{event.stopPropagation();if(!confirm('프로젝트와 분석 기록을 삭제할까요? 원본 영상과 저장된 MP4 파일은 유지됩니다.'))return;const result=await mutate(()=>api.deleteProject(el.dataset.deleteProject),'프로젝트를 삭제했습니다.');if(result){state.projects=(await api.projects()).map(normalizeProject);if(state.selectedProject===el.dataset.deleteProject){state.selectedProject=null;state.projectChosen=false;state.episodes=[];state.candidates=[];state.events=[];state.job=null}setView('projects')}});

  $$('[data-review-tab]').forEach(el=>el.onclick=()=>{state.reviewTab=el.dataset.reviewTab;setView('review')});
  $$('[data-output-detail]').forEach(el=>el.querySelector('summary').onclick=event=>{event.preventDefault();el.open=!el.open;el.open?state.outputDetails.add(el.dataset.outputDetail):state.outputDetails.delete(el.dataset.outputDetail)});

  bindSoundEffects($('#page'),mutate);
  $$('[data-fade-sample]').forEach(select=>select.onchange=()=>{
    select.closest('[data-fade-review]').querySelectorAll('[data-visual-result]').forEach(panel=>panel.replaceChildren());
  });
  $$('[data-visual-preview]').forEach(button=>button.onclick=async()=>{
    const panel=button.closest('[data-learning-job]');
    const target=button.parentElement.querySelector('[data-visual-result]');
    const role=button.dataset.visualPreview;
    const select=button.closest('[data-fade-review]')?.querySelector('[data-fade-sample]');
    const sampleIndex=select ? Number(select.value) : undefined;
    button.disabled=true;target.textContent='화면을 불러오는 중입니다.';
    try {
      const result=await api.previewLearningVisual(panel.dataset.learningJob,Number(button.dataset.observationIndex),role,sampleIndex);
      if(select && Number(select.value)!==sampleIndex)return;
      target.replaceChildren();
      if(result.kind==='youtube'){
        if(!globalThis.aicutDesktop?.openLearningYoutube)throw Error('데스크톱 앱에서 유튜브 화면을 열어 주세요.');
        await globalThis.aicutDesktop.openLearningYoutube(result.url);
        target.textContent='브라우저에서 후보 시각이 있는 초부터 재생합니다. 영상이 변경됐을 수 있습니다.';
      } else if(result.kind==='local'&&typeof result.data_url==='string'&&result.data_url.startsWith('data:image/jpeg;base64,')){
        const image=document.createElement('img');image.src=result.data_url;image.alt=role==='source'?'원본 후보 화면':'완성본 후보 화면';target.append(image);
        if(!result.identity_verified){const warning=document.createElement('p');warning.textContent='이전 분석이라 현재 파일과 분석 당시 파일이 같은지 확인할 수 없습니다.';target.append(warning)}
      } else throw Error('화면을 불러오지 못했습니다.');
    } catch(error){if(!select || Number(select.value)===sampleIndex)target.textContent=error.message||'화면을 불러오지 못했습니다.'}
    finally{button.disabled=false}
  });
  $$('[data-style-audio]').forEach(el=>el.onclick=()=>mutate(async()=>{const path=await globalThis.aicutDesktop.selectAudio();if(path)$('.style-bgm',el.closest('[data-learning-job]')).value=path}));
  $$('[data-editor-audio]').forEach(el=>el.onclick=()=>mutate(async()=>{const path=await globalThis.aicutDesktop.selectAudio();if(path)$('[data-editor-bgm]',el.closest('[data-style-editor]')).value=path}));
  $$('[data-editor-clear-audio]').forEach(el=>el.onclick=()=>{$('[data-editor-bgm]',el.closest('[data-style-editor]')).value='';});
  bindFontCandidates($('[data-font-candidates]'),api,escapeHtml);
  bindColorGrade($('[data-color-grade-panel]'),api,escapeHtml);
  const styleLibrary=$('.style-library');
  if(styleLibrary&&!styleLibrary.dataset.pictureBound){styleLibrary.dataset.pictureBound='true';bindPictureEffects(styleLibrary,escapeHtml);}
  $$('[data-save-style]').forEach(el=>el.onclick=async()=>{
    const result=await mutate(()=>api.updateEditingStyle(el.dataset.saveStyle,styleEditorPayload(el.closest('[data-style-editor]'))),'편집법을 수정했습니다. 다음 편집부터 적용합니다.');
    if(result){el.closest('[data-style-editor]').dataset.discardDraft='true';await loadLearning();}
  });
  $$('[data-subtitle]').forEach(el=>{el.addEventListener('input',()=>{el.dataset.subtitleTouched='true'});el.addEventListener('change',()=>{el.dataset.subtitleTouched='true'})});
  $$('.style-existing').forEach(select=>{
    const panel=select.closest('[data-learning-job]'),id=panel.dataset.learningJob;
    const controls=$$('[data-subtitle]',panel),note=$('.subtitle-draft-note',panel);
    let book=state.subtitleStyleDrafts.get(id);
    if(!book){const defaults=captureSubtitleStyleDraft(controls,note.textContent);book={defaults,profiles:new Map([[select.value,defaults]]),active:select.value};state.subtitleStyleDrafts.set(id,book)}
    let detailsBook=state.learningStyleDetailsDrafts.get(id);
    if(!detailsBook){const defaults=captureLearningStyleDetails(panel);detailsBook={defaults,profiles:new Map([[select.value,defaults]]),active:select.value};state.learningStyleDetailsDrafts.set(id,detailsBook)}
    const selectStyle=()=>{
      const style=state.editingStyles.find(s=>s.style_id===select.value)?.subtitle_style;
      note.textContent=switchSubtitleStyleDraft(book,book.active,select.value,controls,note.textContent,style);
      switchLearningStyleDetails(detailsBook,detailsBook.active,select.value,panel);
      bindSoundEffects(panel,mutate);
    };
    if(book.active!==select.value||detailsBook.active!==select.value)selectStyle();
    select.addEventListener('change',selectStyle);
  });
  $$('[data-subtitle-draft]').forEach(el=>el.onclick=()=>mutate(async()=>{
    const panel=el.closest('[data-learning-job]');
    const job=state.learningJobs.find(j=>j.job_id===panel.dataset.learningJob);
    const width=Number($('[data-subtitle="reference_width"]',panel).value);
    const height=Number($('[data-subtitle="reference_height"]',panel).value);
    const draft=subtitleObservationDraft(job.result.style_analysis.observations[Number(el.dataset.subtitleDraft)],width,height);
    for(const key of ['reference_width','reference_height'])$(`[data-subtitle="${key}"]`,panel).dataset.subtitleTouched='true';
    const previous=state.editingStyles.find(s=>s.style_id===$('.style-existing',panel)?.value)?.subtitle_style;
    const existing=subtitleExistingStyleDraft(previous,width,height);
    // Existing approved values take precedence over defaults and untouched controls.
    if(existing)for(const [key,value] of Object.entries(existing.values)){
      const input=$(`[data-subtitle="${key}"]`,panel);if(!input||input.dataset.subtitleTouched==='true')continue;
      if(input.type==='checkbox')input.checked=value;else if(input.type==='color'||input.tagName==='SELECT'||input.value==='')input.value=value;
    }
    const preset={font_size:Math.round(height*.056),margin_v:Math.round(height*.15),
      margin_l:Math.round(height*.09),margin_r:Math.round(height*.09),outline:height/270,shadow:height/1080,
      fade_in_ms:0,fade_out_ms:0};
    if(!existing)for(const [key,value] of Object.entries(preset)){const input=$(`[data-subtitle="${key}"]`,panel);if(input&&input.value==='')input.value=value;}
    for(const [key,value] of Object.entries(draft.values)){const input=$(`[data-subtitle="${key}"]`,panel);input.value=value;input.dataset.subtitleTouched='true';}
    const note=$('.subtitle-draft-note',panel);
    note.textContent=`옮긴 값: ${draft.measured.join(', ')}. 관찰한 위치를 기준점 좌표로 옮겼습니다. 출력 해상도에 맞춰 비례 적용됩니다. 원본 폰트·애니메이션을 확인한 것은 아닙니다. ${existing?'기존 편집법의 설정을 바탕으로 채웠습니다.':'사용할 폰트는 직접 입력하고 기본 표시값을 확인하세요.'}${existing&&!existing.hasReference?' 기존 설정에 기준 해상도가 없어 기존 픽셀 값을 현재 기준에서 그대로 사용합니다. 확인 후 저장하세요.':''}`;
    note.closest('details').open=true;
    note.scrollIntoView({block:'nearest'});
  }));
  $$('[data-learning-kind]').forEach(el=>el.onchange=()=>{state.learningInputs[el.dataset.learningKind].kind=el.value;setView('learning')});
  $('#style-audio-track')?.addEventListener('input',e=>{state.learningAudioTrack=Number(e.target.value)});
  $('#style-skip-audio')?.addEventListener('change',e=>{state.learningSkipAudio=e.target.checked});
  $('#style-visual-search')?.addEventListener('change',e=>{state.visualSearchEnabled=e.target.checked});
  $('#source-visual-interval')?.addEventListener('input',e=>{state.visualSearchInterval=e.target.value});
  $('#source-visual-count')?.addEventListener('input',e=>{state.visualSearchCount=e.target.value});
  $$('[data-learning-track]').forEach(el=>el.oninput=()=>{state.learningInputs[el.dataset.learningTrack].track=Number(el.value)});
  $$('[data-learning-value]').forEach(el=>el.oninput=()=>{const input=state.learningInputs[el.dataset.learningValue];input[input.kind]=el.value});
  $$('[data-learning-file]').forEach(el=>el.onclick=()=>mutate(async()=>{const path=await globalThis.aicutDesktop.selectMedia();if(path){const role=el.dataset.learningFile;state.learningInputs[role].local=path;document.getElementById('learning-'+role).value=path}}));
  $$('[data-action="refresh-learning"]').forEach(el=>el.onclick=loadLearning);
  bindCategoryManager(document,api,async message=>{await loadLearning();toast(message)});
  $$('[data-remove-reference]').forEach(el=>el.onclick=async()=>{if(!confirm('이 영상에서 잰 값을 편집법에서 뺄까요? 측정 기록은 학습 작업 목록에 남습니다.'))return;const result=await mutate(()=>api.removeReferenceVideo(el.dataset.removeReference,el.dataset.referenceJob),'편집법에서 그 영상의 값을 뺐습니다.');if(result)await loadLearning()});
  bindReferenceLearning(document,api,{state:state.referenceInput,workspace:()=>state.learningWorkspace,pickFile:()=>globalThis.aicutDesktop?.selectMedia?.(),refresh:loadLearning,notify:toast});
  $$('[data-action="choose-learning-workspace"]').forEach(el=>el.onclick=async()=>{const folder=await globalThis.aicutDesktop.selectOutput();if(folder){state.learningWorkspace=folder;$('#learning-workspace').value=folder;$('#toast').classList.remove('show')}});
  $$('[data-action="compare-editing"]').forEach(el=>el.onclick=async()=>{if((state.learningInputs.source.kind==='youtube'||state.learningInputs.output.kind==='youtube')&&!state.learningWorkspace){toast('유튜브 영상을 가져올 학습 작업 폴더를 선택해 주세요.',true);return}const result=await mutate(()=>api.compareEditing({source_path:$('#learning-source').value,output_path:$('#learning-output').value,analysis:{workspace_directory:state.learningWorkspace,...visualSearchOptions($('#style-visual-search').checked,$('#source-visual-interval').value,$('#source-visual-count').value),source_audio_track_index:Number($('#style-source-audio-track').value),audio_track_index:Number($('#style-audio-track').value),source_track_index:Number($('#learning-source-track').value),output_track_index:Number($('#learning-output-track').value),vision_model:$('#style-vision-model').value,interval_sec:Number($('#style-interval').value),audio_interval_sec:Number($('#style-audio-interval').value),allow_audio_model_download:$('#style-audio-download').checked,skip_audio_analysis:$('#style-skip-audio').checked}}));if(result)await loadLearning()});
  $$('[data-cancel-learning]').forEach(el=>el.onclick=async()=>{await mutate(()=>api.cancelLearning(el.dataset.cancelLearning));await loadLearning()});
  $$('[data-approve-learning]').forEach(el=>el.onclick=async()=>{const panel=el.closest('[data-learning-job]');const result=await mutate(()=>api.approveLearning(el.dataset.approveLearning,{indices:$$('[data-match]:checked',panel).map(x=>Number(x.dataset.match)),feedback:$('.learning-feedback',panel).value,style:stylePayload(panel),observation_indices:$$('[data-style-observation]:checked',panel).map(x=>Number(x.dataset.styleObservation))}),'다음 자동 편집에 참고할 예시를 저장했습니다.');if(result){discardLearningJobDraft($('#page'),panel,state.learningDrafts,state.subtitleStyleDrafts,state.learningStyleDetailsDrafts);await loadLearning()}else await refreshPendingExportAfterFailure({jobId:el.dataset.approveLearning,fetchJobs:api.learningJobs,fetchStyles:api.editingStyles,onReady:(jobs,styles)=>{state.learningJobs=jobs;if(styles)state.editingStyles=styles;discardLearningJobDraft($('#page'),panel,state.learningDrafts,state.subtitleStyleDrafts,state.learningStyleDetailsDrafts);if(state.view==='learning')setView('learning')}})});
  $$('[data-retry-learning-export]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.approveLearning(el.dataset.retryLearningExport,{}),'편집기 공유 파일을 갱신했습니다.');if(result)await loadLearning()});
  $('[data-action="compose-longform"]')?.addEventListener('click',async()=>{const result=await mutate(async()=>{const directory=$('#project-output-folder')?.value.trim();if(!directory)throw Error('영상 저장 폴더를 먼저 선택하세요.');return api.runProject(state.selectedProject,{render_only:true,options:{...projectStyleOptions(),compose_longform:true,ensure_basic_edit:true,render_output_directory:directory}})},'저장된 사건을 전체 주제로 연결해 롱폼을 구성합니다.');if(result)await openProject(state.selectedProject)});
  $$('[data-action="render-all"], [data-action="render-incomplete"]').forEach(el=>el.onclick=async()=>{const onlyIncomplete=el.dataset.action==='render-incomplete';const result=await mutate(async()=>{const directory=$('#project-output-folder')?.value.trim();if(!directory)throw Error('영상 저장 폴더를 먼저 선택하거나 입력하세요.');state.outputFolders[state.selectedProject]=directory;return api.runProject(state.selectedProject,{render_only:true,only_incomplete:onlyIncomplete,options:{...projectStyleOptions(),render:true,compose_longform:false,render_episode_ids:state.episodes.map(e=>e.episode_id),ensure_basic_edit:true,render_output_directory:directory}})},onlyIncomplete?'영상 저장을 시작합니다. 같은 폴더에 이미 저장한 영상은 편집법과 관계없이 유지합니다.':'선택한 설정으로 영상 저장을 시작합니다. 기존 영상을 다른 편집법으로 다시 만드는 작업은 보류될 수 있습니다.');if(result)await openProject(state.selectedProject)});
  $$('[data-action="open-output"]').forEach(el=>el.onclick=()=>mutate(()=>globalThis.aicutDesktop.openOutput(state.selectedProject,el.dataset.episode)));
  $$('[data-action="create-version"]').forEach(el=>el.onclick=async()=>{
    const project=state.selectedProject,source=el.dataset.episode;
    const result=await mutate(async()=>{
      const directory=$('#project-output-folder')?.value.trim();
      if(!directory)throw Error('새 영상을 저장할 폴더를 먼저 선택하거나 입력하세요.');
      const style=state.projectStyles?.[project]||null;
      try {
        return await createEpisodeVersion({project,source,style,directory,storage:localStorage,
          newId:()=>crypto.randomUUID(),create:api.createEpisodeVersion,run:api.runProject});
      } catch(error) {
        if(error.versionId)await openProject(project);
        throw error;
      }
    },'기존 영상과 검토를 유지하며 새 버전 제작을 시작했습니다.');
    if(result)await openProject(project);
  });
  $$('[data-action="render-one"]').forEach(el=>el.onclick=async()=>{const result=await mutate(async()=>{const directory=$('#project-output-folder')?.value.trim();if(!directory)throw Error('영상 저장 폴더를 먼저 선택하거나 입력하세요.');return api.runProject(state.selectedProject,{render_only:true,options:{...projectStyleOptions(),render:true,compose_longform:false,ensure_basic_edit:true,render_output_directory:directory,render_episode_ids:[el.dataset.episode],basic_subtitles:true}})},'선택한 후보의 기본 편집을 확인한 뒤 저장합니다. 전체 분석은 실행하지 않습니다.');if(result)await openProject(state.selectedProject)});
  $$('[data-action="resume-analysis"]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.runProject(state.selectedProject,{resume:true}),'저장된 단계부터 분석을 재개합니다.');if(result)await openProject(state.selectedProject)});

  const chooseModelDirectory=$('#choose-model-directory');
  if(chooseModelDirectory)chooseModelDirectory.onclick=()=>mutate(async()=>{if(!globalThis.aicutDesktop?.selectOutput)throw Error('모델 저장 폴더의 절대 경로를 입력하세요.');const folder=await globalThis.aicutDesktop.selectOutput();if(folder)$('#env-model-directory').value=folder});
  $$('[data-action="install-ffmpeg"]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.installFfmpeg(),'FFmpeg 설치를 시작했습니다.');if(result)watchInstallation()});
  $$('[data-action="cancel-ffmpeg"]').forEach(el=>el.onclick=()=>mutate(()=>api.cancelFfmpegInstall(),'설치 취소를 요청했습니다.'));

  $$('[data-action="check-environment"]').forEach(el=>el.onclick=loadEnvironment);
  bindUpdatePanel(document,globalThis.aicutDesktop,escapeHtml,saved=>{state.updateSettings=saved});
  $$('[data-action="save-environment"]').forEach(el=>el.onclick=async()=>{
    const value={model_download_directory:$('#env-model-directory').value.trim(),subtitle_alignment_model:$('#env-alignment-model').value.trim(),model_selection:'manual',vision_model:$('#env-vision').value.trim(),ffmpeg_directory:$('#env-ffmpeg').value.trim(),python_executable:$('#env-python').value.trim(),
      stt_backend:$('#env-backend').value,local_model_path:$('#env-local-model').value.trim(),ollama_model:$('#env-ollama').value.trim(),stt_track_index:Number($('#env-track').value),
      stt_enabled:$('#env-enabled').checked,model:$('#env-model').value,device:$('#env-device').value,
      language:$('#env-language').value.trim(),batch_size:Number($('#env-batch').value),chunk_sec:Number($('#env-chunk').value),
      allow_model_download:$('#env-download').checked,motion_repair_enabled:$('#env-motion-enabled').checked,
      rife_executable:$('#env-rife-executable').value.trim(),rife_model_path:$('#env-rife-model').value.trim()};
    const saved=await mutate(()=>api.saveSettings(value),'환경 설정을 저장했습니다. 다음 실행부터 적용됩니다.');
    if(saved){state.settings=saved;await loadEnvironment()}
  });

  $$('[data-view]').forEach(el=>el.onclick=async()=>{setView(el.dataset.view);if(el.dataset.view==='settings')await loadEnvironment();if(el.dataset.view==='learning')await loadLearning();if(el.dataset.view==='profile')await loadProfile()});
  $$('[data-project]').forEach(el=>el.onclick=()=>openProject(el.dataset.project).catch(showActionError));
  $$('[data-action="new-project"]').forEach(el=>el.onclick=()=>showModal('new'));
  $$('[data-caption-review]').forEach(el=>el.onclick=()=>openCaptionReview(el));
  $$('[data-action="open-review"]').forEach(el=>el.onclick=()=>setView('review'));
  $$('[data-candidate]').forEach(el=>{ const select=()=>{state.selectedCandidate=el.dataset.candidate;state.reviewTab='candidates';setView('review')}; el.onclick=select;el.onkeydown=e=>e.key==='Enter'&&select(); });
  $$('[data-filter]').forEach(el=>el.onclick=()=>{state.filter=el.dataset.filter;setView('review')});
  $$('[data-close]').forEach(el=>el.onclick=()=>{state.modal=null;$('#modal-root').innerHTML=''});
  $$('[data-action="edit-plan"]').forEach(el=>el.onclick=async()=>{try{state.timeline=await api.timeline(currentEpisodeId());showModal('edit')}catch(error){showActionError(error)}});
  $$('[data-action="approve"]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.reviewCandidate(state.selectedCandidate,'MAKE'),'후보 제작 판단을 저장했습니다.');if(result)await openProject(state.selectedProject)});
  $$('[data-action="package"]').forEach(el=>el.onclick=async()=>{await mutate(async()=>{currentEpisodeId();showModal('package')})});
  $$('[data-action="export-json"]').forEach(el=>el.onclick=()=>{
    const url=URL.createObjectURL(new Blob([JSON.stringify({episode:currentEpisode(),timeline:state.timeline},null,2)],{type:'application/json'}));
    const link=document.createElement('a');link.href=url;link.download='edit-plan.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
  $$('[data-action="select-media"]').forEach(el=>el.onclick=async()=>{try{const path=await globalThis.aicutDesktop.selectMedia();if(path&&$('.source-path'))$('.source-path').value=path}catch(error){showActionError(error)}});
  $$('[data-action="select-output"]').forEach(el=>el.onclick=async()=>{try{const path=await globalThis.aicutDesktop.selectOutput();if(path&&$('.output-path'))$('.output-path').value=path}catch(error){showActionError(error)}});
  $$('[data-action="select-analysis-workspace"]').forEach(el=>el.onclick=async()=>{try{const path=await globalThis.aicutDesktop.selectOutput();if(path&&$('.analysis-workspace-path'))$('.analysis-workspace-path').value=path}catch(error){showActionError(error)}});
  $$('[data-action="publish"]').forEach(el=>el.onclick=async()=>{
    const result=await mutate(async()=>{
      if(!$('#review-confirm')?.checked)throw new Error('실제 출력 영상 확인 후 검수 확인란을 선택하세요.');
      const id=currentEpisodeId();if(!canPublish(currentEpisode()))throw new Error('렌더 완료 결과가 필요합니다.');
      await api.reviewEpisode(id,true);return api.publishEpisode(id,$('#privacy-status').value);
    },'검수 승인 및 업로드 큐 등록 완료');
    if(result){state.modal=null;$('#modal-root').innerHTML=''}
  });
  $$('[data-action="cancel-analysis"]').forEach(el=>el.onclick=async()=>{const result=await mutate(()=>api.cancelProject(state.selectedProject),'분석 취소 요청을 전달했습니다.');if(result)await openProject(state.selectedProject)});
  $$('[data-action="start-analysis"]').forEach(el=>el.onclick=async()=>{
    const path=$('.source-path')?.value.trim();
    if(!path){showActionError(new Error('API 서버가 접근할 수 있는 원본의 절대 경로를 입력하세요.'));return}
    const output=$('.output-path')?.value.trim();
    if(!output){showActionError(new Error('완성 영상을 저장할 폴더를 선택하세요.'));return}
    const workspace=$('.analysis-workspace-path')?.value.trim()||output;
    const soundEnabled=Boolean($('#broadcast-sound-enabled')?.checked),soundWindow=Number($('#broadcast-sound-window')?.value);
    const settings=await api.settings(),configurationError=analysisConfigurationError(settings,soundEnabled);
    if(configurationError){showActionError(new Error(configurationError));return}
    if(soundEnabled&&(!Number.isFinite(soundWindow)||soundWindow<=0)){showActionError(new Error('방송 소리 확인 간격을 0보다 크게 입력하세요.'));return}
    if(soundEnabled&&!String(settings.model_download_directory||'').trim()){showActionError(new Error('실행 환경에서 소리 모델을 저장할 폴더를 선택하세요.'));return}
    const labels=($('#broadcast-sound-labels')?.value||'').split(/\r?\n/).map(value=>value.trim()).filter(Boolean);
    if(soundEnabled&&new Set(labels).size!==labels.length){showActionError(new Error('소리 설명은 중복 없이 입력하세요.'));return}
    const soundOptions=soundEnabled?{broadcast_audio_analysis:true,broadcast_audio_window_sec:soundWindow,
      broadcast_audio_download:Boolean($('#broadcast-sound-download')?.checked),broadcast_audio_labels:labels}:{};
    const speakerEnabled=Boolean($('#speaker-diarization-enabled')?.checked);
    const speakerThreshold=Number($('#speaker-threshold')?.value),speakerMaxText=($('#speaker-max-count')?.value||'').trim();
    if(speakerEnabled&&!settings.stt_enabled){showActionError(new Error('화자 구분은 음성 인식한 대사를 사용합니다. 실행 환경에서 음성 인식을 켜 주세요.'));return}
    if(speakerEnabled&&!String(settings.model_download_directory||'').trim()){showActionError(new Error('실행 환경에서 화자 구분 모델을 저장할 폴더를 선택하세요.'));return}
    if(speakerEnabled&&!(Number.isFinite(speakerThreshold)&&speakerThreshold>0&&speakerThreshold<1)){showActionError(new Error('화자 유사도 기준은 0과 1 사이로 입력하세요.'));return}
    const speakerMax=speakerMaxText?Number(speakerMaxText):null;
    if(speakerEnabled&&speakerMax!==null&&!(Number.isInteger(speakerMax)&&speakerMax>=1)){showActionError(new Error('최대 화자 수는 비우거나 1 이상의 정수로 입력하세요.'));return}
    const framingEnabled=Boolean($('#framing-enabled')?.checked),framingScore=Number($('#framing-min-score')?.value);
    if(framingEnabled&&!String(settings.model_download_directory||'').trim()){showActionError(new Error('실행 환경에서 인물 위치 모델을 저장할 폴더를 선택하세요.'));return}
    if(framingEnabled&&!(Number.isFinite(framingScore)&&framingScore>0&&framingScore<1)){showActionError(new Error('인물 검출 기준 점수는 0과 1 사이로 입력하세요.'));return}
    const verticalMode=$('#shorts-vertical-mode')?.value||'auto';
    const facecamInputs=[...document.querySelectorAll('[data-facecam]')];
    const facecamFilled=facecamInputs.filter(input=>input.value.trim()!=='');
    let facecamRegion=null;
    if(facecamFilled.length){
      if(facecamFilled.length!==4){showActionError(new Error('페이스캠 영역은 네 값을 모두 입력하세요.'));return}
      facecamRegion=Object.fromEntries(facecamInputs.map(input=>[input.dataset.facecam,Number(input.value)]));
      const {x,y,width,height}=facecamRegion;
      if(![x,y,width,height].every(Number.isFinite)||x<0||y<0||width<=0||height<=0||x+width>1||y+height>1){
        showActionError(new Error('페이스캠 영역은 화면 안의 0~1 비율로 입력하세요.'));return}
    }
    if(verticalMode==='split_facecam'&&!facecamRegion){showActionError(new Error('페이스캠 위아래 구성에는 페이스캠 영역을 입력하세요.'));return}
    const framingOptions={...(framingEnabled?{framing_detection:true,framing_min_score:framingScore,
      framing_download:Boolean($('#framing-download')?.checked)}:{}),shorts_vertical_mode:verticalMode,
      ...(facecamRegion?{shorts_facecam_region:facecamRegion}:{})};
    const speakerOptions=speakerEnabled?{speaker_diarization:true,speaker_similarity_threshold:speakerThreshold,
      speaker_diarization_download:Boolean($('#speaker-diarization-download')?.checked),...(speakerMax!==null?{speaker_max_count:speakerMax}:{})}:{};
    const name=path.split(/[\\/]/).pop()?.replace(/\.[^.]+$/,'')||'새 생방송';
    const project=await mutate(()=>api.createProject({file_path:path,name,target_duration_hint:$('#duration-hint').value.trim()||'AI',channel_ref:$('#channel-ref').value.trim()||null,calibration_profile_id:$('#calibration-profile').value||null}));
    if(!project)return;
    const run=await mutate(()=>api.runProject(project.project_id,{options:{render:true,render_output_directory:output,analysis_workspace_directory:workspace,activity_analysis:Boolean($('#activity-enabled')?.checked),content_type:$('#content-type')?.value||'auto',...soundOptions,...speakerOptions,...framingOptions,editing_style_id:$('#editing-style')?.value||null}}));
    if(!run)return;
    state.modal=null;$('#modal-root').innerHTML='';toast('프로젝트를 만들고 미디어 파싱을 시작했습니다.');
    const rows=await api.projects();state.projects=rows.map(normalizeProject);await openProject(project.project_id);
  });
  $$('[data-action="calibrate"]').forEach(el=>el.onclick=loadLearning);
}

document.querySelector('#app').innerHTML=shell();
setView('workspace');
if(globalThis.aicutDesktop?.onNavigate)globalThis.aicutDesktop.onNavigate(view=>{if(view==='profile'){setView('profile');loadProfile().catch(showActionError)}});
(async()=>{try{state.profile=globalThis.aicutDesktop?.profile?await globalThis.aicutDesktop.profile():JSON.parse(localStorage.getItem('aicut-profile')||'null')||state.profile;$('#profile-name').textContent=state.profile.name;applyMenuLanguage();}catch(error){showActionError(error)}})();

(async()=>{try{state.updateSettings=await globalThis.aicutDesktop?.updateSettings?.();const notice=await startupUpdateNotice(globalThis.aicutDesktop);if(notice)toast(notice,true)}catch{/* An update check never blocks the app. */}})();

withFallback(() => api.health(), null).then(async health => {
  state.runtimeOnline = Boolean(health);
  const status = $('#runtime-status'), detail = $('#runtime-detail');
  if (status) status.textContent = health ? '로컬 런타임 온라인' : '런타임 연결 안 됨';
  if (detail) detail.textContent = health ? 'SQLite API · Ready' : 'Python 런타임을 확인하세요';
  if (health) {
    const [rows, references, knowledge, calibrations, styles, categories] = await Promise.all([api.projects(), api.references(), api.knowledgePatterns(), api.calibrations(), api.editingStyles(), api.contentCategories().catch(()=>({categories:[]}))]);
    state.editingStyles=styles;
    state.contentCategories=categories.categories;
    state.calibrations=calibrations;
    state.references=references;state.knowledge=knowledge;
    state.projects = rows.map(normalizeProject);
    state.selectedProject = state.projects[0]?.id || null;
    setView(state.view);
  }
}).catch(showActionError);

document.addEventListener('keydown', e=>{if(e.key==='Escape'&&state.modal){state.modal=null;$('#modal-root').innerHTML=''}if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'){e.preventDefault();toast('프로젝트·후보·사건 통합 검색')}});

let pollingReference=false;
setInterval(async()=>{
  // Single-video learning runs for minutes: refresh its progress while the learning page is open.
  if(pollingReference||state.view!=='learning'||state.busy||state.modal||document.activeElement?.matches('input,textarea,select,summary'))return;
  if(!state.referenceJobs.some(job=>job.status==='QUEUED'||job.status==='RUNNING'))return;
  pollingReference=true;
  try{state.referenceJobs=await api.referenceLearningJobs();setView('learning')}catch(error){showActionError(error)}finally{pollingReference=false}
},4000);
let pollingProject=false;
setInterval(async()=>{
  if(document.activeElement?.matches('input,textarea,select,summary'))return;
  if(pollingProject||state.busy||state.modal||state.view!=='review'||!state.job?.running||!state.selectedProject)return;
  pollingProject=true;
  try{await openProject(state.selectedProject,true)}catch(error){showActionError(error)}finally{pollingProject=false}
},2000);
