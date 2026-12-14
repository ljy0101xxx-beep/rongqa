"""下载来源清单中的公开政策原文，并输出采集报告与失败清单。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT))

from app.ingest.parse import parse_document  # noqa: E402

OFFICIAL_DIR = EVAL_DIR / "official"
MANIFEST = OFFICIAL_DIR / "manifest.json"
RAW_DIR = OFFICIAL_DIR / "raw"
FAILURE_FIELDS = ["stage", "id", "title", "source_url", "reason"]


def write_failures(rows: list[dict]) -> None:
    with (OFFICIAL_DIR / "failures.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=FAILURE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="采集成都官方公开政策")
    parser.add_argument("--refresh", action="store_true", help="已存在原文也重新下载")
    args = parser.parse_args()

    sources = json.loads(MANIFEST.read_text(encoding="utf-8"))
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    collected: list[dict] = []
    failures: list[dict] = []
    started = datetime.now(timezone.utc).isoformat()

    with httpx.Client(
        follow_redirects=True,
        trust_env=False,
        timeout=httpx.Timeout(60.0, connect=20.0),
        headers={"User-Agent": "RongQA-public-policy-collector/0.2 (research demo)"},
    ) as client:
        for source in sources:
            base = {
                "id": source["id"],
                "title": source["title"],
                "source_url": source["source_url"],
            }
            if not source.get("collect", True):
                failures.append(
                    {**base, "stage": "筛选", "reason": source["exclude_reason"]}
                )
                continue
            if source.get("capture_note"):
                failures.append(
                    {**base, "stage": "原文解析降级", "reason": source["capture_note"]}
                )

            path = RAW_DIR / source["filename"]
            try:
                if path.suffix.lower() == ".txt" and not path.exists():
                    raise ValueError("官方正文快照缺失，请按 source_url 重新保存")
                if path.suffix.lower() != ".txt" and (args.refresh or not path.exists()):
                    response = client.get(source["download_url"])
                    response.raise_for_status()
                    raw = response.content
                    if not raw.strip():
                        raise ValueError("下载内容为空")
                    if path.suffix.lower() == ".pdf" and not raw.startswith(b"%PDF"):
                        raise ValueError("附件响应不是 PDF 文件")
                    path.write_bytes(raw)
                else:
                    raw = path.read_bytes()

                parsed = parse_document(raw, path.name)
                text = "\n".join(block.text for block in parsed.blocks).strip()
                if len(text) < 100:
                    raise ValueError(f"正文提取过短，仅 {len(text)} 字")
                collected.append(
                    {
                        **source,
                        "bytes": len(raw),
                        "parsed_characters": len(text),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                        "capture_method": (
                            "official-text-snapshot"
                            if path.suffix.lower() == ".txt"
                            else "direct-download"
                        ),
                        "status": "collected",
                    }
                )
                print(f"OK {source['id']} {len(raw)} bytes / {len(text)} chars")
            except Exception as exc:
                failures.append({**base, "stage": "采集", "reason": str(exc)})
                print(f"FAIL {source['id']}: {exc}")

    write_failures(failures)
    report = {
        "started_at_utc": started,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "成都人才、社保（含医保）、公积金公开政策；不含个人信息，不绕过登录或验证码",
        "requested": sum(1 for source in sources if source.get("collect", True)),
        "collected": len(collected),
        "failed_or_excluded": len(failures),
        "by_direction": {
            direction: sum(1 for item in collected if item["direction"] == direction)
            for direction in ("人才", "社保", "公积金")
        },
        "documents": collected,
    }
    (OFFICIAL_DIR / "collection_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"采集 {len(collected)} 份；失败/排除 {len(failures)} 条；"
        f"报告：{OFFICIAL_DIR / 'collection_report.json'}"
    )
    return 1 if any(row["stage"] == "采集" for row in failures) else 0


if __name__ == "__main__":
    raise SystemExit(main())
