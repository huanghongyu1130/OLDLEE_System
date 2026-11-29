"""即時更新：資料庫有資料寫入就換一個版本號；頁面每幾秒問一次，版本變了就換上最新的數字（app.js liveRefresh）。

只看這個程式自己寫入的資料（系統只跑一個 uvicorn 行程），操作紀錄、AI 呼叫紀錄、設定、照片這類
不影響畫面數字的寫入不算，免得每次有人登入大家的畫面都跟著重抓。
"""
import time

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.models import AppSetting, AuditLog, LlmCall, Photo

_IGNORE = (AppSetting, AuditLog, LlmCall, Photo)
_BOOT = int(time.time())  # 服務重開後版本號一定不同，畫面會重抓一次
_count = 0


def version() -> str:
    return f"{_BOOT}-{_count}"


@event.listens_for(Session, "after_flush")
def _after_flush(session, _ctx):
    if any(not isinstance(o, _IGNORE) for o in (*session.new, *session.dirty, *session.deleted)):
        session.info["live_changed"] = True


@event.listens_for(Session, "after_commit")
def _after_commit(session):
    global _count
    if session.info.pop("live_changed", False):
        _count += 1


@event.listens_for(Session, "after_rollback")
def _after_rollback(session):
    session.info.pop("live_changed", None)
