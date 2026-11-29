"""包材與客戶。"""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user
from app.db import get_db
from app.models import MATERIAL_CATEGORIES, Customer, Material, MaterialTxn, User
from app.rocdate import to_roc
from app.services import excel
from app.services.inventory import adjust_material, audit
from app.web import render

router = APIRouter()


def material_dict(m: Material) -> dict:
    return {"id": m.id, "name": m.name, "category": m.category, "spec": m.spec, "unit": m.unit,
            "stock_qty": m.stock_qty, "reserved_qty": m.reserved_qty, "available": m.available}


def _materials(db):
    return db.scalars(select(Material).order_by(Material.category, Material.name)).all()


@router.get("/materials")
def materials_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "materials.html", user, materials=_materials(db), flash=request.query_params.get("msg"),
                  flash_kind=request.query_params.get("kind"))


def _create_material(db, user, name, category, spec, unit, safety=0) -> Material:
    name = name.strip()
    if not name:
        raise HTTPException(400, "請填寫包材名稱")
    if category not in MATERIAL_CATEGORIES:
        raise HTTPException(400, "分類不正確")
    if db.scalar(select(Material).where(Material.name == name)):
        raise HTTPException(400, f"包材「{name}」已存在")
    m = Material(name=name, category=category, spec=spec.strip(), unit=unit.strip() or "個", safety_qty=safety)
    db.add(m)
    db.flush()
    audit(db, user.id, "新增包材", name)
    return m


