// TikTok, Facebook Page and Instagram connection and reviewed uploads.
const statusLabel = item => item?.connected ? '연결됨' : item?.configured ? '로그인 필요' : '앱 설정 필요';
const jobStatus = {QUEUED:'대기', UPLOADING:'업로드 중', COMPLETE:'완료', FAILED:'실패', CANCELLED:'취소됨'};
const platformNames = {tiktok:'TikTok', facebook:'Facebook 페이지', instagram:'Instagram 릴스'};

export function socialAccountsHtml(social = {}, escape) {
  const tiktok = social.tiktok || {}, facebook = social.facebook || {}, instagram = social.instagram || {};
  return `<article class="account-card"><div><h3>TikTok <span class="output-status ${tiktok.connected ? 'complete' : ''}">${statusLabel(tiktok)}</span></h3>
      <p>영상을 TikTok 앱의 받은 편지함에 초안으로 보냅니다. 게시는 TikTok 앱에서 직접 완료합니다.</p></div>
      <button data-social-connect="tiktok" ${tiktok.configured ? '' : 'disabled'}>TikTok 연결</button>${tiktok.connected ? '<button data-social-disconnect="tiktok">연결 해제</button>' : ''}</article>
    <details class="account-config"><summary>TikTok 앱 설정</summary><p>TikTok for Developers에서 Login Kit(데스크톱)과 Content Posting API를 추가한 앱의 정보를 입력하세요. 리디렉션 URI에는 연결할 때 표시되는 주소를 등록해야 합니다.</p>
      <label>Client key<input id="social-tiktok-key" autocomplete="off"></label><label>Client secret<input id="social-tiktok-secret" type="password" autocomplete="off"></label>
      <button data-social-configure="tiktok">앱 설정 저장</button></details>
    <article class="account-card"><div><h3>Facebook · Instagram <span class="output-status ${facebook.connected ? 'complete' : ''}">${statusLabel(facebook)}</span></h3>
      <p>Facebook 페이지 영상과 페이지에 연결된 Instagram 프로페셔널 계정의 릴스를 올립니다.${facebook.targets?.length ? ` 페이지 ${escape(facebook.targets.length)}개 · Instagram 계정 ${escape((instagram.targets || []).length)}개` : ''}</p></div>
      <button data-social-connect="meta" ${facebook.configured ? '' : 'disabled'}>Facebook 연결</button>${facebook.connected ? '<button data-social-disconnect="meta">연결 해제</button>' : ''}</article>
    <details class="account-config"><summary>Meta 앱 설정</summary><p>Meta for Developers 앱의 ID와 보안 비밀번호를 입력하세요. Instagram 이어받기 업로드는 Facebook Login for Business 구성 ID가 필요할 수 있습니다. 리디렉션 URI 등록과 앱 검수 상태는 Meta 대시보드에서 확인하세요.</p>
      <label>앱 ID<input id="social-meta-id" autocomplete="off"></label><label>앱 보안 비밀번호<input id="social-meta-secret" type="password" autocomplete="off"></label>
      <label>로그인 구성 ID (선택)<input id="social-meta-config" autocomplete="off"></label>
      <button data-social-configure="meta">앱 설정 저장</button></details>`;
}

export function socialUploadHtml(social = {}, episodes = [], jobs = [], escape) {
  const targets = platform => (social[platform]?.targets || []).map(item =>
    `<option value="${escape(item.id)}" data-platform="${platform}">${escape(item.name)}</option>`).join('');
  const ready = episodes.filter(e => e.render_status === 'COMPLETE' && e.output_mp4_path);
  return `<section class="panel profile-settings" data-social-upload><h2>TikTok · Facebook · Instagram 업로드</h2>
    <label>저장된 영상<select id="social-episode"><option value="">업로드할 영상을 선택하세요</option>${ready.map((e, i) =>
      `<option value="${escape(e.episode_id)}">${i + 1}. ${escape(e.metadata?.title || '영상')}</option>`).join('')}</select></label>
    <label>플랫폼<select id="social-platform"><option value="tiktok">TikTok (초안)</option><option value="facebook">Facebook 페이지</option><option value="instagram">Instagram 릴스 (공개 게시)</option></select></label>
    <label>페이지 또는 계정<select id="social-target"><option value="">TikTok은 선택하지 않습니다</option>${targets('facebook')}${targets('instagram')}</select></label>
    <label>설명<textarea id="social-caption" maxlength="2200"></textarea></label>
    <label><input id="social-publish" type="checkbox">Facebook 페이지에 바로 게시 (해제하면 게시하지 않은 영상으로 올립니다)</label>
    <label class="review-consent"><input id="social-public-consent" type="checkbox">Instagram 릴스는 비공개로 올릴 수 없어 바로 공개됩니다. 공개 게시에 동의합니다.</label>
    <label class="review-consent"><input id="social-reviewed" type="checkbox">영상을 확인했으며 선택한 계정으로 업로드하는 데 동의합니다.</label>
    <button class="accent-button" data-social-upload-run>업로드 요청</button>
    ${jobs.map(job => `<p>${escape(platformNames[job.platform] || job.platform)} · ${escape(jobStatus[job.status] || job.status)}${job.total_bytes ? ` · ${escape(Math.round(job.uploaded_bytes / job.total_bytes * 100))}%` : ''}${job.remote_status ? ` · ${escape(job.remote_status)}` : ''}${job.error ? ` · ${escape(job.error)}` : ''}${job.status === 'UPLOADING' ? ` <button data-social-cancel="${escape(job.job_id)}">취소</button>` : ''}</p>`).join('')}
  </section>`;
}

export function socialUploadPayload(values) {
  if (!values.episode_id) throw Error('영상을 선택하세요.');
  if (!values.reviewed) throw Error('영상을 검수하고 업로드 동의를 선택하세요.');
  if (!['tiktok','facebook','instagram'].includes(values.platform)) throw Error('플랫폼을 선택하세요.');
  if (values.platform !== 'tiktok' && !values.target_id) throw Error('업로드할 페이지 또는 계정을 선택하세요.');
  if (values.platform === 'instagram' && !values.confirm_public) throw Error('Instagram 공개 게시에 동의해야 합니다.');
  return {episode_id: values.episode_id, platform: values.platform, caption: values.caption || '',
    ...(values.platform === 'tiktok' ? {} : {target_id: values.target_id}),
    ...(values.platform === 'facebook' ? {publish: Boolean(values.publish)} : {}),
    ...(values.platform === 'instagram' ? {confirm_public: true} : {})};
}
