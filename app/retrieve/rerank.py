"""重排：默认轻量词法实现，可切 bge-reranker-v2-m3（cross-encoder）。

分数语义保持「0-1 相关性」，因此同一套 τ 仍可用；覆盖率始终由词法口径计算，
保证 L2 闸门（MIN_EVIDENCE_COVERAGE）在不同重排后端间可比。
"""

import re
from collections.abc import Callable
from pathlib import Path

from app.config import Settings
from app.index.bm25 import QUERY_SYNONYMS, tokenize
from app.index.embed import resolve_model_path

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _bigrams(text: str) -> set[str]:
    chars = _CJK_RE.findall(text)
    return {chars[index] + chars[index + 1] for index in range(len(chars) - 1)}


def score_chunks(
    question: str,
    chunks: list[dict],
    idf: Callable[[str], float] | None = None,
) -> list[tuple[float, float]]:
    """返回 [(证据分, 问题要素覆盖率)]，与 chunks 一一对应。

    词法证据分 = 0.65 × idf 加权词覆盖 + 0.25 × 字二元组重合 + 0.10 × 标题/章节命中。
    """
    query_tokens = tokenize(question)
    if not query_tokens:
        return [(0.0, 0.0) for _ in chunks]

    weight = {token: (idf(token) if idf else 1.0) for token in query_tokens}
    total_weight = sum(weight.values()) or 1.0
    question_bigrams = _bigrams(question)

    results: list[tuple[float, float]] = []
    for chunk in chunks:
        text = chunk["text"]
        tokens = set(tokenize(text))
        # 词覆盖感知查询侧同义改写（大专↔专科等），分母仍按原查询词计
        covered = sum(
            value
            for token, value in weight.items()
            if token in tokens
            or any(form in tokens for form in QUERY_SYNONYMS.get(token, ()))
        )
        coverage = covered / total_weight

        bigram_ratio = 0.0
        if question_bigrams:
            bigram_ratio = len(question_bigrams & _bigrams(text)) / len(question_bigrams)

        heading = f"{chunk.get('title', '')} {chunk.get('section', '')}"
        heading_hit = 1.0 if any(token in heading for token in query_tokens if len(token) >= 2) else 0.0

        score = 0.65 * coverage + 0.25 * bigram_ratio + 0.10 * heading_hit
        results.append((round(min(score, 0.99), 4), round(min(coverage, 1.0), 4)))
    return results


class LexicalReranker:
    name = "lightweight-lexical"

    def score(
        self,
        question: str,
        chunks: list[dict],
        idf: Callable[[str], float] | None = None,
    ) -> list[tuple[float, float]]:
        return score_chunks(question, chunks, idf)


class BgeReranker:
    """bge-reranker-v2-m3：cross-encoder 打 0-1 相关性分；覆盖率沿用词法口径。"""

    name = "bge-reranker-v2-m3"

    def __init__(
        self,
        model_name: str = "BAAI/bge-reranker-v2-m3",
        model_dir: Path | None = None,
        device: str = "cpu",
    ) -> None:
        self._model_path = resolve_model_path(model_name, model_dir)
        self._device = device
        self._model = None

    def _get_model(self):
        if self._model is None:
            from sentence_transformers import CrossEncoder

            self._model = CrossEncoder(self._model_path, device=self._device)
        return self._model

    def score(
        self,
        question: str,
        chunks: list[dict],
        idf: Callable[[str], float] | None = None,
    ) -> list[tuple[float, float]]:
        if not chunks:
            return []
        lexical = score_chunks(question, chunks, idf)
        raw = self._get_model().predict(
            [(question, chunk["text"]) for chunk in chunks],
            batch_size=8,
            show_progress_bar=False,
        )
        return [
            (round(min(max(float(value), 0.0), 0.99), 4), coverage)
            for value, (_, coverage) in zip(raw, lexical)
        ]


def build_reranker(settings: Settings) -> LexicalReranker | BgeReranker:
    if settings.rerank_backend == "bge":
        return BgeReranker(
            settings.rerank_model,
            settings.resolve(settings.model_dir),
            settings.model_device,
        )
    return LexicalReranker()
