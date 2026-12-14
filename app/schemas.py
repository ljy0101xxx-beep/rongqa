from typing import Literal

from pydantic import BaseModel, Field

Mode = Literal["vector", "hybrid", "hybrid_rerank"]


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    env: str
    documents: int
    chunks: int
    dense_index: str
    sparse_index: str
    reranker: str
    modes: list[str]
    refuse_tau: float
    refuse_tau_avg: float
    chunk_size: int
    chunk_overlap: int
    llm_configured: bool
    supported_formats: list[str]


class UploadResponse(BaseModel):
    doc_id: str
    filename: str
    title: str
    source_type: str
    chunks: int
    characters: int
    doc_number: str
    effective_date: str
    issuing_agency: str
    source_url: str


class UploadFailure(BaseModel):
    filename: str
    reason: str


class BatchUploadResponse(BaseModel):
    succeeded: list[UploadResponse]
    failed: list[UploadFailure]


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500, description="用户问题")
    mode: Mode = Field(default="hybrid_rerank", description="vector | hybrid | hybrid_rerank")
    top_k: int = Field(default=5, ge=1, le=20, description="返回片段数")
    stream: bool = Field(default=False, description="SSE 流式输出")


class Citation(BaseModel):
    id: int
    chunk_id: str
    doc_id: str
    title: str
    section: str
    page: int
    doc_number: str
    effective_date: str
    source_url: str
    char_start: int
    char_end: int
    score: float
    text: str


class LatencyMs(BaseModel):
    retrieve: int
    rerank: int
    generate: int
    total: int


class Usage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    estimated: bool = True


class QueryResponse(BaseModel):
    question: str
    mode: str
    answer: str
    citations: list[Citation]
    refused: bool
    refuse_reason: str | None = None
    latency_ms: LatencyMs
    usage: Usage
