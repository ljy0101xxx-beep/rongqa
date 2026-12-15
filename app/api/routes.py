import hashlib
import json
import secrets
import time
from collections import deque
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse

from app.answer.generate import (
    check_evidence_coverage,
    check_retrieval_gate,
    generate_answer,
    parse_model_answer,
    stream_answer,
)
from app.answer.llm import LLMError
from app.answer.prompt import REFUSAL_TEXT
from app.answer.verify import verify_citations
from app.config import Settings, get_settings
from app.index.store import ChunkStore
from app.ingest.chunk import build_chunks
from app.ingest.parse import SUPPORTED_SUFFIXES, parse_document
from app.retrieve.service import MODES, RetrievalService
from app.schemas import (
    BatchUploadResponse,
    Citation,
    HealthResponse,
    LatencyMs,
    QueryRequest,
    QueryResponse,
    UploadFailure,
    UploadResponse,
    Usage,
)
from app.trace import log_query

router = APIRouter()

_store: ChunkStore | None = None
_service: RetrievalService | None = None

_rate_buckets: dict[str, deque[float]] = {}


def require_app_token(request: Request, settings: Settings = Depends(get_settings)) -> None:
    """配置 APP_TOKEN 后，上传接口必须携带 X-App-Token 头，防止公网匿名写入。"""
    if not settings.app_token:
        return
    provided = request.headers.get("x-app-token", "")
    if not secrets.compare_digest(provided.encode(), settings.app_token.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="缺少或错误的 X-App-Token 请求头"
        )


def rate_limit_query(request: Request, settings: Settings = Depends(get_settings)) -> None:
    """按 IP 限流 /query（RATE_LIMIT_PER_MIN 次/分钟，0 不限），内存滑动窗口。"""
    if settings.rate_limit_per_min <= 0:
        return
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    bucket = _rate_buckets.setdefault(ip, deque())
    while bucket and now - bucket[0] > 60.0:
        bucket.popleft()
    if len(bucket) >= settings.rate_limit_per_min:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="请求过于频繁，请稍后再试"
        )
    bucket.append(now)


def get_store(settings: Settings = Depends(get_settings)) -> ChunkStore:
    global _store
    if _store is None:
        _store = ChunkStore(settings.resolve(settings.index_file))
    return _store


def get_service(
    settings: Settings = Depends(get_settings), store: ChunkStore = Depends(get_store)
) -> RetrievalService:
    global _service
    if _service is None:
        _service = RetrievalService(store, settings)
    return _service


@router.get("/health", response_model=HealthResponse, summary="健康检查")
def health(
    settings: Settings = Depends(get_settings),
    store: ChunkStore = Depends(get_store),
    service: RetrievalService = Depends(get_service),
) -> HealthResponse:
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=settings.app_version,
        env=settings.app_env,
        documents=store.document_count(),
        chunks=store.chunk_count(),
        dense_index=service.dense_name,
        sparse_index="bm25-jieba",
        reranker=service.reranker_name,
        modes=list(MODES),
        refuse_tau=settings.refuse_tau,
        refuse_tau_avg=settings.refuse_tau_avg,
        chunk_size=settings.chunk_size,
        chunk_overlap=settings.chunk_overlap,
        llm_configured=settings.llm_configured,
        supported_formats=sorted(SUPPORTED_SUFFIXES),
    )


