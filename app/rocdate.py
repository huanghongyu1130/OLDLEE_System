import re
from datetime import date, datetime


def to_roc(d: date | datetime | None, with_time: bool = False) -> str:
    if not d:
        return ""
    s = f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"
    if with_time and isinstance(d, datetime):
        s += f" {d.hour:02d}:{d.minute:02d}"
    return s


def parse_roc(s: str | None) -> date | None:
    """接受 115/11/18、115.11.18、2026-11-18；無法解析回傳 None。"""
    if not s:
        return None
    m = re.match(r"^\s*(\d{2,4})\D(\d{1,2})\D(\d{1,2})", str(s))
    if not m:
        return None
    y, mo, d = map(int, m.groups())
    if y < 1911:
        y += 1911
    try:
        return date(y, mo, d)
    except ValueError:
        return None
