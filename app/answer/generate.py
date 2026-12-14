"""回答生成与 L1 / L2 闸门；未配置模型时保留检索直出的占位实现。"""

import json
from collections.abc import Iterator
from dataclasses import dataclass

from app.answer.llm import LLMError, StreamChunk, complete, stream
from app.answer.prompt import REFUSAL_TEXT, build_messages
from app.config import Settings
from app.retrieve.service import Hit

SNIPPET_CHARS = 160


@dataclass
class AnswerResult:
    text: str
    answerable: bool = True
    mode: str = "placeholder"
    usage: dict | None = None


def check_retrieval_gate(hits: list[Hit], settings: Settings) -> str | None:
    """L1 检索闸门：Top1 或 Top5 平均分低于阈值直接拒答，不进入生成。"""
    if not hits:
        return "L1: 未检索到任何片段"
    top1 = hits[0].evidence
    top_n = hits[:5]
    average = sum(hit.evidence for hit in top_n) / len(top_n)
    if top1 < settings.refuse_tau:
        return f"L1: Top1 证据分 {top1:.2f} < τ {settings.refuse_tau:.2f}"
    if average < settings.refuse_tau_avg:
        return f"L1: Top5 平均证据分 {average:.2f} < τ′ {settings.refuse_tau_avg:.2f}"
    return None


def check_evidence_coverage(hits: list[Hit], settings: Settings) -> str | None:
    """未配置 LLM 时的 L2 本地代理；配置后由模型的 answerable 判定承担。"""
    if not hits:
        return "L2: 没有可用证据"
    best = max(hit.coverage for hit in hits[:3])
    if best < settings.min_evidence_coverage:
        return f"L2: 问题要素覆盖 {best:.0%} < 下限 {settings.min_evidence_coverage:.0%}"
    return None


def parse_model_answer(text: str, usage: dict | None = None) -> AnswerResult:
    """模型正常直接输出答案；不可答时按 prompt 输出 {"answerable": false}。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            cleaned = "\n".join(lines[1:-1]).strip()
    if cleaned.startswith("{"):
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise LLMError("模型返回了无法解析的 JSON") from exc
        if payload.get("answerable") is False:
            return AnswerResult(text="", answerable=False, mode="llm", usage=usage)
        answer = payload.get("answer")
        if isinstance(answer, str) and answer.strip():
            return AnswerResult(text=answer.strip(), mode="llm", usage=usage)
        raise LLMError("模型 JSON 缺少有效的 answer 字段")
    if not cleaned:
        raise LLMError("模型返回了空答案")
    return AnswerResult(text=cleaned, mode="llm", usage=usage)


def _placeholder_answer(question: str, hits: list[Hit]) -> str:
    lines = [
        "（占位回答：检索直出，尚未接入生成模型）",
        f"围绕「{question}」，资料中直接相关的内容：",
    ]
    for hit in hits:
        snippet = " ".join(hit.chunk["text"].split())
        if len(snippet) > SNIPPET_CHARS:
            snippet = snippet[:SNIPPET_CHARS] + "…"
        lines.append(f"{hit.rank}. {snippet} [{hit.rank}]")
    lines.append("接入生成模型后将基于以上片段组织答案，引用编号对应下方 citations。")
    return "\n".join(lines)


def generate_answer(question: str, hits: list[Hit], settings: Settings) -> AnswerResult:
    if settings.llm_configured:
        text, usage = complete(build_messages(question, hits), settings)
        return parse_model_answer(text, usage)
    return AnswerResult(text=_placeholder_answer(question, hits))


def stream_answer(
    question: str, hits: list[Hit], settings: Settings
) -> Iterator[StreamChunk]:
    return stream(build_messages(question, hits), settings)


__all__ = [
    "AnswerResult",
    "REFUSAL_TEXT",
    "check_retrieval_gate",
    "check_evidence_coverage",
    "generate_answer",
    "parse_model_answer",
    "stream_answer",
]
