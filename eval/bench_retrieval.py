"""检索层压测：分块规模扩展、语义后端与 HTTP 并发。

用法：
  .\\.venv\\Scripts\\python.exe eval\\bench_retrieval.py --scales 1,6,24
  .\\.venv\\Scripts\\python.exe eval\\bench_retrieval.py --scales 1 --backend bge
  .\\.venv\\Scripts\\python.exe eval\\bench_retrieval.py --http --concurrency 20 --requests 200

只测检索（不含 LLM 生成），结果写 eval/results/bench-*.json 并打印汇总。
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.index.store import ChunkStore  # noqa: E402
from app.retrieve.service import RetrievalService  # noqa: E402
from eval.run_eval import load_questions  # noqa: E402

GOLD_FILE = EVAL_DIR / "official" / "goldenset.jsonl"
CORPUS_DIR = EVAL_DIR / "official" / "raw"
MANIFEST = EVAL_DIR / "official" / "manifest.json"
RESULT_DIR = EVAL_DIR / "results"


class ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def rss_mb() -> float:
    """当前进程工作集（MB）；非 Windows 返回 0。"""
    try:
        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        func = ctypes.windll.psapi.GetProcessMemoryInfo
        func.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemoryCounters), wintypes.DWORD]
        func.restype = wintypes.BOOL
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if not func(handle, ctypes.byref(counters), counters.cb):
            return 0.0
        return round(counters.WorkingSetSize / 1024 / 1024, 1)
    except Exception:
        return 0.0


def replicate_chunks(source: list[dict], scale: int) -> list[dict]:
    """把语料按 scale 份复制，chunk_id / doc_id 加后缀，模拟索引规模增长。"""
    if scale == 1:
        return list(source)
    expanded: list[dict] = []
    for index in range(scale):
        for chunk in source:
            item = dict(chunk)
            item["chunk_id"] = f"{chunk['chunk_id']}-x{index}"
            item["doc_id"] = f"{chunk['doc_id']}-x{index}"
            expanded.append(item)
    return expanded


def build_base_chunks(settings: Settings) -> list[dict]:
    from eval.run_eval import build_corpus

    store, _, workdir = build_corpus(settings, CORPUS_DIR, MANIFEST)
    try:
        return list(store.chunks)
    finally:
        import shutil

        shutil.rmtree(workdir, ignore_errors=True)


def bench_scale(base: list[dict], scale: int, backend: str, questions: list[dict]) -> dict:
    settings = Settings()
    settings.embed_backend = backend
    workdir = Path(tempfile.mkdtemp(prefix="rongqa-bench-"))
    store = ChunkStore(workdir / "chunks.json")
    chunks = replicate_chunks(base, scale)
    started = time.perf_counter()
    store.add_document(chunks)
    store_ms = round((time.perf_counter() - started) * 1000, 1)

    service = RetrievalService(store, settings)
    before = rss_mb()
    cold_started = time.perf_counter()
    service.search(questions[0]["question"], "hybrid_rerank", 5)
    cold_ms = round((time.perf_counter() - cold_started) * 1000, 1)
    after = rss_mb()

    samples: list[float] = []
    for item in questions:
        started = time.perf_counter()
        service.search(item["question"], "hybrid_rerank", 5)
        samples.append((time.perf_counter() - started) * 1000)

    samples.sort()
    result = {
        "backend": backend,
        "scale": scale,
        "chunks": len(chunks),
        "store_write_ms": store_ms,
        "cold_first_query_ms": cold_ms,
        "latency_p50_ms": round(statistics.median(samples), 1),
        "latency_p95_ms": round(samples[int(len(samples) * 0.95) - 1], 1),
        "latency_mean_ms": round(statistics.mean(samples), 1),
        "latency_max_ms": round(samples[-1], 1),
        "rss_before_mb": before,
        "rss_after_build_mb": after,
        "rss_delta_mb": round(after - before, 1),
        "queries": len(samples),
    }
    import shutil

    shutil.rmtree(workdir, ignore_errors=True)
    return result


def run_retrieval(scales: list[int], backend: str) -> None:
    settings = Settings()
    questions = load_questions("all", GOLD_FILE)
    base = build_base_chunks(settings)
    print(f"基础语料 {len(base)} 块；backend={backend}；题目 {len(questions)} 条")
    results = []
    for scale in scales:
        result = bench_scale(base, scale, backend, questions)
        results.append(result)
        print(
            f"{result['chunks']:6d} 块 冷启动 {result['cold_first_query_ms']:9.1f} ms "
            f"p50 {result['latency_p50_ms']:8.1f} ms p95 {result['latency_p95_ms']:8.1f} ms "
            f"RSS +{result['rss_delta_mb']:.0f} MB"
        )
        del result

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULT_DIR / f"bench-retrieval-{backend}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {out}")


def main() -> int:
    parser = argparse.ArgumentParser(description="检索层压测")
    parser.add_argument("--scales", default="1,6,24", help="分块复制倍数，逗号分隔")
    parser.add_argument("--backend", default="hash", choices=["hash", "bge"])
    args = parser.parse_args()
    scales = [int(value) for value in args.scales.split(",") if value.strip()]
    run_retrieval(scales, args.backend)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
