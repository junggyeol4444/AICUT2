import { formatLearningTime } from './learning-review.js';

const statuses = {
  QUEUED: '분석 대기', RUNNING: '분석 중', READY: '검토 대기',
  SAVED: '저장됨', FAILED: '분석 실패', DISCARDED: '제외됨',
};

export function referenceQueuePanel() {
  return `<section class="panel profile-settings" data-reference-queue>
    <h2>공개 YouTube 영상 분석</h2>
    <form>
      <label>영상 링크 <span>· 한 줄에 하나씩</span><textarea name="urls" rows="3" required></textarea></label>
      <label>화면 확인 간격 (초)<input name="interval" type="number" min="0" step="any" required></label>
      <fieldset><legend>소리·화면 전환 측정 <span>· 비워 두면 측정하지 않습니다</span></legend>
        <label>화면 전환 기준 (장면 변화 점수 0~1)<input name="transition_threshold" type="number" min="0" max="1" step="any"></label>
        <label>소리 측정 간격 (초)<input name="audio_window_sec" type="number" min="0.02" step="any"></label>
        <label>짧은 소리 변화 기준 (dB 상승)<input name="onset_rise_db" type="number" min="0" step="any"></label>
        <p>영상 전체의 화면 변화 점수와 음량을 측정합니다. 기준값은 직접 정하며, 측정값은 실제 편집 전환·효과음을 확정하지 않습니다. 실행 환경의 모델 폴더에 CLAP 소리 모델이 있으면 소리 설명 유사도도 함께 기록합니다.</p>
      </fieldset>
      <p>로컬 AI가 지정한 간격으로 화면을 살펴봅니다. 결과에서 근거 화면을 확인한 뒤 다음 영상 기획에 참고할 패턴을 선택하세요.</p>
      <button type="submit" class="accent-button">분석 대기열에 추가</button>
    </form>
    <details data-reference-search><summary>주제·채널로 공개 영상 찾기</summary>
      <p>연결한 YouTube 계정으로 공개 영상을 검색합니다. 검색 결과는 제안일 뿐이며, 고른 영상만 위 링크 칸에 넣은 뒤 직접 분석 대기열에 추가합니다. YouTube API에는 하루 사용량 제한이 있습니다.</p>
      <label>검색어<input name="search_query" maxlength="200"></label>
      <label>채널 ID (선택, UC로 시작)<input name="search_channel"></label>
      <label>정렬<select name="search_order"><option value="relevance">관련도</option><option value="viewCount">조회수</option>
        <option value="date">최신</option><option value="rating">평점</option></select></label>
      <label>영상 길이<select name="search_duration"><option value="any">전체</option><option value="long">20분 초과</option>
        <option value="medium">4~20분</option><option value="short">4분 미만</option></select></label>
      <label>최근 며칠 안 (선택)<input name="search_days" type="number" min="1" max="3650" step="1"></label>
      <label>가져올 영상 수 (1~25)<input name="search_count" type="number" min="1" max="25" step="1" value="10"></label>
      <button type="button" data-reference-action="search">검색</button>
      <div data-reference-results></div>
      <button type="button" data-reference-action="use-results" hidden>선택한 영상 링크를 위 칸에 넣기</button>
    </details>
    <h3>분석 대기열</h3><button type="button" data-reference-action="refresh">목록 새로고침</button>
    <p data-reference-message role="status"></p>
    <div data-reference-list></div><p data-reference-empty>목록을 불러오는 중입니다.</p>
  </section>`;
}

export function referenceSearchPayload(values) {
  const query = String(values.query ?? '').trim(), channel = String(values.channel ?? '').trim();
  if (!query && !channel) throw Error('검색어나 채널 ID 중 하나는 입력하세요.');
  if (channel && !/^UC[0-9A-Za-z_-]{22}$/.test(channel)) throw Error('채널 ID는 UC로 시작하는 24자 ID로 입력하세요.');
  const count = Number(values.count === '' || values.count === undefined ? 10 : values.count);
  if (!Number.isInteger(count) || count < 1 || count > 25) throw Error('가져올 영상 수는 1~25개로 입력하세요.');
  const payload = {query, order: values.order || 'relevance', video_duration: values.duration || 'any', max_results: count};
  if (channel) payload.channel_id = channel;
  if (String(values.days ?? '').trim() !== '') {
    const days = Number(values.days);
    if (!Number.isInteger(days) || days < 1 || days > 3650) throw Error('기간은 1~3650일로 입력하세요.');
    payload.published_within_days = days;
  }
  return payload;
}

