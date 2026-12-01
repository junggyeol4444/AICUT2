// Human-marked word boundaries for comparing subtitle alignment models.
export function alignmentReferencePayload(audio, text, track = '0') {
  const lines = String(text || '').split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (!lines.length && !String(audio || '').trim()) return null;
  if (!String(audio || '').trim()) throw Error('단어 경계 비교에 사용할 음성 파일 경로를 입력하세요.');
  if (!lines.length) throw Error('단어와 시작·종료 시각을 한 줄에 하나씩 입력하세요.');
  const words = lines.map((line, index) => {
    const parts = line.split(',').map(part => part.trim());
    const [word, start, end] = parts;
    const values = [Number(start), Number(end)];
    if (parts.length !== 3 || !word || /\s/.test(word) || start === '' || end === ''
        || values.some(value => !Number.isFinite(value) || value < 0) || values[1] <= values[0]) {
      throw Error(`${index + 1}번째 줄을 "단어,시작초,종료초" 형식으로 입력하세요.`);
    }
    return {text: word, start_sec: values[0], end_sec: values[1]};
  });
  for (let index = 1; index < words.length; index++) {
    if (words[index].start_sec < words[index - 1].end_sec) throw Error('단어 시각이 겹치지 않도록 시간 순서로 입력하세요.');
  }
  const trackIndex = Number(track);
  if (!Number.isInteger(trackIndex) || trackIndex < 0) throw Error('음성 트랙 번호는 0 이상의 정수로 입력하세요.');
  return {alignment_audio: String(audio).trim(), alignment_track_index: trackIndex, alignment_reference: {words}};
}

export function alignmentResultSummary(result) {
  if (result.compared_word_count && result.compared_word_count === result.word_count) {
    return `평균 경계 오차 ${result.mean_boundary_error_ms}ms · 최대 ${result.max_boundary_error_ms}ms · ${result.word_count}단어`;
  }
  return `정렬 ${result.compared_word_count || 0}/${result.word_count}단어${result.mean_boundary_error_ms != null ? ` · 정렬된 단어 평균 ${result.mean_boundary_error_ms}ms` : ''}`;
}
