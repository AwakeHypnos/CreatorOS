"""FastAPI 进程入口。"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from creatoros.config import get_settings
from creatoros.infrastructure.database import init_database
from creatoros.presentation.api import router


@asynccontextmanager
async def lifespan(_: FastAPI):
    """在本地/演示启动时初始化数据库结构。"""

    init_database()
    yield


settings = get_settings()
app = FastAPI(
    title="CreatorOS API",
    version="0.1.0",
    description="可解释、可审核、可恢复的内容运营纵向 MVP",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Workspace-Id"],
)
app.include_router(router)


@app.get("/healthz")
def healthcheck() -> dict[str, str]:
    """返回不包含敏感信息的进程健康状态。"""

    return {"status": "ok"}
