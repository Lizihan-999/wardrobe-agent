from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .config import settings
from .database import SessionLocal, init_db
from .errors import install_error_handlers
from .models import WardrobeItem
from .seed import seed_demo_data
from .routers import consult, health, profile, upload, wardrobe


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if settings.seed_demo_data:
        db = SessionLocal()
        try:
            if db.query(WardrobeItem).count() == 0:
                seed_demo_data(db)
        finally:
            db.close()
    yield


app = FastAPI(title="买前拔草 & 防吃灰买手 Agent", version="2.0", lifespan=lifespan)
install_error_handlers(app)

_uploads = Path(settings.uploads_dir)
_uploads.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(_uploads)), name="uploads")

app.include_router(health.router)
app.include_router(upload.router)
app.include_router(profile.router)
app.include_router(wardrobe.router)
app.include_router(consult.router)
