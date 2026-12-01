"""Identify the actual locally installed model behind an Ollama tag.

This helper only queries the local model list.  Failure, ambiguity, or an invalid
digest is represented by None so callers can decline to reuse cached results.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request


_TAGS_URL = 'http://127.0.0.1:11434/api/tags'
_DIGEST = re.compile(r'^(?:sha256:)?([0-9a-fA-F]{64})$')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never send a local service request to another origin.
        return None


def _canonical_name(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        return None
    name = value.casefold()
    # A missing tag means :latest; a colon in a registry's hostname is not a tag.
    if ':' not in name.rsplit('/', 1)[-1]:
        name += ':latest'
    return name


def get_local_model_digest(model: str, *, timeout: float = 5.0) -> str | None:
    """Return ``sha256:<digest>`` for exactly one installed model, otherwise None.

    No proxy or redirect is used.  A missing/malformed model list, missing model,
    conflicting duplicate names, invalid digest, or connection failure disables
    identity-based cache reuse rather than guessing from the model's tag.
    This is a point-in-time snapshot, not proof a model cannot change afterwards.
    """
    target = _canonical_name(model)
    if target is None:
        return None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(urllib.request.Request(_TAGS_URL), timeout=timeout) as response:
            payload = json.load(response)
        if not isinstance(payload, dict) or not isinstance(payload.get('models'), list):
            return None
        matches = []
        for entry in payload['models']:
            if not isinstance(entry, dict):
                return None
            # A model entry should not claim two distinct names.  Do not silently
            # select one when the service gives inconsistent identity information.
            names = {_canonical_name(entry.get(key)) for key in ('name', 'model')
                     if entry.get(key) is not None}
            if None in names:
                return None
            if target not in names:
                continue
            if len(names) != 1:
                return None
            digest = entry.get('digest')
            match = _DIGEST.fullmatch(digest) if isinstance(digest, str) else None
            if not match:
                return None
            matches.append('sha256:' + match.group(1).lower())
        if len(matches) != 1:
            return None
        return matches[0]
    except (OSError, ValueError, TypeError, UnicodeError, urllib.error.URLError):
        return None
