"""通过 /upload 单文件接口入库官方原文，保留完整元数据与逐文件回执。"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

EVAL_DIR = Path(__file__).resolve().parent
OFFICIAL_DIR = EVAL_DIR / "official"
MANIFEST = OFFICIAL_DIR / "manifest.json"
RAW_DIR = OFFICIAL_DIR / "raw"
FAILURE_FIELDS = ["stage", "id", "title", "source_url", "reason"]
METADATA_FIELDS = [
    "title",
    "source_url",
    "doc_number",
    "issuing_agency",
    "effective_date",
    "publish_date",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="入库成都官方公开政策")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--only", default="", help="只上传指定来源 ID，逗号分隔")
    args = parser.parse_args()

    wanted = {item.strip() for item in args.only.split(",") if item.strip()}
    sources = [
        source
        for source in json.loads(MANIFEST.read_text(encoding="utf-8"))
        if source.get("collect", True) and (not wanted or source["id"] in wanted)
    ]
    succeeded: list[dict] = []
    duplicates: list[dict] = []
    failed: list[dict] = []

    with httpx.Client(timeout=90.0, trust_env=False) as client:
        for source in sources:
            path = RAW_DIR / source["filename"]
            base = {
                "id": source["id"],
                "title": source["title"],
                "source_url": source["source_url"],
            }
            if not path.exists():
                failed.append({**base, "reason": "原始文件不存在，先运行 collect_official.py"})
                continue
            try:
                with path.open("rb") as handle:
                    response = client.post(
                        f"{args.base_url.rstrip('/')}/upload",
                        files={"file": (path.name, handle, "application/octet-stream")},
                        data={key: source.get(key, "") for key in METADATA_FIELDS},
                    )
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                if response.status_code == 201:
                    succeeded.append({**base, "response": payload})
                    print(f"OK {source['id']} doc_id={payload['doc_id']} chunks={payload['chunks']}")
                elif response.status_code == 409:
                    duplicates.append({**base, "response": payload})
                    print(f"DUP {source['id']} {payload.get('detail', '')}")
                else:
                    reason = f"HTTP {response.status_code}: {payload.get('detail', response.text)}"
                    failed.append({**base, "reason": reason})
                    print(f"FAIL {source['id']} {reason}")
            except Exception as exc:
                failed.append({**base, "reason": str(exc)})
                print(f"FAIL {source['id']}: {exc}")

    failure_path = OFFICIAL_DIR / "failures.csv"
    with failure_path.open(encoding="utf-8-sig", newline="") as handle:
        existing = list(csv.DictReader(handle))
    rows = [row for row in existing if row["stage"] != "入库"]
    rows.extend({**item, "stage": "入库"} for item in failed)
    with failure_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FAILURE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    report = {
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "requested": len(sources),
        "succeeded": succeeded,
        "duplicates": duplicates,
        "failed": failed,
    }
    (OFFICIAL_DIR / "ingestion_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"成功 {len(succeeded)}，重复 {len(duplicates)}，失败 {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
