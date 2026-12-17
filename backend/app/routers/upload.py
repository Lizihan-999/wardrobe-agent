from pathlib import Path

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import get_current_user_id, get_db
from ..errors import BizError
from ..models import UploadedImage
from ..services import image_service

router = APIRouter(tags=["upload"])


@router.get("/uploads/{path:path}")
def media(path: str, user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    row = db.query(UploadedImage).filter_by(user_id=user_id, storage_path=path).first()
    root = Path(settings.uploads_dir).resolve()
    file = (root / path).resolve() if row else None
    if not file or not file.is_relative_to(root) or not file.is_file():
        raise BizError("IMAGE_NOT_FOUND", "图片不存在", 404)
    return FileResponse(file, media_type="image/jpeg")


@router.post("/api/upload")
def upload_image(file: UploadFile = File(...), user_id: int = Depends(get_current_user_id),
                 db: Session = Depends(get_db)):
    data = file.file.read(settings.max_image_bytes + 1)
    return image_service.process_upload(user_id, file.filename or "upload", data, db)