function formatCount(value) {
  return value === null || value === undefined ? '비공개' : Number(value).toLocaleString('ko-KR');
}

export function referenceSearchResultsHtml(videos, escape) {
  if (!videos.length) return '<p>조건에 맞는 공개 영상이 없습니다.</p>';
  return `<ul>${videos.map(video => `<li><label><input type="checkbox" data-reference-result value="${escape(video.url)}">
    <strong>${escape(video.title)}</strong> · ${escape(video.channel_title)}
    · 조회수 ${formatCount(video.view_count)} · 좋아요 ${formatCount(video.like_count)} · 댓글 ${formatCount(video.comment_count)}
    ${video.duration_sec ? `· ${formatLearningTime(video.duration_sec)}` : ''} · ${escape((video.published_at || '').slice(0, 10))}</label></li>`).join('')}</ul>`;
}

export function referenceSignalOptions(values = {}) {
  const options = {};
  const read = (name, label, valid) => {
    const raw = String(values[name] ?? '').trim();
    if (!raw) return;
    const number = Number(raw);
    if (!Number.isFinite(number) || !valid(number)) throw Error(label);
    options[name] = number;
  };
  read('transition_threshold', '화면 전환 기준은 0보다 크고 1보다 작은 값으로 입력하세요.', value => value > 0 && value < 1);
  read('audio_window_sec', '소리 측정 간격은 0.02초 이상으로 입력하세요.', value => value >= 0.02);
  read('onset_rise_db', '짧은 소리 변화 기준은 0보다 큰 dB 값으로 입력하세요.', value => value > 0);
  if (options.onset_rise_db !== undefined && options.audio_window_sec === undefined) {
    throw Error('짧은 소리 변화를 찾으려면 소리 측정 간격도 입력하세요.');
  }
  return options;
}

export function referenceQueuePayload(text, interval, signalValues) {
  const urls = String(text).split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (!urls.length) throw Error('분석할 공개 YouTube 영상 링크를 입력하세요.');
  const seconds = Number(interval);
  if (!Number.isFinite(seconds) || seconds <= 0) throw Error('화면 확인 간격을 0보다 큰 초 단위로 입력하세요.');
  for (const [index, value] of urls.entries()) {
    let url;
    try { url = new URL(value); } catch { /* Report the line together with invalid watch URLs. */ }
    const host = url?.hostname?.toLowerCase();
    let id;
    if (host === 'youtu.be') id = url.pathname.replace(/^\/|\/$/g, '');
    else if (['youtube.com','www.youtube.com','m.youtube.com'].includes(host)) {
      id = url.pathname === '/watch' ? url.searchParams.get('v') :
        url.pathname.match(/^\/(?:shorts|live|embed)\/([^/]+)\/?$/)?.[1];
    }
    if (url?.protocol !== 'https:' || url.username || url.password || url.port || !/^[A-Za-z0-9_-]{11}$/.test(id || '')) {
      throw Error(`${index + 1}번째 줄에 개별 YouTube 영상의 HTTPS 링크를 입력하세요.`);
    }
  }
  const signal_options = referenceSignalOptions(signalValues);
  return Object.keys(signal_options).length ? {urls, sample_interval_sec: seconds, signal_options}
    : {urls, sample_interval_sec: seconds};
}

function watchUrl(id, second) {
  if (!/^[A-Za-z0-9_-]{11}$/.test(id) || !Number.isFinite(second) || second < 0) return '';
  return `https://www.youtube.com/watch?v=${id}&t=${Math.floor(second)}`;
}

function watchLink(video, second, text, escape) {
  const href = watchUrl(video, second);
  return href ? `<a href="${escape(href)}" target="_blank" rel="noopener noreferrer" data-reference-watch>${escape(text)}</a>` : escape(text);
}

