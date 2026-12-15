from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from ..deps import get_current_user_id, get_db
from ..services import image_service

router = APIRouter(tags=["upload"])


@router.post("/api/upload")
async def upload_image(
    file: UploadFile = File(...),
    user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    data = await file.read()
    return image_service.process_upload(user_id, file.filename or "upload", data, db)
