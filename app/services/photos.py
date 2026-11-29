import base64
import io
import uuid
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps

from app import config


def save_upload(data: bytes, original_name: str) -> str:
    """原檔永久保存，回傳相對 UPLOAD_DIR 的路徑。"""
    now = datetime.now()
    ext = Path(original_name).suffix.lower() or ".jpg"
    rel = Path(f"{now:%Y}/{now:%m}/{now:%Y%m%d%H%M%S}_{uuid.uuid4().hex[:8]}{ext}")
    full = config.UPLOAD_DIR / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(data)
    return rel.as_posix()


def full_path(rel: str) -> Path:
    return config.UPLOAD_DIR / rel


def to_data_url(rel: str, max_side: int | None = None) -> str:
    """縮圖成 JPEG 後轉 data URL，供 LLM 使用；最長邊預設取「設定」頁的值。"""
    from app.services.llm import get_settings
    max_side = max_side or get_settings()["image_max_side"]
    img = ImageOps.exif_transpose(Image.open(full_path(rel))).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
