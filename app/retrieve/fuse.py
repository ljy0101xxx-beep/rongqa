"""RRF 融合：只用名次，避免向量分与 BM25 分数量纲不一致。"""


def rrf_fuse(
    dense_ids: list[str], bm25_ids: list[str], k: int = 60, limit: int = 20
) -> list[str]:
    scores: dict[str, float] = {}
    for rank, chunk_id in enumerate(dense_ids, start=1):
        scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    for rank, chunk_id in enumerate(bm25_ids, start=1):
        scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=scores.get, reverse=True)[:limit]
