"""片段存储：JSON 落盘，索引在内存里按 revision 惰性重建。"""

import json
import threading
import uuid
from pathlib import Path


class ChunkStore:
    def __init__(self, index_file: Path) -> None:
        self._path = index_file
        self._lock = threading.RLock()
        self._chunks: list[dict] = []
        self._revision = 0
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        raw = json.loads(self._path.read_text(encoding="utf-8") or "[]")
        self._chunks = raw

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(self._chunks, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def add_document(self, chunks: list[dict]) -> None:
        with self._lock:
            self._chunks.extend(chunks)
            self._save()
            self._revision += 1

    def document_count(self) -> int:
        return len({chunk["doc_id"] for chunk in self._chunks})
    def find_by_content_hash(self, content_hash: str) -> str | None:
        for chunk in self._chunks:
            if chunk.get("content_hash") == content_hash:
                return chunk["doc_id"]
        return None

    def chunk_count(self) -> int:
        return len(self._chunks)

    def documents(self) -> list[dict]:
        summary: dict[str, dict] = {}
        for chunk in self._chunks:
            entry = summary.get(chunk["doc_id"])
            if entry is None:
                entry = {
                    "doc_id": chunk["doc_id"],
                    "title": chunk.get("title", ""),
                    "doc_number": chunk.get("doc_number", ""),
                    "effective_date": chunk.get("effective_date", ""),
                    "source_url": chunk.get("source_url", ""),
                    "source_type": chunk.get("source_type", ""),
                    "chunks": 0,
                }
                summary[chunk["doc_id"]] = entry
            entry["chunks"] += 1
        return list(summary.values())

    @property
    def chunks(self) -> list[dict]:
        return self._chunks

    @property
    def revision(self) -> int:
        return self._revision

    @staticmethod
    def new_doc_id() -> str:
        return uuid.uuid4().hex[:12]
