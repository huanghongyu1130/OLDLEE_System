"""樣板與共用工具。"""
import json
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from app.models import LEVELS, MATERIAL_CATEGORIES, PACK_TYPES, STATUSES
from app.rocdate import to_roc

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

# icon 名稱 → Tabler Icons（app/static/vendor/tabler-icons）
ICONS = {
    "home": "home", "camera": "camera", "file": "file-text", "sheet": "table", "bolt": "nut", "box": "packages",
    "users": "users", "chat": "message", "history": "history", "key": "key", "logout": "logout", "plus": "plus",
    "download": "download", "save": "device-floppy", "trash": "trash", "next": "arrow-right", "back": "arrow-left",
    "undo": "arrow-back-up", "refresh": "refresh", "x": "x", "edit": "pencil", "filter": "filter", "check": "check",
    "alert": "alert-triangle", "info": "info-circle", "image": "photo", "inbound": "package-import",
    "sliders": "adjustments", "send": "send", "external": "external-link", "truck": "truck-delivery",
    "chevron": "chevron-right", "lock": "lock", "ban": "ban", "list": "list", "wand": "wand",
    "settings": "settings", "robot": "robot", "plug": "plug-connected", "cloud": "cloud-upload", "google": "brand-google",
    "dashboard": "layout-dashboard", "route": "route", "review": "clipboard-check", "stamp": "rubber-stamp",
    "progress": "progress-check", "user": "user", "calendar": "calendar",
    "monitor": "activity-heartbeat", "up": "trending-up", "down": "trending-down", "server": "server", "database": "database", "clock": "clock",
}
# 聯單狀態 → icon（徽章、步驟、首頁狀態格共用）
STATUS_ICONS = {"進單": "file-plus", "待轉": "arrows-right-left", "製作": "tool", "待出貨": "package", "已出貨": "truck-delivery"}


def icon(name: str, cls: str = "") -> Markup:
    return Markup(f'<i class="ti ti-{ICONS[name]} {cls}" aria-hidden="true"></i>')


def st_icon(status: str, cls: str = "") -> Markup:
    return Markup(f'<i class="ti ti-{STATUS_ICONS.get(status, "circle")} {cls}" aria-hidden="true"></i>')


def st_badge(status: str, cls: str = "") -> Markup:
    return Markup(f'<span class="badge st st-{escape(status)} {cls}">{st_icon(status)}{escape(status)}</span>')


def jsonh(v) -> str:
    """操作紀錄的內容：中文直接顯示（不轉成 \\uXXXX），縮排好讀。"""
    return json.dumps(v, ensure_ascii=False, indent=1, default=str)


def num(v) -> str:
    if v is None or v == "":
        return "—"
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return str(v)


def initial(name: str) -> str:
    return escape((name or "?")[:1])


templates.env.filters["roc"] = to_roc
templates.env.filters["roct"] = lambda d: to_roc(d, with_time=True)
templates.env.filters["num"] = num
templates.env.filters["jsonh"] = jsonh
templates.env.globals.update(st_icon=st_icon, st_badge=st_badge, STATUSES=STATUSES, PACK_TYPES=PACK_TYPES, MATERIAL_CATEGORIES=MATERIAL_CATEGORIES,
                             LEVELS=LEVELS, icon=icon, initial=initial)


def render(request: Request, name: str, user=None, **ctx):
    return templates.TemplateResponse(request, name, {"user": user, **ctx})
