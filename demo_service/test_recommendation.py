"""Unit tests for the demo recommendation service."""
from demo_service.recommendation import BoundedRecommendationCache, rank_and_dedupe


def test_cache_memory_is_bounded() -> None:
    cache = BoundedRecommendationCache(max_entries=100)
    for i in range(500):
        cache.record(f"user-{i}", [f"sku-{i}"])
    assert len(cache) == 100


def test_rank_and_dedupe_descending_unique() -> None:
    items = [
        {"id": "p1", "score": 0.4},
        {"id": "p2", "score": 0.9},
        {"id": "p2", "score": 0.8},
        {"id": "p3", "score": 0.7},
    ]
    top = rank_and_dedupe(items, top_n=3)
    assert [x["id"] for x in top] == ["p2", "p3", "p1"]
