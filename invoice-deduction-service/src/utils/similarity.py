"""Deterministic cosine similarity over bag-of-words token vectors."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _vector(text: str) -> Counter[str]:
    return Counter(tokenize(text))


def cosine_similarity(left: str, right: str) -> float:
    """Cosine similarity clamped to [0.0, 1.0]; 0.0 when either side is empty."""
    a, b = _vector(left), _vector(right)
    if not a or not b:
        return 0.0
    dot = sum(weight * b.get(token, 0) for token, weight in a.items())
    norm = math.sqrt(sum(w * w for w in a.values())) * math.sqrt(
        sum(w * w for w in b.values())
    )
    if norm == 0:
        return 0.0
    return max(0.0, min(1.0, dot / norm))


def best_similarity(target: str, candidates: Iterable[str]) -> float:
    """Highest cosine similarity between the target and any candidate text."""
    return max((cosine_similarity(target, candidate) for candidate in candidates), default=0.0)
