"""Lightweight demo microservice module used to exercise Code-Fix Agent verification workflows."""
from __future__ import annotations

from collections import deque
from typing import Any


class BoundedRecommendationCache:
    """Fixed-capacity request history cache (prevents unbounded OOM growth)."""

    def __init__(self, max_entries: int = 1000) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=max_entries)

    def record(self, user_id: str, items: list[str]) -> None:
        self._entries.append({"user_id": user_id, "items": list(items)})

    def __len__(self) -> int:
        return len(self._entries)


def rank_and_dedupe(candidates: list[dict[str, Any]], top_n: int = 5) -> list[dict[str, Any]]:
    """Sort candidates by descending score and deduplicate by product `id`."""
    ordered = sorted(candidates, key=lambda x: float(x.get("score", 0.0)), reverse=True)
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for item in ordered:
        pid = str(item["id"])
        if pid in seen:
            continue
        seen.add(pid)
        result.append(item)
        if len(result) >= top_n:
            break
    return result
