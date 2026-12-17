from __future__ import annotations

import io
import math
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from ..config import settings
from ..errors import BizError
from ..models import MultiCropDraft, UploadedImage, WardrobeItem

# 目标机器为小内存单机，限制同时解码的原图数量。
_decoders = threading.BoundedSemaphore(2)
_ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
# 具名 BBox 归一化容忍的越界范围（MASTER_PLAN 3.3）
_BBOX_TOLERANCE = 0.005
# 裁切后最小宽高（像素）
_MIN_CROP_PX = 24
# 裁切柔性外扩边距比例（4%）
_CROP_MARGIN = 0.04


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


def _date_dir() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def uploads_root() -> Path:
    return _ensure_dir(Path(settings.uploads_dir))


def open_image_file(storage_path: str) -> Image.Image:
    path = uploads_root() / storage_path
    if not path.is_file():
        raise BizError("IMAGE_NOT_FOUND", "图片文件不存在", status_code=404)
    with Image.open(path) as raw:
        return raw.convert("RGB")


def process_upload(user_id: int, filename: str, data: bytes, db: Session) -> dict:
    if not settings.demo_mode and db.query(UploadedImage).filter_by(user_id=user_id).count() >= settings.max_user_images:
        raise BizError("STORAGE_LIMIT", "已达到内测图片上限", 429)
    if len(data) > settings.max_image_bytes:
        raise BizError("IMAGE_TOO_LARGE", "单文件超过 10MB 上限", status_code=413)

    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = (probe.format or "").upper()
            if fmt not in _ALLOWED_FORMATS:
                raise BizError("INVALID_IMAGE", "仅支持 JPEG/PNG/WebP 图片", status_code=400)
            if probe.width * probe.height > settings.max_image_pixels:
                raise BizError("IMAGE_TOO_LARGE", "图片像素超过 2500 万上限", status_code=413)
    except BizError:
        raise
    except Exception:
        raise BizError("INVALID_IMAGE", "无法解析图片文件", status_code=400) from None

    try:
        with _decoders, Image.open(io.BytesIO(data)) as original:
            original.draft("RGB", (settings.max_image_side, settings.max_image_side))
            img = ImageOps.exif_transpose(original).convert("RGB")
            img.thumbnail((settings.max_image_side, settings.max_image_side))
            img.info.clear()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise BizError("INVALID_IMAGE", "图片损坏，请换一张") from None
    width, height = img.size

    image_id = _new_id("img")
    rel_dir = _date_dir()
    out_dir = _ensure_dir(uploads_root() / rel_dir)
    fname = f"{image_id}.jpg"
    img.save(out_dir / fname, "JPEG", quality=88)
    storage_path = f"{rel_dir}/{fname}"
    image_url = f"/uploads/{storage_path}"

    record = UploadedImage(
        image_id=image_id,
        user_id=user_id,
        storage_path=storage_path,
        image_url=image_url,
        width=width,
        height=height,
        file_size=(out_dir / fname).stat().st_size,
    )
    db.add(record)
    db.commit()
    return serialize_image(record)


def discard_upload(db: Session, user_id: int, image_id: str) -> None:
    record = db.query(UploadedImage).filter_by(user_id=user_id, image_id=image_id).one()
    path = uploads_root() / record.storage_path
    db.delete(record)
    db.commit()
    path.unlink(missing_ok=True)


def serialize_image(record: UploadedImage) -> dict:
    return {
        "image_id": record.image_id,
        "image_url": record.image_url,
        "width": record.width,
        "height": record.height,
        "file_size": record.file_size,
    }


