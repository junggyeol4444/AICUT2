export function selectEpisode(episodes, candidateId, episodeId = null) {
  const related = episodes.filter(episode => episode.candidate_ids?.includes(candidateId));
  return related.find(episode => episode.episode_id === episodeId) || related[0] || null;
}

export function canPublish(episode) {
  return Boolean(episode?.render_status === 'COMPLETE' && episode.output_mp4_path);
}
