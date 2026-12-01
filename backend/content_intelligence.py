from __future__ import annotations

import uuid
import unicodedata
from typing import Any
from urllib.parse import parse_qs, urlparse


class ReferenceError(ValueError):
    pass


PRIVATE_ANALYTICS = frozenset({
    "click_through_rate", "ctr", "audience_retention", "retention_curve",
    "average_view_duration", "average_view_percentage", "rewatch_segments", "drop_off_segments",
    "audience_watch_ratio", "relative_retention_performance", "estimated_minutes_watched",
})
MEDIA_FIELDS = frozenset({"media_path", "source_media_path", "download_path", "local_video_path",
                          "original_video_bytes", "source_media_bytes", "original_video_base64",
                          "source_media_base64", "video_blob"})


def _canonical_key(value: Any) -> str:
    # APIs use both camelCase and snake_case; the separator must not decide
    # whether private channel metrics or original-media fields may be saved.
    return ''.join(character for character in unicodedata.normalize('NFKC', str(value)).casefold()
                   if character.isalnum())


def _reference_video_id(value: Any) -> str:
    if not isinstance(value,str) or not value.strip():
        raise ReferenceError('YouTube 영상 ID 또는 개별 영상 링크가 필요합니다.')
    value=value.strip()
    if '://' not in value:
        # Preserve existing imported IDs; valid YouTube URLs are canonicalized
        # below, without changing already stored legacy identifiers.
        return value
    from .learning_media import learning_input
    try:
        canonical=learning_input(value)
    except ValueError as error:
        raise ReferenceError('개별 YouTube 영상 링크를 확인하세요.') from error
    return parse_qs(urlparse(canonical).query)['v'][0]


def _nested_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(map(str, value)) | set().union(*(_nested_keys(item) for item in value.values()), set())
    if isinstance(value, list):
        return set().union(*(_nested_keys(item) for item in value), set())
    return set()


def validate_reference(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate one public YouTube reference analysis without retaining source media."""
    if not isinstance(payload, dict):
        raise ReferenceError("YouTube 레퍼런스는 객체여야 합니다.")
    forbidden_keys={_canonical_key(key) for key in PRIVATE_ANALYTICS | MEDIA_FIELDS}
    forbidden={key for key in _nested_keys(payload) if _canonical_key(key) in forbidden_keys}
    metrics = payload.get("public_metrics") or {}
    if not isinstance(metrics, dict):
        raise ReferenceError("public_metrics는 객체여야 합니다.")
    if forbidden:
        raise ReferenceError(f"공개 레퍼런스에 저장할 수 없는 필드입니다: {', '.join(sorted(forbidden))}")
    supplied_id=payload.get('video_id')
    supplied_url=payload.get('url')
    video_id=_reference_video_id(supplied_id if supplied_id not in (None,'') else supplied_url)
    if supplied_id not in (None,'') and supplied_url not in (None,'') and _reference_video_id(supplied_url)!=video_id:
        raise ReferenceError('영상 ID와 링크가 서로 다른 영상을 가리킵니다.')
    normalized_metrics = {}
    for key in ("views", "likes", "comments"):
        if key in metrics:
            value = int(metrics[key])
            if value < 0:
                raise ReferenceError(f"{key} 공개 지표는 음수일 수 없습니다.")
            normalized_metrics[key] = value
    metadata = payload.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ReferenceError("metadata는 객체여야 합니다.")
    patterns = payload.get("patterns") or []
    if not isinstance(patterns, list):
        raise ReferenceError("patterns는 배열이어야 합니다.")
    normalized_patterns = []
    for index, pattern in enumerate(patterns):
        if not isinstance(pattern, dict):
            raise ReferenceError(f"patterns[{index}]는 객체여야 합니다.")
        title = str(pattern.get("title", "")).strip()
        kind = str(pattern.get("kind", "")).strip()
        description = str(pattern.get("description", "")).strip()
        confidence = float(pattern.get("confidence", 0))
        if not title or not kind or not description:
            raise ReferenceError(f"patterns[{index}]의 kind, title, description이 필요합니다.")
        if not 0 <= confidence <= 1:
            raise ReferenceError(f"patterns[{index}].confidence는 0과 1 사이여야 합니다.")
        evidence = pattern.get("evidence") or []
        if not isinstance(evidence, list) or not all(isinstance(item, dict) for item in evidence):
            raise ReferenceError(f"patterns[{index}].evidence는 객체 배열이어야 합니다.")
        normalized_patterns.append({
            "pattern_id": str(pattern.get("pattern_id") or uuid.uuid4()),
            "kind": kind, "title": title, "description": description,
            "confidence": confidence, "evidence": evidence,
        })
    return {
        "reference_id": str(payload.get("reference_id") or uuid.uuid4()),
        "video_id": video_id,
        "channel_ref": str(payload.get("channel_ref", "")).strip() or None,
        "metadata": metadata,
        "public_metrics": normalized_metrics,
        "patterns": normalized_patterns,
        "media_discarded": bool(payload.get("media_discarded", False)),
    }