def normalize_bbox(raw: dict, coord_space: str, image_size: tuple[int, int]) -> tuple[int, int, int, int]:
    """具名 BBox → 统一像素 (left, top, right, bottom)。不支持/非法时抛 ValueError。"""
    if not isinstance(raw, dict):
        raise ValueError("INVALID_BBOX")
    keys = {"left", "top", "right", "bottom"}
    if not keys.issubset(raw.keys()):
        raise ValueError("INVALID_BBOX")

    vals = [raw["left"], raw["top"], raw["right"], raw["bottom"]]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        raise ValueError("INVALID_COORDINATE")
    if not all(math.isfinite(float(v)) for v in vals):
        raise ValueError("INVALID_COORDINATE")

    if coord_space in ("norm1000", "norm1"):
        scale = 1000.0 if coord_space == "norm1000" else 1.0
        left, top, right, bottom = (v / scale for v in vals)
    elif coord_space == "px":
        raise ValueError("UNKNOWN_PIXEL_FRAME")  # 像素基准需模型实际参考尺寸，禁止静默假设
    else:
        raise ValueError("UNKNOWN_SPACE")

    if not (
        -_BBOX_TOLERANCE <= left < right <= 1 + _BBOX_TOLERANCE
        and -_BBOX_TOLERANCE <= top < bottom <= 1 + _BBOX_TOLERANCE
    ):
        raise ValueError("INVALID_BBOX")

    left = max(0.0, left)
    top = max(0.0, top)
    right = min(1.0, right)
    bottom = min(1.0, bottom)

    w, h = image_size
    if w <= 0 or h <= 0:
        raise ValueError("INVALID_FRAME")
    if (right - left) * w < _MIN_CROP_PX or (bottom - top) * h < _MIN_CROP_PX:
        raise ValueError("BOX_TOO_SMALL")

    return (
        math.floor(left * w),
        math.floor(top * h),
        math.ceil(right * w),
        math.ceil(bottom * h),
    )


def _crop_box_with_margin(box: tuple[int, int, int, int], size: tuple[int, int]) -> tuple[int, int, int, int]:
    w, h = size
    left, top, right, bottom = box
    mw = max(1, int((right - left) * _CROP_MARGIN))
    mh = max(1, int((bottom - top) * _CROP_MARGIN))
    left = max(0, left - mw)
    top = max(0, top - mh)
    right = min(w, right + mw)
    bottom = min(h, bottom + mh)
    return (left, top, right, bottom)


def _save_crop(img: Image.Image, box: tuple[int, int, int, int], user_id: int, db: Session) -> tuple[str, str]:
    with img.crop(box) as crop:
        crop_id = _new_id("crop")
        day = _date_dir()
        out_dir = _ensure_dir(uploads_root() / "crops" / day)
        fname = f"{crop_id}.jpg"
        crop.save(out_dir / fname, "JPEG", quality=88)
        storage_path = f"crops/{day}/{fname}"
        image_url = f"/uploads/{storage_path}"

        record = UploadedImage(
            image_id=crop_id,
            user_id=user_id,
            storage_path=storage_path,
            image_url=image_url,
            width=crop.size[0],
            height=crop.size[1],
            file_size=(out_dir / fname).stat().st_size,
        )
        db.add(record)
        return crop_id, image_url