def _ingest(
    raw: bytes,
    filename: str,
    fields: dict[str, str],
    settings: Settings,
    store: ChunkStore,
) -> UploadResponse:
    """单文件入库流程，/upload 与 /upload/batch 共用；失败一律抛 HTTPException。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"暂不支持的格式：{suffix or '无扩展名'}，当前支持 {sorted(SUPPORTED_SUFFIXES)}",
        )
    if not raw.strip():
        raise HTTPException(status_code=400, detail="文件内容为空")
    if len(raw) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件超过 {settings.max_upload_mb} MB 上限",
        )

    try:
        parsed = parse_document(raw, filename)
    except Exception as exc:  # 解析库报错统一转 422，避免把堆栈抛给调用方
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"解析失败：{exc}"
        ) from exc
    if not parsed.blocks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="解析后没有可用文本（扫描件需 OCR，本期未接入）",
        )

    meta = {
        "title": fields.get("title") or parsed.title or Path(filename).stem,
        "source_url": fields.get("source_url", ""),
        "doc_number": fields.get("doc_number", ""),
        "issuing_agency": fields.get("issuing_agency", ""),
        "effective_date": fields.get("effective_date", ""),
        "publish_date": fields.get("publish_date", ""),
        "content_hash": hashlib.sha256(
            "\n".join(block.text for block in parsed.blocks).encode("utf-8")
        ).hexdigest(),
    }
    existing = store.find_by_content_hash(meta["content_hash"])
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"正文内容重复，已入库（doc_id={existing}）",
        )

    doc_id = store.new_doc_id()
    chunks = build_chunks(parsed, doc_id, meta, settings)
    if not chunks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="未能切分出有效片段"
        )

    store.add_document(chunks)
    upload_dir = settings.resolve(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / f"{doc_id}{suffix}").write_bytes(raw)

    first = chunks[0]
    return UploadResponse(
        doc_id=doc_id,
        filename=filename,
        title=first["title"],
        source_type=parsed.source_type,
        chunks=len(chunks),
        characters=sum(len(chunk["text"]) for chunk in chunks),
        doc_number=first["doc_number"],
        effective_date=first["effective_date"],
        issuing_agency=first["issuing_agency"],
        source_url=first["source_url"],
    )


@router.post(
    "/upload",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_app_token)],
    summary="上传政策文档（PDF / HTML / TXT / MD）",
)
async def upload(
    file: UploadFile = File(...),
    title: str = Form(""),
    source_url: str = Form(""),
    doc_number: str = Form(""),
    issuing_agency: str = Form(""),
    effective_date: str = Form(""),
    publish_date: str = Form(""),
    settings: Settings = Depends(get_settings),
    store: ChunkStore = Depends(get_store),
) -> UploadResponse:
    fields = {
        "title": title,
        "source_url": source_url,
        "doc_number": doc_number,
        "issuing_agency": issuing_agency,
        "effective_date": effective_date,
        "publish_date": publish_date,
    }
    raw = await file.read()
    return _ingest(raw, Path(file.filename or "untitled").name, fields, settings, store)


@router.post(
    "/upload/batch",
    response_model=BatchUploadResponse,
    dependencies=[Depends(require_app_token)],
    summary="批量上传（逐文件回执，失败进清单）",
)
async def upload_batch(
    files: list[UploadFile] = File(..., description="可一次传多份文件"),
    settings: Settings = Depends(get_settings),
    store: ChunkStore = Depends(get_store),
) -> BatchUploadResponse:
    succeeded: list[UploadResponse] = []
    failed: list[UploadFailure] = []
    for file in files:
        filename = Path(file.filename or "untitled").name
        raw = await file.read()
        try:
            succeeded.append(_ingest(raw, filename, {}, settings, store))
        except HTTPException as exc:
            failed.append(UploadFailure(filename=filename, reason=str(exc.detail)))
    return BatchUploadResponse(succeeded=succeeded, failed=failed)


def _citations(hits) -> list[Citation]:
    return [
        Citation(
            id=hit.rank,
            chunk_id=hit.chunk["chunk_id"],
            doc_id=hit.chunk["doc_id"],
            title=hit.chunk["title"],
            section=hit.chunk["section"],
            page=hit.chunk["page"],
            doc_number=hit.chunk["doc_number"],
            effective_date=hit.chunk["effective_date"],
            source_url=hit.chunk["source_url"],
            char_start=hit.chunk["char_start"],
            char_end=hit.chunk["char_end"],
            score=hit.score,
            text=hit.chunk["text"],
        )
        for hit in hits
    ]


def _usage(question: str, hits, answer: str, api_usage: dict | None = None) -> Usage:
    if api_usage and "prompt_tokens" in api_usage and "completion_tokens" in api_usage:
        return Usage(
            prompt_tokens=int(api_usage["prompt_tokens"]),
            completion_tokens=int(api_usage["completion_tokens"]),
            estimated=False,
        )
    prompt_chars = sum(len(hit.chunk["text"]) for hit in hits) + len(question)
    return Usage(
        prompt_tokens=int(prompt_chars / 1.5),
        completion_tokens=int(len(answer) / 1.5),
        estimated=True,
    )


def _trace_record(
    payload: QueryRequest,
    hits,
    refused: bool,
    reason: str | None,
    latency: dict[str, int],
    usage: Usage,
    first_token_ms: int | None = None,
    error: str | None = None,
) -> dict:
    record = {
        "question": payload.question,
        "mode": payload.mode,
        "top_k": payload.top_k,
        "stream": payload.stream,
        "refused": refused,
        "refuse_reason": reason,
        "retrieved": [
            {
                "chunk_id": hit.chunk["chunk_id"],
                "doc_id": hit.chunk["doc_id"],
                "score": hit.score,
                "evidence": hit.evidence,
                "coverage": hit.coverage,
                "dense": hit.dense_score,
                "bm25": hit.bm25_score,
            }
            for hit in hits
        ],
        "latency_ms": latency,
        "usage": usage.model_dump(),
    }
    if first_token_ms is not None:
        record["first_token_ms"] = first_token_ms
    if error:
        record["error"] = error
    return record


def _decide(payload: QueryRequest, settings: Settings, service: RetrievalService):
    """检索 + 三层拒答判定，返回检索结果、答案、引用、拒答原因和模型用量。"""
    hits, timings = service.search(payload.question, payload.mode, payload.top_k)
    reason = check_retrieval_gate(hits, settings)
    if not reason and not settings.llm_configured:
        reason = check_evidence_coverage(hits, settings)
    if reason:
        return hits, timings, REFUSAL_TEXT, [], reason, None

    result = generate_answer(payload.question, hits, settings)
    if not result.answerable:
        return (
            hits,
            timings,
            REFUSAL_TEXT,
            [],
            "L2: 模型判断资料不足以回答",
            result.usage,
        )

    citations = _citations(hits)
    reason = verify_citations(result.text, len(citations))
    if reason:
        return hits, timings, REFUSAL_TEXT, [], reason, result.usage
    return hits, timings, result.text, citations, None, result.usage


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _token_pieces(answer: str) -> list[str]:
    """按行切分，行太长再按 40 字切，避免单个 SSE 事件过大。"""
    pieces: list[str] = []
    for line in answer.splitlines(keepends=True):
        while len(line) > 40:
            pieces.append(line[:40])
            line = line[40:]
        if line:
            pieces.append(line)
    return pieces


def _stream_refusal(
    payload: QueryRequest,
    settings: Settings,
    hits,
    timings: dict[str, int],
    started: float,
    reason: str,
    api_usage: dict | None = None,
    discard_tokens: bool = False,
):
    usage = _usage(payload.question, hits, REFUSAL_TEXT, api_usage)
    first_token_ms = int((time.perf_counter() - started) * 1000)
    latency = {
        "retrieve": timings["retrieve"],
        "rerank": timings["rerank"],
        "generate": 0,
        "total": first_token_ms,
    }
    yield _sse(
        "refusal",
        {
            "answer": REFUSAL_TEXT,
            "refuse_reason": reason,
            "discard_tokens": discard_tokens,
        },
    )
    yield _sse(
        "done",
        {
            "refused": True,
            "refuse_reason": reason,
            "citations": [],
            "latency_ms": latency,
            "usage": usage.model_dump(),
            "first_token_ms": first_token_ms,
        },
    )
    log_query(
        settings.resolve(settings.trace_file),
        _trace_record(payload, hits, True, reason, latency, usage, first_token_ms),
    )


def _stream_events(payload: QueryRequest, settings: Settings, service: RetrievalService):
    started = time.perf_counter()
    hits, timings = service.search(payload.question, payload.mode, payload.top_k)
    retrieval_end_ms = int((time.perf_counter() - started) * 1000)
    reason = check_retrieval_gate(hits, settings)
    if not reason and not settings.llm_configured:
        reason = check_evidence_coverage(hits, settings)
    if reason:
        yield from _stream_refusal(payload, settings, hits, timings, started, reason)
        return

    citations = _citations(hits)
    first_token_ms: int | None = None
    api_usage: dict | None = None

    def token_events(text: str):
        nonlocal first_token_ms
        for piece in _token_pieces(text):
            if first_token_ms is None:
                first_token_ms = int((time.perf_counter() - started) * 1000)
            yield _sse("token", {"text": piece})

    if settings.llm_configured:
        buffered = ""
        answer_parts: list[str] = []
        normal_answer_started = False
        try:
            for chunk in stream_answer(payload.question, hits, settings):
                if chunk.usage:
                    api_usage = chunk.usage
                if not chunk.text:
                    continue
                if normal_answer_started:
                    text = chunk.text
                else:
                    buffered += chunk.text
                    if not buffered.strip():
                        continue
                    if buffered.lstrip().startswith("{"):
                        # 模型拒答是 JSON，先完整收下，避免把协议内容当成答案吐出。
                        continue
                    normal_answer_started = True
                    text = buffered
                    buffered = ""
                answer_parts.append(text)
                yield from token_events(text)

            if not normal_answer_started:
                result = parse_model_answer(buffered, api_usage)
                api_usage = result.usage or api_usage
                if not result.answerable:
                    yield from _stream_refusal(
                        payload,
                        settings,
                        hits,
                        timings,
                        started,
                        "L2: 模型判断资料不足以回答",
                        api_usage,
                    )
                    return
                answer = result.text
                yield from token_events(answer)
            else:
                answer = "".join(answer_parts)
        except LLMError as exc:
            message = f"生成服务调用失败：{exc}"
            usage = _usage(payload.question, hits, "", api_usage)
            latency = {
                "retrieve": timings["retrieve"],
                "rerank": timings["rerank"],
                "generate": int((time.perf_counter() - started) * 1000) - retrieval_end_ms,
                "total": int((time.perf_counter() - started) * 1000),
            }
            yield _sse("error", {"message": message})
            yield _sse(
                "done",
                {
                    "refused": False,
                    "refuse_reason": None,
                    "error": message,
                    "citations": [],
                    "latency_ms": latency,
                    "usage": usage.model_dump(),
                    "first_token_ms": first_token_ms,
                },
            )
            log_query(
                settings.resolve(settings.trace_file),
                _trace_record(
                    payload, hits, False, None, latency, usage, first_token_ms, message
                ),
            )
            return
    else:
        answer = generate_answer(payload.question, hits, settings).text
        yield from token_events(answer)

    reason = verify_citations(answer, len(citations))
    if reason:
        yield from _stream_refusal(
            payload,
            settings,
            hits,
            timings,
            started,
            reason,
            api_usage,
            discard_tokens=first_token_ms is not None,
        )
        return

    yield _sse("citations", {"citations": [item.model_dump() for item in citations]})
    usage = _usage(payload.question, hits, answer, api_usage)
    latency = {
        "retrieve": timings["retrieve"],
        "rerank": timings["rerank"],
        "generate": (first_token_ms - retrieval_end_ms) if first_token_ms else 0,
        "total": int((time.perf_counter() - started) * 1000),
    }
    yield _sse(
        "done",
        {
            "refused": False,
            "refuse_reason": None,
            "citations": [item.model_dump() for item in citations],
            "latency_ms": latency,
            "usage": usage.model_dump(),
            "first_token_ms": first_token_ms,
        },
    )
    log_query(
        settings.resolve(settings.trace_file),
        _trace_record(payload, hits, False, None, latency, usage, first_token_ms),
    )


@router.post(
    "/query",
    response_model=QueryResponse,
    dependencies=[Depends(rate_limit_query)],
    summary="政策问答（三层拒答 + 引用溯源）",
)
def query(
    payload: QueryRequest,
    settings: Settings = Depends(get_settings),
    service: RetrievalService = Depends(get_service),
):
    if payload.stream:
        return StreamingResponse(
            _stream_events(payload, settings, service),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    started = time.perf_counter()
    try:
        hits, timings, answer, citations, reason, api_usage = _decide(
            payload, settings, service
        )
    except LLMError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"生成服务调用失败：{exc}",
        ) from exc
    refused = reason is not None
    generate_ms = int((time.perf_counter() - started) * 1000) - timings["retrieve"] - timings["rerank"]
    latency = LatencyMs(
        retrieve=timings["retrieve"],
        rerank=timings["rerank"],
        generate=max(0, generate_ms),
        total=int((time.perf_counter() - started) * 1000),
    )
    usage = _usage(payload.question, hits, answer, api_usage)

    log_query(
        settings.resolve(settings.trace_file),
        _trace_record(payload, hits, refused, reason, latency.model_dump(), usage),
    )
    return QueryResponse(
        question=payload.question,
        mode=payload.mode,
        answer=answer,
        citations=[] if refused else citations,
        refused=refused,
        refuse_reason=reason,
        latency_ms=latency,
        usage=usage,
    )
