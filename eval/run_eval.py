"""评测脚本：语料离线入库 → 逐题 × 三模式检索 → 逐题指标写 CSV。

语料与索引都在临时目录，跑完即删，不碰 data/index 与 logs/。
用法：
  .\\.venv\\Scripts\\python.exe eval\\run_eval.py                 # dev + test，三模式
  .\\.venv\\Scripts\\python.exe eval\\run_eval.py --split dev
  .\\.venv\\Scripts\\python.exe eval\\run_eval.py --modes hybrid_rerank --top-k 10
  .\\.venv\\Scripts\\python.exe eval\\run_eval.py --corpus-dir eval\\official\\raw --gold-file eval\\official\\goldenset.jsonl --manifest eval\\official\\manifest.json
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT))

from app.answer.generate import (  # noqa: E402
    check_evidence_coverage,
    check_retrieval_gate,
    generate_answer,
)
from app.answer.llm import LLMError  # noqa: E402
from app.answer.verify import verify_citations  # noqa: E402
from app.config import Settings  # noqa: E402
from app.index.store import ChunkStore  # noqa: E402
from app.ingest.chunk import build_chunks  # noqa: E402
from app.ingest.parse import SUPPORTED_SUFFIXES, parse_document  # noqa: E402
from app.retrieve.service import MODES, RetrievalService  # noqa: E402

CORPUS_DIR = EVAL_DIR / "corpus"
GOLD_FILE = EVAL_DIR / "goldenset.jsonl"
RESULT_DIR = EVAL_DIR / "results"

FIELDS = [
    "id", "split", "mode", "question", "answerable", "category",
    "refused", "refuse_layer", "refuse_reason",
    "top1_doc", "top1_evidence", "top5_avg_evidence", "best_coverage",
    "recall_at_k", "mrr_at_k", "relevant_rank", "evidence_hit",
    "retrieved_docs", "retrieve_ms", "rerank_ms", "generate_ms",
    "answer_mode", "answer_fact_hit", "answer", "generation_error",
]


def load_questions(split: str, gold_file: Path) -> list[dict]:
    items = []
    for line in gold_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        item = json.loads(line)
        if split != "all" and item["split"] != split:
            continue
        items.append(item)
    return items


def build_corpus(
    settings: Settings,
    corpus_dir: Path = CORPUS_DIR,
    manifest_path: Path | None = None,
) -> tuple[ChunkStore, dict[str, str], Path]:
    """离线入库评测语料，返回 (store, doc_id -> 语料文件名, 临时目录)。"""
    workdir = Path(tempfile.mkdtemp(prefix="rongqa-eval-"))
    store = ChunkStore(workdir / "chunks.json")
    name_by_doc: dict[str, str] = {}
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path else []
    )
    source_by_name = {
        item["filename"]: item for item in manifest if item.get("collect", True)
    }

    for path in sorted(corpus_dir.iterdir()):
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        raw = path.read_bytes()
        parsed = parse_document(raw, path.name)
        if not parsed.blocks:
            raise RuntimeError(f"语料解析为空：{path.name}")
        source = source_by_name.get(path.name, {})
        meta = {
            "title": source.get("title") or parsed.title or path.stem,
            "source_url": source.get("source_url")
            or f"https://example.local/chengdu-policy/{path.name}",
            "doc_number": source.get("doc_number", ""),
            "issuing_agency": source.get("issuing_agency", ""),
            "effective_date": source.get("effective_date", ""),
            "publish_date": source.get("publish_date", ""),
            "content_hash": hashlib.sha256(
                "\n".join(block.text for block in parsed.blocks).encode("utf-8")
            ).hexdigest(),
        }
        doc_id = store.new_doc_id()
        chunks = build_chunks(parsed, doc_id, meta, settings)
        if not chunks:
            raise RuntimeError(f"语料切分为空：{path.name}")
        store.add_document(chunks)
        name_by_doc[doc_id] = path.stem
    if manifest_path:
        missing = set(source_by_name) - {path.name for path in corpus_dir.iterdir()}
        if missing:
            raise RuntimeError(f"来源清单中的原文缺失：{sorted(missing)}")
    return store, name_by_doc, workdir


def score_row(
    item: dict,
    hits,
    mode: str,
    top_k: int,
    name_by_doc: dict[str, str],
    settings: Settings,
    use_generation: bool = False,
) -> dict:
    gold = set(item["gold_docs"])
    titles: list[str] = []
    for hit in hits[:top_k]:
        name = name_by_doc.get(hit.chunk["doc_id"], hit.chunk["doc_id"])
        if name not in titles:
            titles.append(name)

    relevant_rank = 0
    for rank, hit in enumerate(hits[:top_k], start=1):
        if name_by_doc.get(hit.chunk["doc_id"]) in gold:
            relevant_rank = rank
            break

    if gold:
        recall = len(gold & set(titles)) / len(gold)
        mrr = 1.0 / relevant_rank if relevant_rank else 0.0
    else:
        recall, mrr = None, None

    must = item.get("must_contain") or []
    joined = "\n".join(hit.chunk["text"] for hit in hits[:top_k])
    evidence_hit = all(keyword in joined for keyword in must) if must else None

    answer = ""
    answer_mode = "retrieval_only"
    answer_fact_hit = ""
    generation_error = ""
    generate_ms = 0

    l1 = check_retrieval_gate(hits, settings)
    reason = l1
    layer = "L1" if l1 else ""

    if use_generation and not reason:
        generation_started = time.perf_counter()
        try:
            result = generate_answer(item["question"], hits, settings)
            answer_mode = result.mode
            if not result.answerable:
                reason = "L2: 模型判断资料不足以回答"
                layer = "L2"
            else:
                answer = result.text
                reason = verify_citations(answer, len(hits))
                layer = "L3" if reason else ""
                if must:
                    answer_fact_hit = int(all(keyword in answer for keyword in must))
        except LLMError as exc:
            generation_error = str(exc)
            answer_mode = "error"
        generate_ms = int((time.perf_counter() - generation_started) * 1000)
    elif not reason:
        reason = check_evidence_coverage(hits, settings)
        layer = "L2" if reason else ""

    top1_evidence = hits[0].evidence if hits else 0.0
    top5_avg = (
        sum(hit.evidence for hit in hits[:5]) / len(hits[:5]) if hits else 0.0
    )
    best_coverage = max((hit.coverage for hit in hits[:3]), default=0.0)

    return {
        "id": item["id"],
        "split": item["split"],
        "mode": mode,
        "question": item["question"],
        "answerable": "Y" if item["answerable"] else "N",
        "category": item["category"],
        "refused": "" if generation_error else ("Y" if reason else "N"),
        "refuse_layer": layer,
        "refuse_reason": reason or "",
        "top1_doc": titles[0] if titles else "",
        "top1_evidence": round(top1_evidence, 4),
        "top5_avg_evidence": round(top5_avg, 4),
        "best_coverage": round(best_coverage, 4),
        "recall_at_k": "" if recall is None else round(recall, 4),
        "mrr_at_k": "" if mrr is None else round(mrr, 4),
        "relevant_rank": "" if not gold else relevant_rank,
        "evidence_hit": "" if evidence_hit is None else int(evidence_hit),
        "retrieved_docs": " / ".join(titles),
        "retrieve_ms": 0,
        "rerank_ms": 0,
        "generate_ms": generate_ms,
        "answer_mode": answer_mode,
        "answer_fact_hit": answer_fact_hit,
        "answer": answer,
        "generation_error": generation_error,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="蓉答 RAG 离线评测")
    parser.add_argument("--split", default="all", choices=["dev", "test", "all"])
    parser.add_argument("--corpus-dir", type=Path, default=CORPUS_DIR)
    parser.add_argument("--gold-file", type=Path, default=GOLD_FILE)
    parser.add_argument("--manifest", type=Path, default=None, help="官方来源元数据 JSON")
    parser.add_argument(
        "--modes", default=",".join(MODES), help="逗号分隔，默认三模式全跑"
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--out", default="")
    parser.add_argument("--generate", action="store_true", help="真实调用生成模型，并执行 L2/L3")
    parser.add_argument("--ids", default="", help="只跑指定题号，逗号分隔")
    args = parser.parse_args()
    modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()]
    unknown = [mode for mode in modes if mode not in MODES]
    if unknown:
        parser.error(f"未知模式：{unknown}，可选 {list(MODES)}")

    settings = Settings()
    if args.generate and not settings.llm_configured:
        parser.error("--generate 需要先在 .env 配置 LLM_API_KEY")
    questions = load_questions(args.split, args.gold_file)
    if args.ids:
        wanted = {item.strip() for item in args.ids.split(",") if item.strip()}
        questions = [item for item in questions if item["id"] in wanted]
    if not questions:
        print(f"没有匹配 split={args.split} ids={args.ids or '全部'} 的题目")
        return 1

    store, name_by_doc, workdir = build_corpus(
        settings, args.corpus_dir, args.manifest
    )
    service = RetrievalService(store, settings)
    print(f"语料：{store.document_count()} 篇 / {store.chunk_count()} 块")
    print(
        f"题目：{len(questions)} 条（split={args.split}），模式：{modes}，"
        f"top_k={args.top_k}，真实生成={args.generate}"
    )

    rows: list[dict] = []
    started = time.perf_counter()
    for item in questions:
        for mode in modes:
            hits, timings = service.search(item["question"], mode, args.top_k)
            row = score_row(
                item, hits, mode, args.top_k, name_by_doc, settings, args.generate
            )
            row["retrieve_ms"] = timings["retrieve"]
            row["rerank_ms"] = timings["rerank"]
            rows.append(row)
            if args.generate:
                print(
                    f"{item['id']} {mode} refused={row['refused'] or 'ERROR'} "
                    f"layer={row['refuse_layer'] or '-'} generate={row['generate_ms']}ms"
                )

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = (
        Path(args.out)
        if args.out
        else RESULT_DIR
        / f"{args.corpus_dir.parent.name + '-' if args.manifest else ''}{'generated' if args.generate else args.split}-{args.split}-{time.strftime('%Y%m%d-%H%M%S')}.csv"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    elapsed = time.perf_counter() - started
    print(f"共 {len(rows)} 行，耗时 {elapsed:.1f}s → {out_path}")
    print(f"每题平均检索耗时 {sum(r['retrieve_ms'] + r['rerank_ms'] for r in rows) / len(rows):.1f}ms")

    shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
