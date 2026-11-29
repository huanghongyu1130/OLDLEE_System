"""後台監控：服務啟動時間、最近的錯誤、誰在線上（都只存在記憶體，重啟後清空），以及 AI 呼叫紀錄（寫進資料庫）。"""
import logging
import os
import time
import traceback
from collections import deque

from app.db import SessionLocal
from app.models import LlmCall

STARTED = time.time()
LAST_SEEN: dict[int, float] = {}  # user_id → 最後一次操作的時間
ERRORS: deque = deque(maxlen=100)
LOGIN_FAIL_LIMIT = 20               # 同一個 IP 一小時內最多記幾筆登入失敗（避免被灌爆操作紀錄）
_login_fails: dict[str, deque] = {}
_photo_cache: dict = {"at": 0.0, "files": 0, "bytes": 0}


def note_login_failure(ip: str) -> bool:
    """回傳這次要不要寫進操作紀錄。"""
    now = time.time()
    q = _login_fails.setdefault(ip, deque())
    while q and now - q[0] > 3600:
        q.popleft()
    q.append(now)
    return len(q) <= LOGIN_FAIL_LIMIT


def photo_stats(folder) -> tuple[int, int]:
    """上傳資料夾的檔案數與大小；掃資料夾很花時間，5 分鐘內重用上次的結果。"""
    if time.time() - _photo_cache["at"] < 300:
        return _photo_cache["files"], _photo_cache["bytes"]
    files = total = 0
    if folder.exists():
        for root, _dirs, names in os.walk(folder):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(root, n))
                    files += 1
                except OSError:
                    pass
    _photo_cache.update(at=time.time(), files=files, bytes=total)
    return files, total


class _ErrorHandler(logging.Handler):
    def emit(self, rec: logging.LogRecord) -> None:
        try:
            msg = rec.getMessage()
            if rec.exc_info and rec.exc_info[0]:
                msg += "：" + "".join(traceback.format_exception_only(*rec.exc_info[:2])).strip()
            ERRORS.appendleft({"at": rec.created, "level": rec.levelname, "src": rec.name, "msg": msg[:600]})
        except Exception:  # noqa: BLE001 — 記錄錯誤本身不能再出錯
            pass


_handler = _ErrorHandler(level=logging.WARNING)


def install() -> None:
    """uvicorn 的 logger 不往 root 傳，兩邊都掛（重複呼叫不會掛兩次）。"""
    for name in ("", "uvicorn"):
        lg = logging.getLogger(name)
        if _handler not in lg.handlers:
            lg.addHandler(_handler)


def seen(user_id: int) -> None:
    LAST_SEEN[user_id] = time.time()


def record_llm(purpose: str, ok: bool, ms: int, error: str = "") -> None:
    try:
        with SessionLocal() as db:
            db.add(LlmCall(purpose=purpose or "其他", ok=ok, ms=ms, error=error[:500]))
            db.commit()
    except Exception:  # noqa: BLE001 — 監控紀錄失敗不能影響辨識本身
        logging.getLogger(__name__).warning("AI 呼叫紀錄寫入失敗", exc_info=True)
