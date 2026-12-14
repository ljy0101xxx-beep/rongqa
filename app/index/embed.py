"""dense 通道：默认 hashed char-ngram TF-IDF，可切 bge-m3（sentence-transformers）。

两种实现都只暴露 build/search，由 build_dense 按 EMBED_BACKEND 选择。
"""

import math
import re
import zlib
from collections import Counter
from pathlib import Path

from app.config import Settings

DENSE_DIM = 1 << 18
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[a-z0-9]+")


def dense_terms(text: str) -> dict[str, int]:
    lowered = text.lower()
    counter: Counter[str] = Counter()
    cjk = _CJK_RE.findall(lowered)
    for index in range(len(cjk) - 1):
        counter[cjk[index] + cjk[index + 1]] += 1
    for token in _LATIN_RE.findall(lowered):
        counter[token] += 1
    return dict(counter)


def _bucket(term: str) -> int:
    return zlib.crc32(term.encode("utf-8")) % DENSE_DIM


class DenseIndex:
    name = "hashed-char-tfidf"

    def __init__(self) -> None:
        self._ids: list[str] = []
        self._vectors: list[dict[int, float]] = []
        self._norms: list[float] = []
        self._idf: dict[int, float] = {}

    def build(self, chunks: list[dict]) -> None:
        term_counts = [dense_terms(chunk["text"]) for chunk in chunks]
        document_frequency: Counter[int] = Counter()
        for counts in term_counts:
            document_frequency.update({_bucket(term) for term in counts})

        total = len(chunks)
        self._idf = {
            bucket: math.log((total + 1) / (frequency + 1)) + 1.0
            for bucket, frequency in document_frequency.items()
        }

        vectors: list[dict[int, float]] = []
        norms: list[float] = []
        for counts in term_counts:
            vector: dict[int, float] = {}
            for term, frequency in counts.items():
                bucket = _bucket(term)
                weight = (1.0 + math.log(frequency)) * self._idf.get(bucket, 1.0)
                vector[bucket] = vector.get(bucket, 0.0) + weight
            norm = math.sqrt(sum(value * value for value in vector.values())) or 1.0
            vectors.append(vector)
            norms.append(norm)

        self._ids = [chunk["chunk_id"] for chunk in chunks]
        self._vectors = vectors
        self._norms = norms

    def _encode_query(self, question: str) -> dict[int, float]:
        counts = dense_terms(question)
        vector: dict[int, float] = {}
        for term, frequency in counts.items():
            bucket = _bucket(term)
            weight = (1.0 + math.log(frequency)) * self._idf.get(bucket, 1.0)
            vector[bucket] = vector.get(bucket, 0.0) + weight
        norm = math.sqrt(sum(value * value for value in vector.values())) or 1.0
        return {bucket: weight / norm for bucket, weight in vector.items()}

    def search(self, question: str, top_k: int) -> list[tuple[str, float]]:
        if not self._ids:
            return []
        query = self._encode_query(question)
        scored: list[tuple[str, float]] = []
        for chunk_id, vector, norm in zip(self._ids, self._vectors, self._norms):
            score = sum(weight * vector.get(bucket, 0.0) for bucket, weight in query.items())
            if score > 0:
                scored.append((chunk_id, round(score / norm, 4)))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


def resolve_model_path(model_name: str, model_dir: Path | None) -> str:
    """优先用 model_dir 下的本地权重（离线可复现），否则交给 HF 缓存/仓库名。"""
    if model_dir is not None:
        candidate = model_dir / model_name.split("/")[-1]
        if (candidate / "config.json").exists():
            return str(candidate)
    return model_name


class BgeDenseIndex:
    """bge-m3 dense：sentence-transformers 编码，归一化向量点积即余弦。"""

    def __init__(
        self,
        model_name: str = "BAAI/bge-m3",
        model_dir: Path | None = None,
        device: str = "cpu",
    ) -> None:
        self.name = f"bge:{model_name}"
        self._model_path = resolve_model_path(model_name, model_dir)
        self._device = device
        self._model = None
        self._ids: list[str] = []
        self._matrix = None

    def _get_model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_path, device=self._device)
        return self._model

    def build(self, chunks: list[dict]) -> None:
        model = self._get_model()
        self._ids = [chunk["chunk_id"] for chunk in chunks]
        self._matrix = model.encode(
            [chunk["text"] for chunk in chunks],
            batch_size=16,
            normalize_embeddings=True,
            show_progress_bar=False,
        )

    def search(self, question: str, top_k: int) -> list[tuple[str, float]]:
        if not self._ids or self._matrix is None:
            return []
        query = self._get_model().encode(
            [question], normalize_embeddings=True, show_progress_bar=False
        )[0]
        scores = self._matrix @ query
        ranked = sorted(
            zip(self._ids, scores.tolist()), key=lambda item: item[1], reverse=True
        )
        return [
            (chunk_id, round(float(score), 4)) for chunk_id, score in ranked[:top_k]
        ]


def build_dense(settings: Settings) -> DenseIndex | BgeDenseIndex:
    if settings.embed_backend == "bge":
        return BgeDenseIndex(
            settings.embed_model,
            settings.resolve(settings.model_dir),
            settings.model_device,
        )
    return DenseIndex()
