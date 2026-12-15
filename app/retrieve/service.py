"""检索编排：两路召回 → RRF 融合 → 轻量重排 → Top-K，支持 A/B/C 三模式。"""

import threading
import time
from dataclasses import dataclass, field

from app.config import Settings
from app.index.bm25 import BM25Index
from app.index.embed import build_dense
from app.index.store import ChunkStore
from app.retrieve.fuse import rrf_fuse
from app.retrieve.rerank import build_reranker

MODES = ("vector", "hybrid", "hybrid_rerank")


@dataclass
class Hit:
    chunk: dict
    rank: int
    score: float = 0.0
    evidence: float = 0.0
    coverage: float = 0.0
    dense_score: float = 0.0
    bm25_score: float = 0.0
    extra: dict = field(default_factory=dict)


class RetrievalService:
    def __init__(self, store: ChunkStore, settings: Settings) -> None:
        self._store = store
        self._settings = settings
        self._dense = build_dense(settings)
        self._bm25 = BM25Index()
        self._reranker = build_reranker(settings)
        self._built_revision = -1
        self._build_lock = threading.Lock()

    def _ensure_index(self) -> None:
        """按 revision 惰性重建；重建在新对象上完成后再原子替换，避免并发读到半成品索引。"""
        if self._built_revision == self._store.revision:
            return
        with self._build_lock:
            if self._built_revision == self._store.revision:
                return
            revision = self._store.revision
            chunks = list(self._store.chunks)
            dense = build_dense(self._settings)
            dense.build(chunks)
            bm25 = BM25Index()
            bm25.build(chunks)
            self._dense = dense
            self._bm25 = bm25
            self._built_revision = revision

    @property
    def dense_name(self) -> str:
        return self._dense.name

    @property
    def reranker_name(self) -> str:
        return self._reranker.name

    def search(
        self, question: str, mode: str, top_k: int
    ) -> tuple[list[Hit], dict[str, int]]:
        started = time.perf_counter()
        self._ensure_index()
        # 取一次快照：重建只替换引用，读到的是同一个完整版本
        dense_index = self._dense
        bm25_index = self._bm25
        chunks_by_id = {chunk["chunk_id"]: chunk for chunk in self._store.chunks}

        dense_hits = dense_index.search(question, self._settings.dense_top_k)
        bm25_hits = bm25_index.search(question, self._settings.bm25_top_k)
        dense_scores = dict(dense_hits)
        bm25_scores = dict(bm25_hits)
        retrieve_ms = int((time.perf_counter() - started) * 1000)

        rerank_started = time.perf_counter()
        fused_ids = rrf_fuse(
            [chunk_id for chunk_id, _ in dense_hits],
            [chunk_id for chunk_id, _ in bm25_hits],
            self._settings.rrf_k,
            self._settings.dense_top_k,
        )
        rrf_scores = {
            chunk_id: round(1.0 / (self._settings.rrf_k + index), 6)
            for index, chunk_id in enumerate(fused_ids, start=1)
        }

        if mode == "vector":
            ordered_ids = [chunk_id for chunk_id, _ in dense_hits][:top_k]
        elif mode == "hybrid":
            ordered_ids = fused_ids[:top_k]
        else:
            ordered_ids = fused_ids

        candidates = [chunks_by_id[cid] for cid in ordered_ids if cid in chunks_by_id]
        scored = self._reranker.score(question, candidates, self._bm25.idf)
        if mode == "hybrid_rerank":
            ranked = sorted(zip(candidates, scored), key=lambda item: item[1][0], reverse=True)
            candidates = [chunk for chunk, _ in ranked][:top_k]
            scored = [score for _, score in ranked][:top_k]
        else:
            candidates = candidates[:top_k]
            scored = scored[:top_k]

        rerank_ms = int((time.perf_counter() - rerank_started) * 1000)

        hits: list[Hit] = []
        for rank, (chunk, (evidence, coverage)) in enumerate(zip(candidates, scored), start=1):
            chunk_id = chunk["chunk_id"]
            if mode == "vector":
                score = dense_scores.get(chunk_id, 0.0)
            elif mode == "hybrid":
                score = rrf_scores.get(chunk_id, 0.0)
            else:
                score = evidence
            hits.append(
                Hit(
                    chunk=chunk,
                    rank=rank,
                    score=round(score, 4),
                    evidence=evidence,
                    coverage=coverage,
                    dense_score=dense_scores.get(chunk_id, 0.0),
                    bm25_score=bm25_scores.get(chunk_id, 0.0),
                )
            )
        return hits, {"retrieve": retrieve_ms, "rerank": rerank_ms}
