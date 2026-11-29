"""後台監控：系統健康、備份與 AI、使用者活動、營運數字。"""
import logging
import shutil
import time
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from app import config
from app.auth import current_user
from app.db import get_db
from app.models import AuditLog, LlmCall, Material, MaterialTxn, PackingOrder, StatusLog, User
from app.routes.core import TAIPEI, _backup_state, backup_alert
from app.services import gdrive, monitor
from app.web import render

router = APIRouter()
ONLINE_MINUTES = 10   # 這段時間內有操作就算在線上
STUCK_DAYS = 3        # 包裝單停在同一個狀態超過幾天要提醒


def _ago(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return "剛剛"
    if s < 3600:
        return f"{s // 60} 分鐘前"
    if s < 86400:
        return f"{s // 3600} 小時前"
    return f"{s // 86400} 天前"


def _span(seconds: float) -> str:
    d, rem = divmod(int(seconds), 86400)
    h, rem = divmod(rem, 3600)
    return f"{d} 天 {h} 小時" if d else f"{h} 小時 {rem // 60} 分" if h else f"{rem // 60} 分鐘"


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit in ("B", "KB") else f"{n:,.1f} {unit}"
        n /= 1024
    return ""


def _tw(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, TAIPEI).strftime("%m/%d %H:%M:%S")


def _health(db: Session) -> dict:
    t0 = time.perf_counter()
    try:
        db_size = db.scalar(text("select pg_database_size(current_database())"))
        db_ok, db_ms = True, (time.perf_counter() - t0) * 1000
    except Exception as e:  # noqa: BLE001
        db.rollback()
        db_size, db_ok, db_ms = 0, False, 0
        monitor.ERRORS.appendleft({"at": time.time(), "level": "ERROR", "src": "monitor", "msg": f"資料庫檢查失敗：{e}"[:600]})
    files, total = monitor.photo_stats(config.UPLOAD_DIR)
    du = shutil.disk_usage(config.UPLOAD_DIR if config.UPLOAD_DIR.exists() else ".")
    free_pct = du.free / du.total * 100
    return {"db_ok": db_ok, "db_ms": round(db_ms, 1), "db_size": _size(db_size or 0),
            "disk_free": _size(du.free), "disk_total": _size(du.total), "disk_pct": round(free_pct), "disk_low": free_pct < 10,
            "photos": files, "photos_size": _size(total), "uptime": _span(time.time() - monitor.STARTED),
            "started": _tw(monitor.STARTED)}


def _ai(db: Session) -> dict:
    since = func.now() - timedelta(days=7)
    rows = db.execute(select(LlmCall.purpose, func.count(), func.sum(case((LlmCall.ok, 0), else_=1)), func.avg(LlmCall.ms))
                      .where(LlmCall.created_at >= since).group_by(LlmCall.purpose).order_by(func.count().desc())).all()
    by = [{"purpose": p, "n": n, "fail": f or 0, "avg_s": (a or 0) / 1000} for p, n, f, a in rows]
    n = sum(r["n"] for r in by)
    fail = sum(r["fail"] for r in by)
    avg = sum(r["avg_s"] * r["n"] for r in by) / n if n else 0
    fails = db.scalars(select(LlmCall).where(LlmCall.ok.is_(False)).order_by(LlmCall.id.desc()).limit(8)).all()
    return {"n": n, "fail": fail, "fail_pct": round(fail / n * 100) if n else 0, "avg_s": avg, "by": by, "fails": fails}


def _users(db: Session) -> dict:
    now = time.time()
    today = func.date(func.now())
    week = func.now() - timedelta(days=7)
    acts = {uid: (t, w) for uid, t, w in db.execute(
        select(AuditLog.user_id, func.sum(case((func.date(AuditLog.created_at) == today, 1), else_=0)), func.count())
        .where(AuditLog.created_at >= week, AuditLog.user_id.isnot(None)).group_by(AuditLog.user_id)).all()}
    last_login = dict(db.execute(select(AuditLog.user_id, func.max(AuditLog.created_at))
                                 .where(AuditLog.action == "登入").group_by(AuditLog.user_id)).all())
    people = []
    for u in db.scalars(select(User).where(User.active.is_(True)).order_by(User.id)):
        seen = monitor.LAST_SEEN.get(u.id)
        people.append({"name": u.display_name, "username": u.username,
                       "online": bool(seen and now - seen < ONLINE_MINUTES * 60), "seen": _ago(now - seen) if seen else "",
                       "today": (acts.get(u.id) or (0, 0))[0], "week": (acts.get(u.id) or (0, 0))[1],
                       "last_login": last_login.get(u.id)})
    people.sort(key=lambda p: (not p["online"], -p["week"]))
    failed = db.scalars(select(AuditLog).where(AuditLog.action == "登入失敗", AuditLog.created_at >= week)
                        .order_by(AuditLog.id.desc()).limit(20)).all()
    return {"people": people, "online": sum(p["online"] for p in people), "failed": failed}


def _ops(db: Session) -> dict:
    today = db.scalar(select(func.current_date()))
    start = today - timedelta(days=13)
    new = dict(db.execute(select(func.date(PackingOrder.created_at), func.count()).where(
        func.date(PackingOrder.created_at) >= start, PackingOrder.batch_no == 1).group_by(func.date(PackingOrder.created_at))).all())
    shipped = dict(db.execute(select(func.date(StatusLog.created_at), func.count(func.distinct(StatusLog.order_id))).where(
        func.date(StatusLog.created_at) >= start, StatusLog.to_status == "已出貨").group_by(func.date(StatusLog.created_at))).all())
    days = [{"d": start + timedelta(days=i), "new": new.get(start + timedelta(days=i), 0),
             "shipped": shipped.get(start + timedelta(days=i), 0)} for i in range(14)]
    peak = max([1] + [max(x["new"], x["shipped"]) for x in days])

    last_change = select(StatusLog.order_id, func.max(StatusLog.created_at).label("at")).group_by(StatusLog.order_id).subquery()
    stuck = [{"o": o, "days": (today - at.date()).days} for o, at in db.execute(
        select(PackingOrder, last_change.c.at).join(last_change, last_change.c.order_id == PackingOrder.id)
        .where(PackingOrder.status != "已出貨", func.date(last_change.c.at) <= today - timedelta(days=STUCK_DAYS))
        .order_by(last_change.c.at)).all()]

    period = lambda a, b: dict(db.execute(  # noqa: E731
        select(MaterialTxn.material_id, (-func.sum(MaterialTxn.stock_delta)).label("used")).where(MaterialTxn.kind.in_(["出貨扣除", "沖回出貨", "退回消耗"]),
                                                    func.date(MaterialTxn.created_at) > today - timedelta(days=a),
                                                    func.date(MaterialTxn.created_at) <= today - timedelta(days=b))
        .group_by(MaterialTxn.material_id)).all())
    cur, prev = period(28, 0), period(56, 28)
    names = {m.id: m for m in db.scalars(select(Material).where(Material.id.in_(set(cur) | set(prev))))}
    mats = sorted(({"m": names[k], "cur": max(0, cur.get(k, 0) or 0), "prev": max(0, prev.get(k, 0) or 0)} for k in names),
                  key=lambda x: -x["cur"])
    mats = [x for x in mats if x["cur"] or x["prev"]][:10]
    top = max([1] + [x["cur"] for x in mats])
    return {"days": days, "peak": peak, "total_new": sum(x["new"] for x in days),
            "total_shipped": sum(x["shipped"] for x in days), "stuck": stuck, "mats": mats, "mat_top": top}


def _safe(db: Session, name: str, fn):
    """一區查詢失敗就回傳 None（頁面顯示這區讀不到），錯誤記進「最近的錯誤」。"""
    try:
        return fn()
    except Exception:  # noqa: BLE001
        db.rollback()
        logging.getLogger(__name__).exception("後台監控「%s」讀取失敗", name)
        return None


@router.get("/monitor")
def monitor_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    h = _health(db)
    ok = h["db_ok"]
    admin = user.username == config.ADMIN_USERNAME
    run = lambda name, fn: _safe(db, name, fn) if ok else None  # noqa: E731
    sections = dict(ai=run("AI 使用", lambda: _ai(db)),
                  us=run("使用者活動", lambda: _users(db)) if admin else None, admin=admin,
                  ops=run("營運數字", lambda: _ops(db)),
                  backup=run("備份", lambda: {"alert": backup_alert(db), **_backup_state(db)}),
                  gd=run("Google 雲端", gdrive.account))
    # 錯誤清單最後才讀，上面各區剛發生的錯誤也要列得到
    h["errors"] = [{**e, "when": _tw(e["at"])} for e in list(monitor.ERRORS)[:30]]
    return render(request, "monitor.html", user, h=h, **sections,
                  online_minutes=ONLINE_MINUTES, stuck_days=STUCK_DAYS,
                  checked=datetime.now(TAIPEI).strftime("%H:%M:%S"), today=date.today())
