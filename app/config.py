from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "蓉答 / RongQA"
    app_version: str = "0.2.0"
    app_env: str = "dev"
    host: str = "127.0.0.1"
    port: int = 8000

    data_dir: Path = BASE_DIR / "data"
    upload_dir: Path = BASE_DIR / "data" / "uploads"
    index_file: Path = BASE_DIR / "data" / "index" / "chunks.json"
    trace_file: Path = BASE_DIR / "logs" / "trace.jsonl"

    # 分块：策划书 4.3，500 字 / 80 重叠，条款边界优先
    chunk_size: int = 500
    chunk_overlap: int = 80
    min_chunk_chars: int = 200
    max_table_chars: int = 800

    # 检索：策划书 4.4 / 4.7
    dense_top_k: int = 20
    bm25_top_k: int = 20
    rrf_k: int = 60
    top_k: int = 5

    # 语义后端：hash/lexical 为无模型占位，bge 走真实模型（见 README「已知的占位点」）
    embed_backend: str = "hash"
    rerank_backend: str = "lexical"
    embed_model: str = "BAAI/bge-m3"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    model_dir: Path = BASE_DIR / "models"
    model_device: str = "cpu"

    # 拒答：策划书 4.5。已用 eval/official 真实语料 dev 集（20 题）重新标定
    refuse_tau: float = 0.25
    refuse_tau_avg: float = 0.15
    min_evidence_coverage: float = 0.35

    # 生成：留空则不调用外部模型，走检索直出的占位回答
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    # temperature 默认 0：dev 重复生成中 0.2 出现过误拒（D36），0 连续 3 次稳定，见 README「L2 拒答稳定性」
    llm_temperature: float = 0.0
    llm_max_tokens: int = 800

    max_upload_mb: int = 20

    # 公网部署：上传口令 / 查询限流 / 首启灌库（本地默认全关，行为不变）
    app_token: str = ""
    rate_limit_per_min: int = 0
    seed_corpus_dir: str = ""

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key)

    def resolve(self, path: Path) -> Path:
        return path if path.is_absolute() else BASE_DIR / path

    def ensure_dirs(self) -> None:
        self.resolve(self.upload_dir).mkdir(parents=True, exist_ok=True)
        self.resolve(self.index_file).parent.mkdir(parents=True, exist_ok=True)
        self.resolve(self.trace_file).parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