def create_multi_analysis(user_id: int, image_id: str, note: str, db: Session, agent) -> dict:
    source = db.query(UploadedImage).filter(
        UploadedImage.image_id == image_id, UploadedImage.user_id == user_id
    ).first()
    if not source:
        raise BizError("IMAGE_NOT_FOUND", "图片不存在", status_code=404)

    if not settings.demo_mode:
        used = db.query(UploadedImage).filter_by(user_id=user_id).count()
        if used + 1 > settings.max_user_images:
            raise BizError("STORAGE_LIMIT", "已达到内测图片上限", 429)

    size = (source.width, source.height)
    raw_items = agent.analyze_multi(db=db, user_id=user_id, image_id=image_id, size=size, note=note)
    analysis_id = _new_id("an")

    drafts: list[dict] = []
    warnings: list[str] = []

    if not settings.demo_mode:
        used = db.query(UploadedImage).filter_by(user_id=user_id).count()
        if used + max(1, len(raw_items)) > settings.max_user_images:
            raise BizError("STORAGE_LIMIT", "已达到内测图片上限", 429)

    with open_image_file(source.storage_path) as img:

        for item in raw_items:
            bbox = item.get("bbox")
            try:
                box = normalize_bbox(bbox, item.get("coord_space", "norm1000"), size)
                final_box = _crop_box_with_margin(box, size)
                if final_box[2] - final_box[0] < _MIN_CROP_PX or final_box[3] - final_box[1] < _MIN_CROP_PX:
                    raise ValueError("BOX_TOO_SMALL")
                crop_id, crop_url = _save_crop(img, final_box, user_id, db)
            except (ValueError, KeyError, TypeError):
                warnings.append(f"已丢弃无效检测框：{item.get('name', '未命名')}")
                continue

            norm = [
                round(final_box[0] / size[0], 4),
                round(final_box[1] / size[1], 4),
                round(final_box[2] / size[0], 4),
                round(final_box[3] / size[1], 4),
            ]
            draft_id = _new_id("draft")
            draft_item = {
                "name": item.get("name", "未命名单品"),
                "category": item.get("category", "top"),
                "color": item.get("color", ""),
                "seasons": item.get("seasons", []),
                "tags": item.get("tags", []),
            }
            db.add(
                MultiCropDraft(
                    draft_id=draft_id,
                    analysis_id=analysis_id,
                    user_id=user_id,
                    source_image_id=image_id,
                    crop_image_id=crop_id,
                    crop_image_url=crop_url,
                    bbox_norm_json=norm,
                    draft_item_json=draft_item,
                )
            )
            drafts.append(
                {
                    "draft_id": draft_id,
                    "name": draft_item["name"],
                    "category": draft_item["category"],
                    "color": draft_item["color"],
                    "seasons": draft_item["seasons"],
                    "tags": draft_item["tags"],
                    "bbox_norm": norm,
                    "crop_image_url": crop_url,
                    "needs_review": bool(item.get("occluded", False)),
                    "warnings": [],
                }
            )

        if not drafts:
            # 全部无效 → 优雅回退为整图草稿
            full_box = (0, 0, size[0], size[1])
            crop_id, crop_url = _save_crop(img, full_box, user_id, db)
            draft_id = _new_id("draft")
            db.add(
                MultiCropDraft(
                    draft_id=draft_id,
                    analysis_id=analysis_id,
                    user_id=user_id,
                    source_image_id=image_id,
                    crop_image_id=crop_id,
                    crop_image_url=crop_url,
                    bbox_norm_json=[0.0, 0.0, 1.0, 1.0],
                    draft_item_json={"name": "整图单品", "category": "top", "color": "", "seasons": [], "tags": []},
                )
            )
            drafts.append(
                {
                    "draft_id": draft_id,
                    "name": "整图单品",
                    "category": "top",
                    "color": "",
                    "seasons": [],
                    "tags": [],
                    "bbox_norm": [0.0, 0.0, 1.0, 1.0],
                    "crop_image_url": crop_url,
                    "needs_review": False,
                    "warnings": [],
                }
            )
            warnings.append("未能自动拆分多件边界，已保留整图供确认")

    db.commit()
    return {
        "analysis_id": analysis_id,
        "source_image_id": image_id,
        "source_width": size[0],
        "source_height": size[1],
        "items": drafts,
        "warnings": warnings,
    }


def confirm_multi_drafts(
    user_id: int,
    draft_ids: list[str],
    db: Session,
    overrides: dict | None = None,
) -> dict:
    created: list[int] = []
    override_map = overrides or {}
    for draft_id in draft_ids:
        draft = db.query(MultiCropDraft).filter(
            MultiCropDraft.draft_id == draft_id, MultiCropDraft.user_id == user_id
        ).first()
        if not draft:
            raise BizError("DRAFT_NOT_FOUND", f"草稿 {draft_id} 不存在", status_code=404)
        if draft.consumed_at is not None:
            raise BizError(
                "DRAFT_ALREADY_CONSUMED",
                f"草稿 {draft_id} 已确认入库，不可重复",
                status_code=409,
            )

        meta = draft.draft_item_json or {}
        ov = override_map.get(draft_id)
        ov_data = ov.model_dump(exclude_unset=True) if ov is not None else {}
        item = WardrobeItem(
            user_id=user_id,
            name=ov_data.get("name") or meta.get("name", "未命名单品"),
            image_id=draft.crop_image_id,
            image_url=draft.crop_image_url,
            category=ov_data.get("category") or meta.get("category", "top"),
            color=ov_data["color"] if "color" in ov_data and ov_data["color"] is not None else meta.get("color", ""),
            seasons_json=ov_data["seasons"] if "seasons" in ov_data and ov_data["seasons"] is not None else meta.get("seasons", []),
            tags_json=ov_data["tags"] if "tags" in ov_data and ov_data["tags"] is not None else meta.get("tags", []),
            care_note=ov_data.get("care_note") or "",
            status=ov_data.get("status") or "active",
            paid_price_fen=ov_data.get("paid_price_fen"),
            return_deadline=ov_data.get("return_deadline"),
        )
        db.add(item)
        db.flush()
        draft.consumed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        created.append(item.id)
    db.commit()
    return {"created_item_ids": created, "consumed_draft_ids": draft_ids}
