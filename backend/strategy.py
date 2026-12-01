from __future__ import annotations

import math
from collections import defaultdict

from .performance import PerformanceError, attribute_retention_to_cuts


def channel_strategy_draft(database, channel, profile, attribution_profile=None):
    snapshots = database.list_channel_performance(channel)
    if attribution_profile is None:
        return aggregate_edit_strategies(snapshots, profile)
    attribute_retention_to_cuts({}, [], attribution_profile, rendered_ranges=[])
    clocks = {}
    measured = []
    coverage = {'total_records': len(snapshots), 'matched_clock': 0, 'adequate_sample': 0,
                'with_observations': 0}
    for snapshot in snapshots:
        metrics = snapshot['metrics']
        if metrics.get('source') != 'YOUTUBE_ANALYTICS_API' or metrics.get('time_basis') != 'uploaded_edit_clock':
            continue
        key = snapshot['episode_id'], metrics.get('video_id')
        if key not in clocks:
            clocks[key] = database.uploaded_edit_clock(*key)
        if not clocks[key]:
            continue
        coverage['matched_clock'] += 1
        attribution = attribute_retention_to_cuts(metrics, [], attribution_profile, rendered_ranges=clocks[key]['ranges'])
        if attribution['status'] == 'READY':
            coverage['adequate_sample'] += 1
        if attribution['observations']:
            coverage['with_observations'] += 1
        measured.append({**snapshot, 'metrics': {**metrics, 'cut_attribution': attribution}})
    draft = aggregate_edit_strategies(measured, profile)
    draft['coverage'] = coverage
    draft['attribution_profile'] = dict(attribution_profile)
    return draft


def aggregate_edit_strategies(snapshots: list[dict], profile: dict) -> dict:
    """Aggregate correlation-only cut observations into guarded strategy proposals."""
    required = {"min_snapshots", "min_observations", "confidence_z", "minimum_effect"}
    if not required.issubset(profile):
        raise PerformanceError("전략 집계 기준은 채널 프로파일에서 모두 제공해야 합니다.")
    minimum_snapshots = int(profile["min_snapshots"])
    minimum_observations = int(profile["min_observations"])
    z_score = float(profile["confidence_z"])
    minimum_effect = float(profile["minimum_effect"])
    if (minimum_snapshots < 1 or minimum_observations < 2 or not math.isfinite(z_score)
            or not math.isfinite(minimum_effect) or z_score <= 0 or minimum_effect < 0):
        raise PerformanceError("전략 집계 프로파일 값이 올바르지 않습니다.")
    groups = defaultdict(lambda: defaultdict(list))
    latest = {}
    for snapshot in sorted(snapshots, key=lambda value: value.get('collected_at') or ''):
        metrics = snapshot.get("metrics", snapshot)
        if not isinstance(metrics.get("cut_attribution"), dict):
            continue
        # The 24h/7d/30d measurements of one published edit reuse the same
        # material and audience. Count that edit once, at its latest measured state.
        sample = snapshot.get('episode_id') or metrics.get('video_id') or snapshot.get('performance_id')
        if sample:
            latest[sample] = metrics['cut_attribution']
    for snapshot_id, attribution in latest.items():
        if attribution.get('status') != 'READY':
            continue
        for item in attribution.get("observations", []):
            key = (str(item.get("scene_role", "UNKNOWN")), str(item.get("pacing_mode", "UNKNOWN")))
            change = float(item["retention_change"])
            if math.isfinite(change):
                groups[key][snapshot_id].append(change)
    proposals = []
    for (scene_role, pacing_mode), edits in sorted(groups.items()):
        # Cuts within one edit are correlated. Estimate uncertainty between edits,
        # giving each video equal weight regardless of its number of measured cuts.
        values = [sum(cuts) / len(cuts) for cuts in edits.values()]
        sample_count, video_count = sum(len(cuts) for cuts in edits.values()), len(values)
        mean = sum(values) / video_count
        if sample_count < minimum_observations or video_count < minimum_snapshots or video_count < 2:
            decision, reason = "HOLD", "INSUFFICIENT_SAMPLE"
            lower = upper = None
        else:
            variance = sum((value - mean) ** 2 for value in values) / (video_count - 1)
            margin = z_score * math.sqrt(variance / video_count)
            lower, upper = mean - margin, mean + margin
            if lower > 0 and lower >= minimum_effect:
                decision, reason = "PROMOTE", "POSITIVE_INTERVAL"
            elif upper < 0 and upper <= -minimum_effect:
                decision, reason = "ROLLBACK", "NEGATIVE_INTERVAL"
            else:
                decision, reason = "HOLD", "UNCERTAIN_INTERVAL"
        proposals.append({
            "scene_role": scene_role, "pacing_mode": pacing_mode, "decision": decision, "reason": reason,
            "mean_retention_change": mean, "interval": {"lower": lower, "upper": upper},
            "observation_count": sample_count, "snapshot_count": video_count,
            "interpretation": "CORRELATION_ONLY_REQUIRES_EXPERIMENT",
        })
    return {"proposals": proposals, "profile": dict(profile), "sampling_basis":"latest_attributed_per_edit",
            "interval_basis":"between_edit_means"}
