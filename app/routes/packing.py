"""包裝單：列表、詳細、狀態推進、建立。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.auth import current_user
from app.db import get_db
from app.models import (
    Customer, Material, MasterRow, MasterSheet, MaterialTxn, PackingItem, PackingOrder, Photo, User,
)
from app.rocdate import parse_roc, to_roc
from app.services import excel, inventory as inv, llm, recognize
from app.web import render

router = APIRouter()


def _query_orders(db, status="", customer_id="", q=""):
    stmt = select(PackingOrder).order_by(PackingOrder.id.desc())
    if status:
        stmt = stmt.where(PackingOrder.status == status)
    if customer_id:
        stmt = stmt.where(PackingOrder.customer_id == int(customer_id))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(PackingOrder.sheet_no.ilike(like), PackingOrder.vendor_code.ilike(like),
                              PackingOrder.items.any(or_(PackingItem.order_no.ilike(like), PackingItem.spec.ilike(like),
                                                         PackingItem.cust_part.ilike(like)))))
    return db.scalars(stmt.limit(500)).all()


@router.get("/packing")
def packing_page(request: Request, status: str = "", customer_id: str = "", q: str = "",
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "packing.html", user, orders=_query_orders(db, status, customer_id, q),
                  customers=db.scalars(select(Customer).order_by(Customer.code)).all(),
                  f={"status": status, "customer_id": customer_id, "q": q}, flash=request.query_params.get("msg"))


@router.get("/packing/export")
def packing_export(status: str = "", customer_id: str = "", q: str = "", user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    rows = []
    for o in _query_orders(db, status, customer_id, q):
        for it in o.items:
            rows.append([it.order_no, o.batch_no, it.line_no, o.sheet_no, o.customer.code, o.vendor_code, to_roc(o.sheet_date),
                         it.spec, it.cust_part, it.pack_type, it.pcs_per_pack, it.qty, it.packs, it.boxes, it.pallets,
                         it.shipped_qty, to_roc(it.delivery_date), o.status, o.result,
                         o.returned_pallets or "", "；".join(f"{m.material.name}×{m.actual_qty}" for m in it.materials)])
    return excel.xlsx_response("包裝單", [
        "訂單號碼", "批次", "項次", "單號", "客戶", "廠商編號", "日期", "規格", "CUST PART", "包裝種類", "支/袋盒", "數量(支)",
        "袋盒數", "箱數", "架數", "實際出貨(支)", "交貨期", "狀態", "結果", "退回板數", "包材用量"], rows)


@router.get("/packing/{oid}")
def packing_detail(oid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    o = db.get(PackingOrder, oid)
    if not o:
        raise HTTPException(404)
    totals: dict[int, dict] = {}
    for it in o.items:
        for m in it.materials:
            t = totals.setdefault(m.material_id, {"m": m.material, "planned": 0, "actual": 0, "pms": []})
            t["planned"] += m.planned_qty
            t["actual"] += m.actual_qty
            t["pms"].append(m)
    msg = request.query_params.get("msg") or ("已建立包裝單" if request.query_params.get("saved") else None)
    return render(request, "packing_detail.html", user, o=o, totals=list(totals.values()), flash=msg,
                  next_batch=inv.next_batch_of(db, o), prev_batch=db.get(PackingOrder, o.parent_id) if o.parent_id else None,
                  flash_kind=request.query_params.get("kind"),
                  over=inv.over_remaining(o) if o.status in ("進單", "待轉") else {})


def _back(oid, msg, kind="ok"):
    return RedirectResponse(f"/packing/{oid}?kind={kind}&msg={msg}", status_code=303)


@router.post("/packing/{oid}/advance")
async def packing_advance(oid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    o = db.get(PackingOrder, oid)
    if not o:
        raise HTTPException(404)
    form = await request.form()
    actual = {int(k[7:]): int(v or 0) for k, v in form.items() if k.startswith("actual_")}
    frm = o.status
    try:
        inv.advance(db, o, user.id, result=str(form.get("result") or ""),
                    returned_pallets=int(form.get("returned_pallets") or 0), actual=actual or None,
                    note=str(form.get("note") or ""))
    except (inv.FlowError, ValueError) as e:
        db.rollback()
        return _back(oid, str(e), "bad")
    inv.audit(db, user.id, "包裝單推進", o.order_nos, {"from": frm, "to": o.status, "result": o.result})
    db.commit()
    return _back(oid, f"已推進到「{o.status}」")


@router.post("/packing/{oid}/rollback")
async def packing_rollback(oid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    o = db.get(PackingOrder, oid)
    if not o:
        raise HTTPException(404)
    form = await request.form()
    consumed = {int(k[9:]): int(v or 0) for k, v in form.items() if k.startswith("consumed_")}
    frm = o.status
    try:
        inv.rollback(db, o, user.id, consumed=consumed if frm == "製作" else None, note=str(form.get("note") or ""))
    except (inv.FlowError, ValueError) as e:
        db.rollback()
        return _back(oid, str(e), "bad")
    inv.audit(db, user.id, "包裝單退回", o.order_nos, {"from": frm, "to": o.status, "consumed": consumed})
    db.commit()
    return _back(oid, f"已退回到「{o.status}」")


@router.post("/packing/{oid}/reship")
def packing_reship(oid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    o = db.get(PackingOrder, oid)
    if not o:
        raise HTTPException(404)
    try:
        new = inv.reship(db, o, user.id)
    except inv.FlowError as e:
        db.rollback()
        return _back(oid, str(e), "bad")
    inv.audit(db, user.id, "退板再出貨", new.order_nos, {"from_order": o.id, "batch": new.batch_no})
    db.commit()
    return _back(new.id, f"已建立第 {new.batch_no} 批，狀態「待出貨」")


@router.post("/packing/{oid}/delete")
def packing_delete(oid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    o = db.get(PackingOrder, oid)
    if not o:
        raise HTTPException(404)
    if o.status not in ("進單", "待轉"):
        return _back(oid, "只有「進單」或「待轉」的包裝單可以刪除", "bad")
    if db.scalar(select(MaterialTxn.id).where(MaterialTxn.packing_order_id == oid).limit(1)):
        return _back(oid, "這張單做過「製作」、已有包材異動紀錄，不能刪除", "bad")
    names = o.order_nos
    for lg in o.logs:
        db.delete(lg)
    db.delete(o)
    inv.audit(db, user.id, "刪除包裝單", names, {"sheet_no": o.sheet_no})
    db.commit()
    return RedirectResponse(f"/packing?msg=已刪除 {names}", status_code=303)


# ---- 建立（核對頁使用） ----
def _pack_text(pack_type, pcs) -> str:
    return pack_type if pack_type == "散裝" else f"{pack_type} {pcs:,} 支/{'袋' if pack_type == '袋裝' else '盒'}"


def pack_mismatch(d: dict, row: MasterRow) -> str:
    """包裝單上的包裝方式要跟對應的總表列相同（100 支/袋 和 250 支/盒 是不同列）。單上沒寫（手動建立）就不檢查。"""
    pt, pcs = str(d.get("pack_type") or ""), int(d.get("pcs_per_pack") or 0)
    if not pt:
        return ""
    if pt != row.pack_type or (pt != "散裝" and pcs and pcs != row.pcs_per_pack):
        return (f"單上是{_pack_text(pt, pcs) if pcs or pt == '散裝' else pt}，"
                f"對應的總表列是{_pack_text(row.pack_type, row.pcs_per_pack)}，請確認對應的列或單上的包裝")
    return ""


def _row_for(db, rid, customer_id) -> MasterRow | None:
    r = db.get(MasterRow, rid) if rid else None
    return r if r and r.sheet.customer_id == customer_id else None


@router.post("/api/packing/preview")
async def packing_preview(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    body = await request.json()
    out = []
    used: dict[int, int] = {}  # 同一張單有好幾個項次對到同一列時要累加
    for it in body.get("items") or []:
        r = db.get(MasterRow, it.get("master_row_id") or 0)
        if not r or not it.get("qty"):
            out.append(None)
            continue
        qty = int(it["qty"])
        c = inv.compute_counts(r, qty)
        mats = []
        for mid, q in inv.compute_materials(r, c).items():
            m = db.get(Material, mid)
            mats.append({"name": m.name, "qty": q, "available": m.available, "short": m.available < q})
        left = inv.row_left(r) - used.get(r.id, 0) if r.total_qty is not None else None
        used[r.id] = used.get(r.id, 0) + qty
        out.append({**c, "materials": mats, "left": left, "over": max(0, qty - left) if left is not None else 0})
    return {"items": out}


@router.post("/api/packing/match")
async def packing_match(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    body = await request.json()
    rows = db.scalars(select(MasterRow).join(MasterSheet).where(MasterSheet.customer_id == body.get("customer_id"))).all()
    try:
        from starlette.concurrency import run_in_threadpool
        items = await run_in_threadpool(recognize.match_rows, body.get("items") or [], rows)
    except llm.LLMError as e:
        raise HTTPException(502, str(e)) from e
    return {"items": [{"master_row_id": i.get("master_row_id"), "match_reason": i.get("match_reason", "")} for i in items]}


@router.post("/api/packing")
async def packing_create(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b = await request.json()
    cust = db.get(Customer, b.get("customer_id") or 0)
    if not cust:
        raise HTTPException(400, "客戶不存在")
    h = b.get("header") or {}
    photo_id = b.get("photo_id") if b.get("photo_id") and db.get(Photo, b["photo_id"]) else None
    o = PackingOrder(customer_id=cust.id, sheet_no=str(h.get("sheet_no") or "").strip(),
                     sheet_date=parse_roc(h.get("sheet_date")), vendor_code=str(h.get("vendor_code") or "").strip(),
                     photo_id=photo_id, created_by=user.id)
    items = b.get("items") or []
    if not items:
        raise HTTPException(400, "至少要有一個項次")
    for d in items:
        row = _row_for(db, d.get("master_row_id"), cust.id)
        if not row:
            raise HTTPException(400, f"項次 {d.get('line_no')} 尚未對應到這個客戶的總表列")
        if (msg := pack_mismatch(d, row)):
            raise HTTPException(400, f"項次 {d.get('line_no')} {msg}")
        qty = int(d.get("qty") or 0)
        if qty <= 0 or not str(d.get("order_no") or "").strip():
            raise HTTPException(400, f"項次 {d.get('line_no')} 缺少訂單號碼或數量")
        it = PackingItem(order_no=str(d["order_no"]).strip(), line_no=str(d.get("line_no") or "0010"),
                         spec=str(d.get("spec") or ""), cust_part=str(d.get("cust_part") or ""),
                         description=str(d.get("description") or ""), qty=qty, pack_type=row.pack_type,
                         pcs_per_pack=row.pcs_per_pack, delivery_date=parse_roc(d.get("delivery_date")))
        o.items.append(it)
        inv.fill_item(it, row)
    db.add(o)
    db.flush()
    inv.log_status(db, o, "", "進單", user.id, "建立")
    inv.audit(db, user.id, "建立包裝單", o.order_nos, {"sheet_no": o.sheet_no, "items": len(o.items)})
    db.commit()
    return {"id": o.id}


