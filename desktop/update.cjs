// Update check against the GitHub Releases of a repository the user chose.
// It only reports a newer release and opens its page; nothing is downloaded
// or installed automatically.
const REPOSITORY = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;

function parseRepository(value) {
  const text = String(value ?? '').trim().replace(/^https:\/\/github\.com\//, '').replace(/\.git$/, '').replace(/\/+$/, '');
  if (!REPOSITORY.test(text) || text.split('/')[1].startsWith('.')) throw new Error('저장소는 owner/repo 형식으로 입력하세요. 예: junggyeol4444/AICUT2');
  return text;
}

function parseVersion(value) {
  const match = String(value ?? '').trim().match(/^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/);
  return match ? { parts: match.slice(1, 4).map(Number), pre: match[4] || '' } : null;
}

// 1 when a is newer than b, -1 when older, 0 when equal; null when either is not x.y.z.
function compareVersions(a, b) {
  const left = parseVersion(a), right = parseVersion(b);
  if (!left || !right) return null;
  for (let index = 0; index < 3; index++) {
    if (left.parts[index] !== right.parts[index]) return left.parts[index] > right.parts[index] ? 1 : -1;
  }
  if (left.pre === right.pre) return 0;
  if (!left.pre) return 1;
  if (!right.pre) return -1;
  return left.pre > right.pre ? 1 : -1;
}

function releasePage(repository, url) {
  const parsed = new URL(url);
  if (parsed.protocol !== 'https:' || parsed.hostname !== 'github.com' || parsed.username || parsed.password
      || !parsed.pathname.startsWith(`/${repository}/releases/`)) throw new Error('이 저장소의 릴리스 주소가 아닙니다.');
  return parsed.href;
}

async function checkForUpdate({ repository, current, fetch: request = fetch }) {
  const repo = parseRepository(repository);
  if (!parseVersion(current)) throw new Error(`현재 앱 버전(${current})을 읽지 못했습니다.`);
  const response = await request(`https://api.github.com/repos/${repo}/releases/latest`, {
    headers: { Accept: 'application/vnd.github+json', 'User-Agent': 'AICUT-update-check' }, redirect: 'error' });
  if (response.status === 404) throw new Error('공개된 릴리스가 없거나 저장소를 찾지 못했습니다. 비공개 저장소는 확인할 수 없습니다.');
  if (response.status === 403 || response.status === 429) throw new Error('GitHub 요청 한도에 걸렸습니다. 잠시 뒤 다시 확인하세요.');
  if (!response.ok) throw new Error(`업데이트 확인에 실패했습니다 (${response.status}).`);
  const release = await response.json();
  const latest = String(release.tag_name ?? '').trim();
  const order = compareVersions(latest, current);
  if (order === null) throw new Error(`릴리스 태그(${latest || '없음'})가 x.y.z 버전 형식이 아니라 비교하지 못했습니다.`);
  return {
    repository: repo, current, latest: latest.replace(/^v/, ''), newer: order > 0,
    name: String(release.name ?? ''), published_at: release.published_at ?? null,
    url: releasePage(repo, release.html_url), notes: String(release.body ?? '').slice(0, 2000),
    assets: Array.isArray(release.assets) ? release.assets.map(asset => ({ name: String(asset.name), size: Number(asset.size) || 0 })) : [],
  };
}

module.exports = { parseRepository, compareVersions, checkForUpdate, releasePage };
