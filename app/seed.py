"""首次启动时把镜像内置语料灌入空索引（SEED_CORPUS_DIR 开启，用于公网部署）。"""

import hashlib
import json
from pathlib import Path

from app.config import Settings
from app.index.store import ChunkStore
from app.ingest.chunk import build_chunks
from app.ingest.parse import SUPPORTED_SUFFIXES, parse_document

METADATA_FIELDS = [
    "title",
    "source_url",
    "doc_number",
    "issuing_agency",
    "effective_date",
    "publish_date",
]


def seed_if_empty(store: ChunkStore, settings: Settings) -> int:
    """索引为空且配置了 SEED_CORPUS_DIR 时，按 manifest 灌入内置政策语料；返回入库篇数。

    有 manifest.json 时按其 filename 逐条入库（与 eval/ingest_official.py 同口径，
    跳过 collect=False 的排除项）；没有时退化为整目录扫描。正文 hash 重复自动跳过。
    """
    if not settings.seed_corpus_dir or store.chunk_count() > 0:
        return 0
    seed_dir = settings.resolve(Path(settings.seed_corpus_dir))
    if not seed_dir.is_dir():
        return 0

    manifest_path = seed_dir / "manifest.json"
    if manifest_path.is_file():
        sources = [
            source
            for source in json.loads(manifest_path.read_text(encoding="utf-8"))
            if source.get("collect", True)
        ]
    else:
        sources = [
            {"filename": path.name}
            for path in sorted(seed_dir.iterdir())
            if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
        ]

    added = 0
    for source in sources:
        path = seed_dir / source["filename"]
        if not path.is_file():
            continue
        try:
            parsed = parse_document(path.read_bytes(), path.name)
        except Exception:
            continue
        if not parsed.blocks:
            continue
        meta = {key: source.get(key, "") or "" for key in METADATA_FIELDS}
        meta["title"] = meta["title"] or parsed.title or path.stem
        meta["content_hash"] = hashlib.sha256(
            "\n".join(block.text for block in parsed.blocks).encode("utf-8")
        ).hexdigest()
        if store.find_by_content_hash(meta["content_hash"]):
            continue
        doc_id = store.new_doc_id()
        chunks = build_chunks(parsed, doc_id, meta, settings)
        if chunks:
            store.add_document(chunks)
            added += 1
    return added