export function referenceDetailHtml(job, escape, selectedIds = new Set()) {
  const result = job.result;
  if (!result) return '';
  const metadata = result.metadata || {};
  const metrics = result.public_metrics || {};
  const counts = [['조회', metrics.views], ['좋아요', metrics.likes], ['댓글', metrics.comments]]
    .filter(([,value]) => Number.isFinite(value)).map(([label,value]) => `${label} ${value.toLocaleString('ko-KR')}`);
  const date = String(metadata.upload_date || '').replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3');
  const facts = [metadata.channel || result.channel_ref, date && `게시일 ${date}`,
    Number.isFinite(metadata.duration_sec) && `길이 ${formatLearningTime(metadata.duration_sec)}`].filter(Boolean);
  const sampling = [Number.isFinite(metadata.sample_count) && `확인한 화면 ${metadata.sample_count}개`,
    metadata.missed_sample_count > 0 && `읽지 못한 화면 ${metadata.missed_sample_count}개`].filter(Boolean);
  const patterns = result.patterns || [];
  const reviewing = job.status === 'READY';
  const signal = metadata.signal_analysis || {};
  const signalFacts = [
    signal.picture_change && `화면 변화 기준 ${signal.picture_change.threshold_scene_score} · 한 화면 변화 ${signal.picture_change.abrupt_count}곳 · 연속 변화 ${signal.picture_change.gradual_count}곳`,
    signal.sound && `소리 ${signal.sound.window_sec}초 단위 ${signal.sound.window_count}구간${signal.sound.onset_rise_db ? ` · ${signal.sound.onset_rise_db} dB 이상 짧은 상승 ${signal.sound.onset_count}곳` : ''}${signal.sound.description_model ? ' · 소리 설명 유사도 포함' : ''}`,
  ].filter(Boolean);
  const limits = [signal.picture_change?.limitation, signal.sound?.limitation].filter(Boolean);
  return `<div class="panel profile-settings">
    <h4>${watchLink(job.video_id, 0, metadata.title || 'YouTube 원본 영상', escape)}</h4>
    ${facts.length ? `<p>${escape(facts.join(' · '))}</p>` : ''}
    ${metadata.description ? `<details><summary>원본 영상 설명</summary><p>${escape(metadata.description)}</p></details>` : ''}
    ${metadata.categories?.length ? `<p>분류 · ${escape(metadata.categories.join(' · '))}</p>` : ''}
    ${counts.length ? `<p>공개 지표 · ${escape(counts.join(' · '))}</p>` : ''}
    <p>화면 확인 간격 ${escape(job.sample_interval_sec)}초 · ${escape([job.vision_model,job.model].filter(Boolean).join(' / '))}</p>
    ${sampling.length ? `<p>${escape(sampling.join(' · '))}</p>` : ''}
    ${signalFacts.length ? `<p>측정 · ${escape(signalFacts.join(' / '))}</p>` : ''}
    ${limits.map(text => `<p class="warning-text">${escape(text)}</p>`).join('')}
    ${reviewing ? '<p>다음 기획에 참고할 패턴을 선택하세요. 선택한 패턴이 없으면 영상 정보만 저장합니다.</p>' : ''}
    ${patterns.map(pattern => {
      const evidence = pattern.evidence || [];
      const title = escape(pattern.title);
      const checked = selectedIds.has(pattern.pattern_id) ? ' checked' : '';
      return `<article><h4>${reviewing ? `<label><input type="checkbox" data-reference-pattern value="${escape(pattern.pattern_id)}"${checked}> ${title}</label>` : title}</h4>
        <p>${escape(pattern.description)}</p>
        ${evidence.length ? `<ul>${evidence.map(item => `<li>${watchLink(job.video_id, item.at_sec, formatLearningTime(item.at_sec), escape)} · ${escape(item.observation || '')}</li>`).join('')}</ul>` : ''}
      </article>`;
    }).join('') || '<p>추출된 제작 패턴이 없습니다.</p>'}
    ${reviewing ? '<button type="button" class="accent-button" data-reference-action="approve">검토 결과 저장</button>' : ''}
  </div>`;
}

