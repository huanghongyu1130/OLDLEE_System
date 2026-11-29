"""備份用 Google 帳號登入：在容器裡跑 `rclone authorize`，拿到的授權存進 app_settings，給主機上的 backup.ps1 使用。

Google 登入完成後會把瀏覽器導回 http://127.0.0.1:53682/，所以只能在主機那台電腦上登入。
rclone 只聽容器自己的 127.0.0.1，docker 轉進來的連線到的是容器的對外網卡，這裡用一個小轉接把它接過去。
"""
import base64
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request

from sqlalchemy import select

from app import config
from app.db import SessionLocal
from app.models import AppSetting

PORT = 53682
TIMEOUT = 600  # 秒；超過就放棄這次登入
_lock = threading.Lock()
_state: dict = {"status": "idle", "url": "", "error": "", "proc": None, "started": 0.0}


def _get(db, key: str) -> str:
    s = db.get(AppSetting, key)
    return s.value if s else ""


def account() -> dict:
    with SessionLocal() as db:
        return {"email": _get(db, "gdrive_email"), "linked": bool(_get(db, "gdrive_token")),
                "linked_at": _get(db, "gdrive_linked_at")}


def _save(values: dict[str, str]) -> None:
    with SessionLocal() as db:
        for k, v in values.items():
            s = db.get(AppSetting, k) or AppSetting(key=k)
            s.value = v
            db.add(s)
        db.commit()


def logout() -> None:
    with SessionLocal() as db:
        for s in db.scalars(select(AppSetting).where(AppSetting.key.in_(["gdrive_token", "gdrive_email", "gdrive_linked_at"]))):
            db.delete(s)
        db.commit()


def status() -> dict:
    with _lock:
        if _state["status"] == "waiting" and time.time() - _state["started"] > TIMEOUT:
            _stop_proc()
            _state.update(status="error", error="等太久沒有完成登入，請再按一次「登入 Google」")
        return {k: _state[k] for k in ("status", "url", "error")} | account()


def _stop_proc() -> None:
    p = _state.get("proc")
    if p and p.poll() is None:
        p.kill()
    _state["proc"] = None


def parse_token(output: str) -> str | None:
    """rclone authorize 成功時會印出 `--->` 與 `<---End paste` 夾住的結果：
    舊格式是 token JSON；帶設定參數呼叫時是 base64 編碼的 {"token": "<token JSON>"}。"""
    m = re.search(r"--->\s*(\S+)\s*<---", output, re.S)
    if not m:
        return None
    raw = m.group(1)
    try:
        if not raw.startswith("{"):
            raw = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
        tok = json.loads(raw)
        if "token" in tok:
            tok = tok["token"] if isinstance(tok["token"], dict) else json.loads(tok["token"])
    except (ValueError, TypeError):
        return None
    return json.dumps(tok) if tok.get("refresh_token") else None


def rclone_env(token: str) -> dict:
    return os.environ | {"RCLONE_CONFIG_GDRIVE_TYPE": "drive", "RCLONE_CONFIG_GDRIVE_SCOPE": "drive.file",
                         "RCLONE_CONFIG_GDRIVE_TOKEN": token}


def _email(token: str) -> str:
    """rclone 的 drive 不支援 userinfo，直接問 Drive API（drive.file 權限就能讀 about.user）。"""
    try:
        req = urllib.request.Request("https://www.googleapis.com/drive/v3/about?fields=user(emailAddress)",
                                     headers={"Authorization": "Bearer " + json.loads(token)["access_token"]})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["user"]["emailAddress"]
    except Exception:
        return ""


def _relay() -> None:
    """把打到容器對外網卡 53682 的連線轉給只聽 127.0.0.1 的 rclone（只在 docker 裡需要）。"""
    if not os.path.exists("/.dockerenv"):
        return
    ip = socket.gethostbyname(socket.gethostname())
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((ip, PORT))
    srv.listen(8)
    srv.settimeout(1)

    def pipe(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def loop():
        with srv:
            while _state["status"] == "waiting":
                try:
                    c, _ = srv.accept()
                except socket.timeout:
                    continue
                try:
                    up = socket.create_connection(("127.0.0.1", PORT), timeout=5)
                except OSError:
                    c.close()
                    continue
                threading.Thread(target=pipe, args=(c, up), daemon=True).start()
                threading.Thread(target=pipe, args=(up, c), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


def start() -> dict:
    with _lock:
        if _state["status"] == "waiting" and _state["proc"] and _state["proc"].poll() is None:
            return status_unlocked()
        params = {"scope": "drive.file"}
        if config.GDRIVE_CLIENT_ID:
            params |= {"client_id": config.GDRIVE_CLIENT_ID, "client_secret": config.GDRIVE_CLIENT_SECRET}
        blob = base64.urlsafe_b64encode(json.dumps(params).encode()).decode().rstrip("=")
        try:
            p = subprocess.Popen([config.RCLONE_EXE, "authorize", "drive", blob, "--auth-no-open-browser"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except FileNotFoundError:
            _state.update(status="error", error="找不到 rclone，系統沒有安裝好")
            return status_unlocked()
        _state.update(status="starting", url="", error="", proc=p, started=time.time())
    out: list[str] = []
    deadline = time.time() + 15
    for line in p.stdout:  # 先讀到登入連結
        out.append(line)
        m = re.search(r"(http://127\.0\.0\.1:\d+/auth\?state=\S+)", line)
        if m:
            with _lock:
                _state.update(status="waiting", url=m.group(1))
            break
        if time.time() > deadline:
            break
    if _state["status"] != "waiting":
        with _lock:
            _stop_proc()
            _state.update(status="error", error="rclone 沒有產生登入連結：" + "".join(out)[-300:])
            return status_unlocked()
    try:
        _relay()
    except OSError as e:
        with _lock:
            _stop_proc()
            _state.update(status="error", url="", error=f"無法開啟登入用的連接埠 {PORT}：{e}")
            return status_unlocked()

    def finish():
        rest = p.stdout.read()
        p.wait()
        token = parse_token("".join(out) + rest)
        with _lock:
            if _state.get("proc") is not p:  # 已被取消或重來
                return
            _state["proc"] = None
            if token:
                _save({"gdrive_token": token, "gdrive_email": _email(token),
                       "gdrive_linked_at": time.strftime("%Y-%m-%d %H:%M", time.gmtime(time.time() + 8 * 3600))})
                _state.update(status="done", url="", error="")
            else:
                # 長字串遮掉再印出來，方便查格式又不會洩漏授權
                print("gdrive authorize failed:", re.sub(r"[\w\-.=/+]{20,}", "…", "".join(out) + rest)[-1500:], flush=True)
                _state.update(status="error", url="", error="登入沒有完成或被拒絕，請再試一次")

    threading.Thread(target=finish, daemon=True).start()
    return status()


def status_unlocked() -> dict:
    return {k: _state[k] for k in ("status", "url", "error")} | account()


def cancel() -> None:
    with _lock:
        _stop_proc()
        _state.update(status="idle", url="", error="")
