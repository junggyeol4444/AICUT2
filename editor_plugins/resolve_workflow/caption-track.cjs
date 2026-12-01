'use strict';
const fs = require('node:fs');
const { createHash } = require('node:crypto');

function readSubtitleFrames(asset, fps, totalFrames) {
  const data = fs.readFileSync(asset.path);
  if (createHash('sha256').update(data).digest('hex') !== asset.sha256)
    throw Error('준비한 SRT 파일이 변경됐습니다.');
  const blocks = data.toString('utf8').replace(/^\uFEFF/, '').trim().split(/\r?\n\r?\n/);
  if (blocks.length !== asset.count) throw Error('자막 개수가 편집 결과와 다릅니다.');
  function frame(time) {
    const [h, m, s, ms] = time.split(/[:,]/).map(Number);
    return Math.round((((h * 60 + m) * 60 + s) * 1000 + ms) * fps / 1000);
  }
  return blocks.map((block, i) => {
    const [id, range, ...text] = block.split(/\r?\n/);
    const match = /^(\d{2,}:\d{2}:\d{2},\d{3}) --> (\d{2,}:\d{2}:\d{2},\d{3})$/.exec(range);
    if (Number(id) !== i + 1 || !match || !text.some(line => line.trim()))
      throw Error('편집 자막의 형식이 올바르지 않습니다.');
    const start = frame(match[1]), end = frame(match[2]);
    if (start < 0 || end <= start || end > totalFrames)
      throw Error('자막 시각이 타임라인 범위를 벗어났습니다.');
    return {start, end};
  });
}

function importSubtitleTrack(pool, timeline, asset, fps, totalFrames) {
  if (!asset) return '이 결과에는 편집 자막 자료가 없습니다.';
  if (asset.status === 'none') return '이 결과에는 표시할 자막이 없습니다.';
  if (asset.status !== 'ready') return asset.message || '편집 자막을 준비하지 못했습니다.';
  let expected;
  try { expected = readSubtitleFrames(asset, fps, totalFrames); }
  catch (error) { return '자막 가져오기를 중단했습니다. ' + error.message; }
  let media;
  try { media = pool.ImportMedia([{FilePath:asset.path}]); } catch {}
  if (!media || media.length !== 1)
    return '다빈치 미디어 풀에서 ‘자막 가져오기’로 SRT를 연 뒤 자막 트랙의 시작에 놓으세요. 파일 위치 보기 버튼으로 찾을 수 있습니다.';
  const placeManually = '미디어 풀에 편집 자막을 가져왔습니다. SRT를 자막 트랙의 시작에 놓으세요.';
  let attempted = false;
  try {
    const base = timeline.GetStartFrame();
    const count = timeline.GetTrackCount('subtitle');
    if (!Number.isInteger(base) || !Number.isInteger(count) || count < 0) return placeManually;
    let track;
    for (let i = 1; i <= count; i++) {
      const items = timeline.GetItemListInTrack('subtitle', i);
      if (Array.isArray(items) && !items.length) { track = i; break; }
    }
    if (!track) {
      if (!timeline.AddTrack('subtitle')) return placeManually;
      track = count + 1;
      if (timeline.GetTrackCount('subtitle') !== track) return placeManually;
    }
    attempted = true;
    // No audio/video-only mediaType: let Resolve dispatch the subtitle media.
    pool.AppendToTimeline([{mediaPoolItem:media[0], trackIndex:track, recordFrame:base}]);
    const actual = timeline.GetItemListInTrack('subtitle', track);
    const order = (a, b) => a.start - b.start || a.end - b.end;
    const frames = Array.isArray(actual) ? actual.map(clip => {
      const start = clip.GetStart() - base;
      return {start, end:start + clip.GetDuration()};
    }).sort(order) : [];
    expected.sort(order);
    if (frames.length !== expected.length ||
        !frames.every((clip, i) => clip.start === expected[i].start && clip.end === expected[i].end))
      return '자막 자동 배치의 개수나 시각을 확인하지 못했습니다. 생성한 타임라인의 자막 트랙을 확인하세요. 비어 있으면 미디어 풀의 SRT를 타임라인 시작에 놓으세요.';
    return '편집 가능한 자막 ' + actual.length + '개의 시작 프레임과 길이를 확인했습니다. 글꼴과 색은 다빈치 자막 트랙 설정을 사용합니다.';
  } catch {
    return attempted ? '자막 자동 배치를 확인하지 못했습니다. 생성한 타임라인의 자막 트랙이 비어 있으면 미디어 풀의 SRT를 트랙 시작에 놓으세요.' : placeManually;
  }
}

module.exports = {readSubtitleFrames, importSubtitleTrack};