export function referenceStatusHtml(job, escape) {
  const action = (id, label) => `<button type="button" data-reference-action="${id}">${label}</button>`;
  const controls = [];
  if (['READY','SAVED'].includes(job.status)) controls.push(action('detail', job.status === 'READY' ? '패턴 검토' : '저장한 결과 보기'));
  if (['DISCARDED','FAILED'].includes(job.status)) controls.push(action('retry', '다시 분석'));
  if (['QUEUED','READY','FAILED'].includes(job.status)) controls.push(action('discard', '대기열에서 제외'));
  return `<div class="account-card"><div><h3>${escape(job.title || job.video_id)}</h3>
    <p>${escape(statuses[job.status] || job.status)}${['READY','SAVED'].includes(job.status) ? ` · 패턴 ${escape(job.pattern_count)}개` : ''}</p>
    ${job.error ? `<p class="warning-text">${escape(job.error)}</p>` : ''}</div><div>${controls.join(' ')}</div></div>`;
}

export function bindReferenceQueue(root, api, escape, refreshKnowledge) {
  if (!root || root.dataset.bound) return;
  root.dataset.bound = 'true';
  const form = root.querySelector('form'), list = root.querySelector('[data-reference-list]');
  const message = root.querySelector('[data-reference-message]'), empty = root.querySelector('[data-reference-empty]');
  const entries = new Map();
  let refreshVersion = 0, timer, busy = false;

  async function refresh() {
    const version = ++refreshVersion;
    clearTimeout(timer);
    let jobs;
    try { jobs = await api.referenceJobs(); }
    catch (error) {
      if (root.isConnected && version === refreshVersion) {
        empty.textContent = error.message;
        empty.hidden = false;
      }
      return;
    }
    if (!root.isConnected || version !== refreshVersion) return;
    const ids = new Set(jobs.map(job => job.job_id));
    for (const [id, entry] of entries) {
      if (!ids.has(id)) { entry.element.remove(); entries.delete(id); }
    }
    jobs.forEach((job,index) => {
      let entry = entries.get(job.job_id);
      if (!entry) {
        const element = document.createElement('article');
        element.dataset.referenceJob = job.job_id;
        element.innerHTML = '<div data-summary></div><div data-detail></div>';
        entry = {element, detailRequest:0};
        entries.set(job.job_id,entry);
      }
      if (entry.status !== job.status || entry.updated !== job.updated_at || entry.title !== job.title) {
        entry.element.querySelector('[data-summary]').innerHTML = referenceStatusHtml(job, escape);
        entry.element.querySelector('[data-detail]').replaceChildren();
        entry.detailRequest++;
        entry.selectedIds = new Set();
        Object.assign(entry, {status:job.status, updated:job.updated_at, title:job.title});
      }
      if (list.children[index] !== entry.element) list.insertBefore(entry.element, list.children[index] || null);
    });
    empty.hidden = Boolean(jobs.length);
    empty.textContent = '등록한 영상이 없습니다.';
    if (jobs.some(job => ['QUEUED','RUNNING'].includes(job.status))) {
      timer = setTimeout(() => { if (root.isConnected) refresh(); }, 4000);
    }
  }

  async function toggleDetail(entry, id) {
    const detail = entry.element.querySelector('[data-detail]');
    const request = ++entry.detailRequest;
    if (detail.hasChildNodes()) { detail.replaceChildren(); return; }
    detail.textContent = '결과를 불러오는 중입니다.';
    try {
      const job = await api.referenceJob(id);
      if (!root.isConnected || request !== entry.detailRequest) return;
      if (entry.status !== job.status || entry.updated !== job.updated_at) { await refresh(); return; }
      detail.innerHTML = referenceDetailHtml(job, escape, entry.selectedIds);
    } catch (error) {
      if (request === entry.detailRequest) { detail.replaceChildren(); message.textContent = error.message; }
    }
  }

  async function change(work) {
    if (busy) return;
    busy = true;
    root.setAttribute('aria-busy','true');
    try { message.textContent = await work(); }
    catch (error) { message.textContent = error.message; }
    finally { busy = false; root.removeAttribute('aria-busy'); await refresh(); }
  }

  form.onsubmit = event => {
    event.preventDefault();
    change(async () => {
      const urls = form.elements.namedItem('urls'), interval = form.elements.namedItem('interval');
      const field = name => form.elements.namedItem(name)?.value ?? '';
      const payload = referenceQueuePayload(urls.value, interval.value, {
        transition_threshold: field('transition_threshold'), audio_window_sec: field('audio_window_sec'),
        onset_rise_db: field('onset_rise_db')});
      const submitted = urls.value;
      const result = await api.enqueueReferences(payload);
      if (urls.value === submitted) urls.value = '';
      return `새로 등록한 영상 ${result.added}개 · 이미 등록된 영상 ${result.existing}개`;
    });
  };
  root.onchange = event => {
    const checkbox = event.target.closest('[data-reference-pattern]');
    if (!checkbox) return;
    const entry = entries.get(checkbox.closest('[data-reference-job]').dataset.referenceJob);
    if (checkbox.checked) entry.selectedIds.add(checkbox.value);
    else entry.selectedIds.delete(checkbox.value);
  };
  root.onclick = async event => {
    const link = event.target.closest('[data-reference-watch]');
    if (link && globalThis.aicutDesktop) {
      event.preventDefault();
      try { await globalThis.aicutDesktop.openLearningYoutube(link.href); }
      catch (error) { message.textContent = error.message; }
      return;
    }
    const button = event.target.closest('[data-reference-action]');
    if (!button || busy) return;
    const action = button.dataset.referenceAction;
    if (action === 'refresh') { await refresh(); return; }
    if (action === 'search') {
      // The search fields sit outside the queue form.
      const field = name => root.querySelector(`[name="${name}"]`)?.value ?? '';
      const results = root.querySelector('[data-reference-results]');
      const use = root.querySelector('[data-reference-action="use-results"]');
      busy = true;
      try {
        const payload = referenceSearchPayload({query: field('search_query'), channel: field('search_channel'),
          order: field('search_order'), duration: field('search_duration'), days: field('search_days'),
          count: field('search_count')});
        results.textContent = '검색하는 중입니다.';
        const found = await api.searchReferences(payload);
        results.innerHTML = referenceSearchResultsHtml(found.videos, escape);
        use.hidden = !found.videos.length;
        message.textContent = `공개 영상 ${found.videos.length}개를 찾았습니다.`;
      } catch (error) { results.replaceChildren(); use.hidden = true; message.textContent = error.message; }
      finally { busy = false; }
      return;
    }
    if (action === 'use-results') {
      const chosen = [...root.querySelectorAll('[data-reference-result]:checked')].map(input => input.value);
      if (!chosen.length) { message.textContent = '넣을 영상을 선택하세요.'; return; }
      const urls = form.elements.namedItem('urls');
      const existing = urls.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      urls.value = [...existing, ...chosen.filter(url => !existing.includes(url))].join('\n');
      message.textContent = `영상 ${chosen.length}개를 링크 칸에 넣었습니다. 화면 확인 간격을 정한 뒤 대기열에 추가하세요.`;
      return;
    }
    const id = button.closest('[data-reference-job]').dataset.referenceJob;
    const entry = entries.get(id);
    if (action === 'detail') { await toggleDetail(entry,id); return; }
    if (action === 'approve') {
      const selected = [...entry.element.querySelectorAll('[data-reference-pattern]:checked')].map(el => el.value);
      await change(async () => {
        await api.approveReference(id, selected);
        try { await refreshKnowledge(); }
        catch (error) { return `검토 결과를 저장했습니다. 콘텐츠 지식 목록을 불러오지 못했습니다. ${error.message}`; }
        return selected.length ? `제작 패턴 ${selected.length}개를 저장했습니다.` : '영상 정보를 저장했습니다.';
      });
    } else if (action === 'discard') {
      await change(async () => { await api.discardReference(id); return '대기열에서 제외했습니다.'; });
    } else if (action === 'retry') {
      await change(async () => { await api.retryReference(id); return '현재 선택한 모델로 다시 분석을 요청했습니다.'; });
    }
  };
  refresh();
}
