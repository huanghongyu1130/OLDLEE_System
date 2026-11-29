"""AI 助理的寫入工具：包材（新增、入庫、調整、安全量）與包裝單（推進、退回）。

使用者決定助理直接寫入、不另外確認；每次寫入都記在操作紀錄，detail 標註「AI 助理」。
"""
from fastapi import HTTPException
from sqlalchemy import select

from app.db import SessionLocal
from app.models import MATERIAL_CATEGORIES, Material, PackingItem, PackingOrder, User
from app.routes.materials import _create_material, material_dict
from app.services import inventory as inv

VIA = {"via": "AI 助理"}


def _fn(name, desc, props, required):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required}}}


MATERIAL_REF = {"type": "string", "description": "包材 id 或完整名稱（先用 run_sql 查 materials 確認）"}
ORDER_REF = {"type": "string", "description": "包裝單 id、訂單號碼（MV/MA…）或單號（K…）"}

TOOLS = [
    _fn("create_material", "新增一種包材（庫存從 0 開始，要入庫請再呼叫 stock_material）。名稱重複會失敗。", {
        "name": {"type": "string", "description": "名稱，格式「分類 尺寸」，例如「小盒 12.5x11x19cm」「外箱 27x27x16cm」"},
        "category": {"type": "string", "enum": MATERIAL_CATEGORIES},
        "spec": {"type": "string", "description": "材質或說明，例如「夾鏈袋 4mil」「五層空白牛皮」，沒有就空字串"},
        "unit": {"type": "string", "description": "單位：個、塊、張、包…，預設「個」"},
        "safety_qty": {"type": "integer", "description": "安全量，不知道就 0"},
        "source_text": {"type": "string", "description": "總表上讀到的原文（從總表補包材時一定要帶，畫面用它自動對應）"},
    }, ["name", "category"]),
    _fn("stock_material", "包材入庫或盤點調整。入庫 qty 必須大於 0；調整 qty 是增減量（可為負，例如盤點少 20 就填 -20）。", {
        "material": MATERIAL_REF, "kind": {"type": "string", "enum": ["入庫", "調整"]},
        "qty": {"type": "integer"}, "note": {"type": "string"},
    }, ["material", "kind", "qty"]),
    _fn("set_safety_qty", "設定包材安全量（可用量低於這個數字時首頁會提醒補貨，0 表示不提醒）。", {
        "material": MATERIAL_REF, "safety_qty": {"type": "integer"},
    }, ["material", "safety_qty"]),
    _fn("advance_packing", "把包裝單往前推一步（進單→待轉→製作→待出貨→已出貨）。推到已出貨必須給 result；"
        "超重退板還要給 returned_pallets。不清楚結果就先問使用者，不要猜。", {
        "order": ORDER_REF, "result": {"type": "string", "enum": ["銷單", "超重退板"]},
        "returned_pallets": {"type": "integer"}, "note": {"type": "string"},
    }, ["order"]),
    _fn("rollback_packing", "把包裝單往回退一步。從「製作」退回「待轉」時必須提供已消耗的包材（沒用掉就給空陣列），"
        "不知道就先問使用者。", {
        "order": ORDER_REF, "note": {"type": "string"},
        "consumed": {"type": "array", "items": {"type": "object", "properties": {
            "material": MATERIAL_REF, "qty": {"type": "integer"}}, "required": ["material", "qty"]}},
    }, ["order"]),
]
NAMES = {t["function"]["name"] for t in TOOLS}


class ActionError(Exception):
    pass


def _material(db, ref) -> Material:
    ref = str(ref or "").strip()
    m = db.get(Material, int(ref)) if ref.isdigit() else db.scalar(select(Material).where(Material.name == ref))
    if not m:
        raise ActionError(f"找不到包材「{ref}」，請先用 run_sql 查 materials 確認 id")
    return m


