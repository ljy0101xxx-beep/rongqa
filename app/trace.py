"""JSONL 追踪：一行一次查询，供评测脚本直接消费。"""

import json
from datetime import datetime, timezone
from pathlib import Path


def log_query(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **record}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
