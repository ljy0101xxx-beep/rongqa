"""HTTP 并发压测：真实起一个禁用 LLM 的服务实例，压 /query 的检索与响应链路。

用法：
  .\\.venv\\Scripts\\python.exe eval\\bench_api.py --concurrency 20 --requests 200

服务用临时索引（复制生产 chunks.json）、强制 LLM_API_KEY=""，不调用外部模型，
结束时销毁临时目录，不改 data/ 与 logs/。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT))

GOLD_FILE = EVAL_DIR / "official" / "goldenset.jsonl"
PROD_INDEX = ROOT / "data" / "index" / "chunks.json"
RESULT_DIR = EVAL_DIR / "results"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"


def load_questions() -> list[str]:
    questions: list[str] = []
    with GOLD_FILE.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if item.get("answerable"):
                questions.append(item["question"])
    return questions


def wait_ready(port: int, timeout: float = 60.0) -> None:
    import httpx

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = httpx.get(
                f"http://127.0.0.1:{port}/health", timeout=2.0, trust_env=False
            )
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("服务未在预期时间内就绪")


async def run_load(
    port: int, questions: list[str], concurrency: int, total: int, warmup: int = 10
) -> dict:
    import httpx

    semaphore = asyncio.Semaphore(concurrency)
    latencies: list[float] = []
    errors: list[str] = []
    refused = 0

    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", timeout=120.0, trust_env=False
    ) as client:
        # 预热：先让索引建完，再计延迟，避免把冷启动算进稳态耗时
        for index in range(warmup):
            await client.post(
                "/query",
                json={
                    "question": questions[index % len(questions)],
                    "mode": "hybrid_rerank",
                    "top_k": 5,
                },
            )

        async def one(index: int) -> None:
            nonlocal refused
            async with semaphore:
                payload = {
                    "question": questions[index % len(questions)],
                    "mode": "hybrid_rerank",
                    "top_k": 5,
                }
                started = time.perf_counter()
                try:
                    response = await client.post("/query", json=payload)
                    elapsed = (time.perf_counter() - started) * 1000
                    if response.status_code != 200:
                        errors.append(f"{response.status_code}: {response.text[:120]}")
                        return
                    latencies.append(elapsed)
                    if response.json().get("refused"):
                        refused += 1
                except httpx.HTTPError as exc:
                    errors.append(str(exc)[:120])

        started = time.perf_counter()
        await asyncio.gather(*(one(index) for index in range(total)))
        wall = time.perf_counter() - started

    latencies.sort()
    return {
        "concurrency": concurrency,
        "requests": total,
        "errors": len(errors),
        "error_samples": errors[:3],
        "refused": refused,
        "wall_seconds": round(wall, 2),
        "rps": round(total / wall, 1),
        "latency_p50_ms": round(statistics.median(latencies), 1) if latencies else 0,
        "latency_p95_ms": round(latencies[int(len(latencies) * 0.95) - 1], 1) if latencies else 0,
        "latency_p99_ms": round(latencies[int(len(latencies) * 0.99) - 1], 1) if latencies else 0,
        "latency_max_ms": round(latencies[-1], 1) if latencies else 0,
        "latency_mean_ms": round(statistics.mean(latencies), 1) if latencies else 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="HTTP 并发压测（不含 LLM）")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=10, help="预热请求数，不计入延迟")
    args = parser.parse_args()

    if not PROD_INDEX.exists():
        raise SystemExit(f"缺少生产索引：{PROD_INDEX}")
    workdir = Path(tempfile.mkdtemp(prefix="rongqa-bench-api-"))
    index_file = workdir / "chunks.json"
    shutil.copyfile(PROD_INDEX, index_file)
    questions = load_questions()

    env = {
        **os.environ,
        "INDEX_FILE": str(index_file),
        "UPLOAD_DIR": str(workdir / "uploads"),
        "TRACE_FILE": str(workdir / "logs" / "trace.jsonl"),
        "LLM_API_KEY": "",
    }
    server_log = workdir / "server.log"
    handle = server_log.open("wb")
    server = subprocess.Popen(
        [str(PYTHON), "-m", "uvicorn", "app.main:app", "--port", str(args.port), "--log-level", "warning"],
        cwd=str(ROOT),
        env=env,
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    try:
        try:
            wait_ready(args.port)
        except RuntimeError:
            handle.flush()
            print(server_log.read_text(encoding="utf-8", errors="ignore")[-2000:])
            raise
        import httpx

        health = httpx.get(
            f"http://127.0.0.1:{args.port}/health", timeout=5, trust_env=False
        ).json()
        print(f"服务就绪：{health['documents']} 篇 / {health['chunks']} 块，LLM 关闭")
        result = asyncio.run(
            run_load(args.port, questions, args.concurrency, args.requests, args.warmup)
        )
        result["chunks"] = health["chunks"]
        result["documents"] = health["documents"]
        result["llm_configured"] = health.get("llm_configured")
        if result["errors"]:
            handle.flush()
            print("--- server log tail ---")
            print(server_log.read_text(encoding="utf-8", errors="ignore")[-3000:])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        RESULT_DIR.mkdir(parents=True, exist_ok=True)
        out = RESULT_DIR / f"bench-api-{time.strftime('%Y%m%d-%H%M%S')}.json"
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"→ {out}")
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
