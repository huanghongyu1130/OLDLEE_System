"""登入、首頁、帳號、操作紀錄、照片、查詢。"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import config
from app.auth import current_user, hash_password, verify_password
from app.db import SessionLocal, get_db
from datetime import date, datetime, timedelta, timezone

from app.models import AppSetting, AuditLog, Material, MasterRow, MasterSheet, PackingOrder, Photo, StatusLog, User
from app.rocdate import to_roc
from app.services import agent, excel, gdrive, llm, photos, progress, monitor
from app.services.inventory import audit
from app.web import render

router = APIRouter()


@router.get("/login")
def login_page(request: Request):
    return render(request, "login.html")


@router.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.username == username.strip()))
    if not user or not user.active or not verify_password(password, user.password_hash):
        ip = request.client.host if request.client else ""
        if monitor.note_login_failure(ip):
            audit(db, None, "登入失敗", username.strip()[:100], {"ip": ip})
            db.commit()
        return render(request, "login.html", error="帳號或密碼錯誤", username=username)
    request.session["uid"] = user.id
    audit(db, user.id, "登入")
    db.commit()
    return RedirectResponse("/", status_code=303)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


TAIPEI = timezone(timedelta(hours=8))  # 台灣沒有日光節約時間
BACKUP_STEPS = {"dump": "匯出資料庫", "photos": "複製照片", "prune": "清除過期備份", "cloud": "上傳雲端"}


def backup_alert(db: Session) -> str | None:
    """scripts/backup.ps1 寫進 app_settings 的狀態；有狀況才回傳提醒文字。"""
    st = {s.key: s.value for s in db.scalars(select(AppSetting).where(AppSetting.key.like("backup_%")))}
    if not st:
        return "還沒有任何備份紀錄，請設定每晚自動備份（scripts\\backup.ps1）。"
    result, last_ok = st.get("backup_result", ""), st.get("backup_last_ok", "")
    ok_text = f"上次成功：{last_ok.replace('T', ' ')[:16]}" if last_ok else "從來沒有成功過"
    if result.startswith("fail:"):
        step = BACKUP_STEPS.get(result[5:], result[5:])
        return f"最近一次備份在「{step}」失敗（{ok_text}），詳細原因在備份資料夾的 backup.log。"
    # backup.ps1 寫的是主機（台灣）時間；容器是 UTC，所以用台灣時間比
    if not last_ok or datetime.fromisoformat(last_ok) < datetime.now(TAIPEI).replace(tzinfo=None) - timedelta(hours=36):
        return f"已經超過一天半沒有成功備份（{ok_text}），請確認電腦的自動備份排程有在執行。"
    if result == "local_only":
        return "最近一次備份只存在這台電腦，沒有上傳到雲端；電腦壞掉時會一起不見。"
    return None


@router.get("/")
def dashboard(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    counts = dict(db.execute(select(PackingOrder.status, func.count()).group_by(PackingOrder.status)).all())
    low = db.scalars(select(Material).where(Material.active, Material.safety_qty > 0,
                                            Material.stock_qty - Material.reserved_qty < Material.safety_qty)
                     .order_by(Material.category, Material.name)).all()
    sheets = [(s, progress.view(*cols)) for s, *cols in db.execute(
        select(MasterSheet, *progress.COLUMNS)
        .join(MasterRow, MasterRow.sheet_id == MasterSheet.id, isouter=True)
        .group_by(MasterSheet.id).order_by(MasterSheet.id.desc())).all()]
    logs = db.scalars(select(AuditLog).where(AuditLog.action != "登入失敗").order_by(AuditLog.id.desc()).limit(12)).all()
    active = db.scalars(select(PackingOrder).where(PackingOrder.status != "已出貨")
                        .order_by(PackingOrder.id.desc()).limit(15)).all()
    month_start = date.today().replace(day=1)
    shipped_month = db.scalar(select(func.count()).select_from(StatusLog).where(
        StatusLog.to_status == "已出貨", StatusLog.created_at >= month_start)) or 0
    return render(request, "dashboard.html", user, counts=counts, low=low, sheets=sheets, logs=logs,
                  active=active, shipped_month=shipped_month, today=date.today(), backup=backup_alert(db))


# ---- 帳號 ----
@router.get("/users")
def users_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "users.html", user, users=db.scalars(select(User).order_by(User.id)).all(),
                  flash=request.query_params.get("msg"))


@router.post("/users")
def users_add(username: str = Form(...), display_name: str = Form(...), password: str = Form(...),
              user: User = Depends(current_user), db: Session = Depends(get_db)):
    username = username.strip()
    if db.scalar(select(User).where(User.username == username)):
        return RedirectResponse("/users?msg=帳號已存在", status_code=303)
    db.add(User(username=username, display_name=display_name.strip() or username, password_hash=hash_password(password)))
    audit(db, user.id, "新增帳號", username)
    db.commit()
    return RedirectResponse("/users?msg=已新增帳號", status_code=303)


@router.post("/users/{uid}/toggle")
def users_toggle(uid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if u and u.id != user.id:
        u.active = not u.active
        audit(db, user.id, "啟用帳號" if u.active else "停用帳號", u.username)
        db.commit()
    return RedirectResponse("/users", status_code=303)


@router.post("/users/{uid}/password")
def users_password(uid: int, password: str = Form(...), user: User = Depends(current_user), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if u:
        u.password_hash = hash_password(password)
        audit(db, user.id, "變更密碼", u.username)
        db.commit()
    return RedirectResponse("/users?msg=密碼已更新", status_code=303)


# ---- 設定（LLM 參數） ----
# (欄位, 名稱, 型別, 最小, 最大)
LLM_FIELDS = [("base_url", "端點網址", str, None, None), ("model", "模型", str, None, None),
              ("temperature", "溫度", float, 0, 2), ("max_tokens", "最大輸出 tokens", int, 0, 200000),
              ("timeout", "逾時秒數", float, 5, 1800), ("image_max_side", "圖片最長邊", int, 500, 4000)]


def _backup_state(db: Session) -> dict:
    """給「立即備份」按鈕輪詢用：queued＝等主機排程接手，running＝主機正在備份。"""
    st = {s.key: s.value for s in db.scalars(select(AppSetting).where(AppSetting.key.like("backup_%")))}
    state = "running" if st.get("backup_running") else "queued" if st.get("backup_request") else "idle"
    return {"state": state, "requested": st.get("backup_request", ""), "result": st.get("backup_result", ""),
            "last_ok": st.get("backup_last_ok", "").replace("T", " ")[:16],
            "last_run": st.get("backup_last_run", "").replace("T", " ")[:16]}


def _backup_info(db: Session, user: User) -> dict:
    st = {s.key: s.value for s in db.scalars(select(AppSetting).where(AppSetting.key.like("backup_%")))}
    return {"alert": backup_alert(db), "last_ok": st.get("backup_last_ok", "").replace("T", " ")[:16],
            "result": st.get("backup_result", ""), "has_password": bool(config.BACKUP_CRYPT_PASSWORD),
            # 加密密碼只給系統管理員看（主機壞掉時要靠它解開雲端備份）
            "password": config.BACKUP_CRYPT_PASSWORD if user.username == config.ADMIN_USERNAME else "",
            "now": _backup_state(db)}


@router.post("/api/backup/request")
def backup_request(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """網頁「立即備份」：只留一個要求，主機每分鐘的排程（backup.ps1 -IfRequested）看到就會跑。"""
    if _backup_state(db)["state"] == "idle":
        s = db.get(AppSetting, "backup_request") or AppSetting(key="backup_request")
        s.value = datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S")
        db.add(s)
        audit(db, user.id, "要求立即備份", "備份")
        db.commit()
    return _backup_state(db)


@router.get("/api/backup/status")
def backup_status(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _backup_state(db)


def _settings_page(request, user, flash=None, flash_kind=None, form=None):
    with SessionLocal() as db:
        backup = _backup_info(db, user)
    return render(request, "settings.html", user, conf=llm.get_settings(), saved=llm.saved(),
                  env=llm.defaults(), form=form or {}, flash=flash, flash_kind=flash_kind,
                  backup=backup, gdrive=gdrive.status())


@router.post("/api/gdrive/login")
def gdrive_login(user: User = Depends(current_user)):
    return gdrive.start()


@router.get("/api/gdrive/status")
def gdrive_status(user: User = Depends(current_user)):
    return gdrive.status()


@router.post("/api/gdrive/cancel")
def gdrive_cancel(user: User = Depends(current_user)):
    gdrive.cancel()
    return gdrive.status()


@router.post("/api/gdrive/logout")
def gdrive_logout(user: User = Depends(current_user), db: Session = Depends(get_db)):
    email = gdrive.account()["email"]
    gdrive.logout()
    audit(db, user.id, "登出備份 Google 帳號", "備份", {"email": email})
    db.commit()
    return gdrive.status()


@router.get("/settings")
def settings_page(request: Request, user: User = Depends(current_user)):
    return _settings_page(request, user, flash=request.query_params.get("msg"))


@router.post("/settings")
async def settings_save(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form = {k: str(v).strip() for k, v in (await request.form()).items()}
    values = {}
    for key, label, typ, lo, hi in LLM_FIELDS:
        v = form.get(key, "")
        if v and typ is not str:
            try:
                n = typ(v)
            except ValueError:
                return _settings_page(request, user, f"{label}必須是數字", "bad", form)
            if not lo <= n <= hi:
                return _settings_page(request, user, f"{label}必須介於 {lo} 到 {hi}", "bad", form)
        values[key] = v
    if form.get("api_key"):  # 留空＝保持原本的金鑰
        values["api_key"] = form["api_key"]
    for k, v in values.items():
        s = db.get(AppSetting, k) or AppSetting(key=k)
        s.value = v
        db.add(s)
    audit(db, user.id, "修改設定", "LLM", {k: ("（已更新）" if k == "api_key" else v) for k, v in values.items()})
    db.commit()
    return RedirectResponse("/settings?msg=已儲存", status_code=303)


@router.post("/settings/test")
def settings_test(request: Request, user: User = Depends(current_user)):
    import time
    t = time.time()
    try:
        reply = (llm.chat([{"role": "user", "content": "只回覆 OK"}], purpose="測試連線").get("content") or "").strip()
    except llm.LLMError as e:
        return _settings_page(request, user, f"連線失敗：{e}", "bad")
    return _settings_page(request, user, f"連線成功，{time.time() - t:.1f} 秒，模型回覆：{reply[:40]}")


# ---- 操作紀錄 ----
def _audit_rows(db):
    return db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(1000)).all()


@router.get("/audit")
def audit_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "audit.html", user, logs=_audit_rows(db))


@router.get("/audit/export")
def audit_export(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = [[to_roc(a.created_at, True), a.user.display_name if a.user else "", a.action, a.target, str(a.detail or "")]
            for a in _audit_rows(db)]
    return excel.xlsx_response("操作紀錄", ["時間", "操作者", "動作", "對象", "內容"], rows)


# ---- 照片 ----
@router.get("/photos/{pid}")
def photo(pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(Photo, pid)
    if not p or not photos.full_path(p.path).exists():
        raise HTTPException(404)
    return FileResponse(photos.full_path(p.path))


# ---- 查詢 agent ----
@router.get("/query")
def query_page(user: User = Depends(current_user)):
    """舊的查詢頁改成右下角 AI 助理；保留網址，導到首頁並自動打開助理。"""
    return RedirectResponse("/?chat=1", status_code=303)


@router.post("/api/query")
async def query_api(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    body = await request.json()
    q = str(body.get("question") or "").strip()
    history = [m for m in body.get("history") or [] if m.get("role") in ("user", "assistant")][-10:]
    if not q:
        raise HTTPException(400, "請輸入問題")
    audit(db, user.id, "詢問 AI 助理", q[:100])
    db.commit()
    try:
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(agent.ask, q, history, user.id)
    except llm.LLMError as e:
        raise HTTPException(502, str(e)) from e
