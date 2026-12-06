import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.clips import router as clips_router
from app.api.comp import router as comp_router
from app.api.health import router as health_router
from app.api.profile import router as profile_router
from app.config import get_settings
from app.logging_config import configure_logging
from app.services.clip_processor import process_clip
from app.services.clip_queue import ClipWorker
from app.services.supabase_client import SupabaseService

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    task: asyncio.Task | None = None
    if settings.clip_worker_enabled:
        try:
            worker = ClipWorker(SupabaseService(settings), process_clip)
            task = asyncio.create_task(worker.run_forever())
        except ValueError as exc:
            logger.warning("clip_queue_disabled: %s", exc)
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.environment)
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Video-Duration"],
    )

    app.include_router(health_router)
    app.include_router(clips_router)
    app.include_router(profile_router)
    app.include_router(comp_router)
    return app


app = create_app()
