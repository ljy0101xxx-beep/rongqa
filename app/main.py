from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.config import get_settings
from app.index.store import ChunkStore
from app.seed import seed_if_empty

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.ensure_dirs()
    if settings.seed_corpus_dir:
        store = ChunkStore(settings.resolve(settings.index_file))
        added = seed_if_empty(store, settings)
        if added:
            print(f"[seed] 索引为空，已从 {settings.seed_corpus_dir} 灌入 {added} 份政策")
    yield


settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    description="成都人才 / 社保 / 公积金政策问答：结构分块 + 混合检索 + 引用溯源 + 三层拒答",
    version=settings.app_version,
    lifespan=lifespan,
)
app.include_router(router)
app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/ui/")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=True)
