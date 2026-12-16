"""Front-door routing: a script first, the Chief model only for real ambiguity."""
from __future__ import annotations

import re

from .seats import Seat

WORD = re.compile(r"[^\W_]+")  # letters and digits in any script: keywords may be in any language


def keyword_route(text: str, workers: list[Seat], default_owner: str) -> str | None:
    """Owner by keyword stems. None means the request touches several domains: ask the Chief."""
    words = WORD.findall(text.lower())
    hits = [s.name for s in workers if any(w.startswith(k) for w in words for k in s.keywords)]
    if not hits:
        return default_owner
    return hits[0] if len(hits) == 1 else None