@router.post("/materials")
def materials_add(name: str = Form(...), category: str = Form(...), spec: str = Form(""), unit: str = Form("個"),
                  safety_qty: int = Form(0), user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        _create_material(db, user, name, category, spec, unit, safety_qty)
    except HTTPException as e:
        return RedirectResponse(f"/materials?kind=bad&msg={e.detail}", status_code=303)
    db.commit()
    return RedirectResponse("/materials?msg=已新增包材", status_code=303)


@router.post("/api/materials")
async def materials_api_add(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b = await request.json()
    m = _create_material(db, user, str(b.get("name", "")), str(b.get("category", "")), str(b.get("spec", "")),
                         str(b.get("unit", "個")))
    db.commit()
    return material_dict(m)


@router.post("/materials/{mid}/edit")
def materials_edit(mid: int, name: str = Form(...), category: str = Form(...), spec: str = Form(""),
                   unit: str = Form("個"), safety_qty: int = Form(0), active: str = Form(""),
                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(Material, mid)
    if not m:
        raise HTTPException(404)
    before = material_dict(m)
    m.name, m.category, m.spec, m.unit, m.safety_qty = name.strip(), category, spec.strip(), unit.strip() or "個", safety_qty
    m.active = bool(active)
    audit(db, user.id, "修改包材", m.name, {"before": before, "safety_qty": safety_qty, "active": m.active})
    db.commit()
    return RedirectResponse(f"/materials/{mid}?msg=已儲存", status_code=303)


@router.post("/materials/{mid}/stock")
def materials_stock(mid: int, kind: str = Form(...), qty: int = Form(...), note: str = Form(""),
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(Material, mid)
    if not m:
        raise HTTPException(404)
    if kind == "入庫" and qty <= 0:
        return RedirectResponse(f"/materials/{mid}?kind=bad&msg=入庫數量必須大於 0", status_code=303)
    if kind not in ("入庫", "調整"):
        raise HTTPException(400)
    adjust_material(db, m, qty, kind, user.id, note)
    audit(db, user.id, f"包材{kind}", m.name, {"qty": qty, "note": note})
    db.commit()
    return RedirectResponse(f"/materials/{mid}?msg=已{kind} {qty:,}", status_code=303)


@router.get("/materials/{mid}")
def material_detail(mid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(Material, mid)
    if not m:
        raise HTTPException(404)
    txns = db.scalars(select(MaterialTxn).where(MaterialTxn.material_id == mid).order_by(MaterialTxn.id.desc()).limit(500)).all()
    return render(request, "material_detail.html", user, m=m, txns=txns, flash=request.query_params.get("msg"),
                  flash_kind=request.query_params.get("kind"))


@router.get("/materials/export/list")
def materials_export(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = [[m.category, m.name, m.spec, m.unit, m.available, m.stock_qty, m.reserved_qty, m.safety_qty,
             "低於安全量" if m.safety_qty and m.available < m.safety_qty else ""] for m in _materials(db)]
    return excel.xlsx_response("包材庫存", ["分類", "名稱", "規格", "單位", "預扣後", "目前總額", "預扣", "安全量", "警示"], rows)


@router.get("/materials/{mid}/export")
def material_txn_export(mid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(Material, mid)
    txns = db.scalars(select(MaterialTxn).where(MaterialTxn.material_id == mid).order_by(MaterialTxn.id)).all()
    rows = [[to_roc(t.created_at, True), t.kind, t.stock_delta, t.reserved_delta, t.packing_order_id or "",
             t.user.display_name if t.user else "", t.note] for t in txns]
    return excel.xlsx_response(f"包材異動_{m.name}", ["時間", "類型", "總額異動", "預扣異動", "包裝單ID", "操作者", "備註"], rows)


# ---- 客戶 ----
def customer_dict(c: Customer) -> dict:
    return {"id": c.id, "code": c.code, "name": c.name}


@router.get("/customers")
def customers_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "customers.html", user, customers=db.scalars(select(Customer).order_by(Customer.code)).all(),
                  materials=_materials(db), flash=request.query_params.get("msg"), flash_kind=request.query_params.get("kind"))


def _pick(db, mid, category: str, required: bool) -> int | None:
    """預設棧板／外箱：必須是該分類的包材。棧板每個客戶一定要選。"""
    m = db.get(Material, int(mid)) if str(mid or "").strip().isdigit() else None
    if m and m.category == category:
        return m.id
    if required or str(mid or "").strip():
        raise HTTPException(400, f"請選擇預設{category}" + ("（包材裡還沒有棧板就先到包材新增）" if category == "棧板" else ""))
    return None


def _create_customer(db, user, code: str, name: str, pallet_id=None, carton_id=None) -> Customer:
    code = code.strip().upper()
    if not code:
        raise HTTPException(400, "請填寫客戶代碼")
    if db.scalar(select(Customer).where(Customer.code == code)):
        raise HTTPException(400, f"客戶 {code} 已存在")
    c = Customer(code=code, name=name.strip(), default_pallet_id=_pick(db, pallet_id, "棧板", True),
                 default_carton_id=_pick(db, carton_id, "外箱", False))
    db.add(c)
    db.flush()
    audit(db, user.id, "新增客戶", code)
    return c


@router.post("/customers")
def customers_add(code: str = Form(...), name: str = Form(""), default_pallet_id: str = Form(""),
                  default_carton_id: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        _create_customer(db, user, code, name, default_pallet_id, default_carton_id)
    except HTTPException as e:
        return RedirectResponse(f"/customers?kind=bad&msg={e.detail}", status_code=303)
    db.commit()
    return RedirectResponse("/customers?msg=已新增客戶", status_code=303)


@router.post("/api/customers")
async def customers_api_add(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b = await request.json()
    c = _create_customer(db, user, str(b.get("code", "")), str(b.get("name", "")), b.get("default_pallet_id"),
                         b.get("default_carton_id"))
    db.commit()
    return customer_dict(c)


@router.post("/customers/{cid}")
def customers_edit(cid: int, name: str = Form(""), default_pallet_id: str = Form(""), default_carton_id: str = Form(""),
                   note: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(Customer, cid)
    if not c:
        raise HTTPException(404)
    try:
        pallet, carton = _pick(db, default_pallet_id, "棧板", True), _pick(db, default_carton_id, "外箱", False)
    except HTTPException as e:
        return RedirectResponse(f"/customers?kind=bad&msg={c.code}：{e.detail}", status_code=303)
    c.name, c.note = name.strip(), note
    c.default_pallet_id, c.default_carton_id = pallet, carton
    audit(db, user.id, "修改客戶", c.code, {"name": c.name, "pallet": c.default_pallet_id, "carton": c.default_carton_id})
    db.commit()
    return RedirectResponse("/customers?msg=已儲存", status_code=303)
