"""并发回归：索引重建期间同时检索，不能读到半成品索引（曾触发 BM25 IndexError）。"""

import threading
from concurrent.futures import ThreadPoolExecutor

from app.config import Settings
from app.index.store import ChunkStore
from app.retrieve.service import RetrievalService


def _chunk(index: int) -> dict:
    return {
        "chunk_id": f"c-{index:04d}",
        "doc_id": f"d-{index:04d}",
        "title": "测试政策",
        "doc_number": "",
        "issuing_agency": "",
        "effective_date": "",
        "publish_date": "",
        "source_url": "https://example.local/policy",
        "content_hash": f"hash-{index}",
        "source_type": "text",
        "section": "",
        "page": 0,
        "char_start": 0,
        "char_end": 10,
        "is_table": False,
        "text": "高校毕业生创业补贴标准为20000元，需连续经营满36个月。",
    }


def test_search_survives_concurrent_index_rebuild(tmp_path):
    store = ChunkStore(tmp_path / "chunks.json")
    store.add_document([_chunk(0)])
    service = RetrievalService(store, Settings())

    errors: list[BaseException] = []
    stop = threading.Event()

    def searcher() -> None:
        while not stop.is_set():
            try:
                service.search("高校毕业生创业补贴多少钱", "hybrid_rerank", 5)
            except BaseException as exc:  # noqa: BLE001 - 记录后统一断言
                errors.append(exc)
                return

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(searcher) for _ in range(6)]
        for index in range(1, 40):
            store.add_document([_chunk(index)])
        stop.set()
        for future in futures:
            future.result()

    assert not errors, errors[:1]