def _order(db, ref) -> PackingOrder:
    ref = str(ref or "").strip()
    if ref.isdigit() and (o := db.get(PackingOrder, int(ref))):
        return o
    ids = set(db.scalars(select(PackingItem.order_id).where(PackingItem.order_no == ref)))
    ids |= set(db.scalars(select(PackingOrder.id).where(PackingOrder.sheet_no == ref)))
    if not ids:
        raise ActionError(f"找不到包裝單「{ref}」")
    if len(ids) > 1:
        raise ActionError(f"「{ref}」對到多張包裝單（id：{sorted(ids)}），請問使用者是哪一張，再用 id 指定")
    return db.get(PackingOrder, ids.pop())


def run(name: str, args: dict, user_id: int) -> dict:
    """執行一個寫入工具，回傳給模型與畫面的結果 {"ok", "summary", ...}。"""
    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        out = _run(db, name, args, user)
        db.commit()
        return {"ok": True, **out}
    except (ActionError, inv.FlowError, ValueError) as e:
        db.rollback()
        return {"ok": False, "summary": f"{name} 失敗：{e}", "error": str(e)}
    except HTTPException as e:
        db.rollback()
        return {"ok": False, "summary": f"{name} 失敗：{e.detail}", "error": str(e.detail)}
    finally:
        db.close()


def _run(db, name, a, user) -> dict:
    if name == "create_material":
        m = _create_material(db, user, str(a.get("name", "")), str(a.get("category", "")), str(a.get("spec") or ""),
                             str(a.get("unit") or "個"), int(a.get("safety_qty") or 0))
        inv.audit(db, user.id, "新增包材", m.name, VIA)
        return {"summary": f"新增包材「{m.name}」", "material": material_dict(m),
                "source_text": str(a.get("source_text") or "")}
    if name == "stock_material":
        m, kind, qty = _material(db, a.get("material")), a.get("kind"), int(a.get("qty") or 0)
        if kind not in ("入庫", "調整"):
            raise ActionError("kind 只能是入庫或調整")
        if kind == "入庫" and qty <= 0:
            raise ActionError("入庫數量必須大於 0")
        if qty == 0:
            raise ActionError("調整數量不能是 0")
        inv.adjust_material(db, m, qty, kind, user.id, str(a.get("note") or ""))
        inv.audit(db, user.id, f"包材{kind}", m.name, {"qty": qty, "note": a.get("note") or "", **VIA})
        db.flush()
        return {"summary": f"{m.name} {kind} {qty:+,}，目前總額 {m.stock_qty:,}"}
    if name == "set_safety_qty":
        m, q = _material(db, a.get("material")), int(a.get("safety_qty") or 0)
        if q < 0:
            raise ActionError("安全量不能是負數")
        before, m.safety_qty = m.safety_qty, q
        inv.audit(db, user.id, "修改包材", m.name, {"safety_qty": q, "before": before, **VIA})
        return {"summary": f"{m.name} 安全量 {before:,} → {q:,}"}
    if name == "advance_packing":
        o = _order(db, a.get("order"))
        frm = o.status
        inv.advance(db, o, user.id, result=str(a.get("result") or ""),
                    returned_pallets=int(a.get("returned_pallets") or 0), note=str(a.get("note") or ""))
        inv.audit(db, user.id, "包裝單推進", o.order_nos, {"from": frm, "to": o.status, "result": o.result, **VIA})
        extra = f"（{o.result}{f' {o.returned_pallets} 板' if o.returned_pallets else ''}）" if o.result else ""
        return {"summary": f"包裝單 {o.order_nos} {frm} → {o.status}{extra}", "order_id": o.id}
    if name == "rollback_packing":
        o = _order(db, a.get("order"))
        frm = o.status
        consumed = None
        if a.get("consumed") is not None:
            consumed = {}
            for c in a["consumed"]:
                consumed[_material(db, c.get("material")).id] = int(c.get("qty") or 0)
        inv.rollback(db, o, user.id, consumed=consumed if frm == "製作" else None, note=str(a.get("note") or ""))
        inv.audit(db, user.id, "包裝單退回", o.order_nos, {"from": frm, "to": o.status, "consumed": consumed, **VIA})
        return {"summary": f"包裝單 {o.order_nos} {frm} → {o.status}", "order_id": o.id}
    raise ActionError(f"沒有 {name} 這個工具")
