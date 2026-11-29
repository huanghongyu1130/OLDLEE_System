"""總表與料件彙總。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import current_user
from app.db import get_db
from app.models import PACK_TYPES, Customer, Material, MasterRow, MasterRowMaterial, MasterSheet, PackingItem, Photo, User
from app.routes.materials import customer_dict, material_dict
from app.services import excel, progress
from app.services.inventory import audit, refresh_items
from app.web import render

router = APIRouter()

ROW_FIELDS = ["spec", "item_code", "item_desc", "pack_type", "pcs_per_pack", "packs_per_box", "pcs_per_box",
              "boxes_per_pallet", "total_qty", "order_ref", "note"]
INT_FIELDS = {"pcs_per_pack", "packs_per_box", "pcs_per_box", "boxes_per_pallet"}


def row_dict(r: MasterRow, used: bool = False) -> dict:
    d = {f: getattr(r, f) for f in ROW_FIELDS}
    d.update(id=r.id, used=used, shipped_qty=r.shipped_qty, reserved_qty=r.reserved_qty, materials=[
        {"material_id": x.material_id, "material_text": x.material.name, "level": x.level, "qty_per": x.qty_per}
        for x in r.rules])
    return d


def editor_context(db: Session, sheet: dict, rows: list[dict], photo_ids: list[int], **extra) -> dict:
    return {"init": {
        "sheet": sheet, "rows": rows,
        "materials": [material_dict(m) for m in db.scalars(select(Material).where(Material.active).order_by(Material.category, Material.name))],
        "customers": [customer_dict(c) for c in db.scalars(select(Customer).order_by(Customer.code))],
        **extra,
    }, "photo_ids": photo_ids}


@router.get("/masters")
def masters_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sheets = [(s, progress.view(*cols)) for s, *cols in db.execute(
        select(MasterSheet, *progress.COLUMNS)
        .join(MasterRow, MasterRow.sheet_id == MasterSheet.id, isouter=True)
        .group_by(MasterSheet.id).order_by(MasterSheet.id.desc())).all()]
    return render(request, "masters.html", user, sheets=sheets,
                  customers=db.scalars(select(Customer).order_by(Customer.code)).all())


@router.get("/masters/new")
def master_new(request: Request, customer_id: int | None = None, user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    ctx = editor_context(db, {"id": None, "name": "", "customer_id": customer_id, "photo_ids": [], "note": ""}, [], [])
    return render(request, "master_edit.html", user, title="新增總表（手動）", **ctx)


@router.get("/masters/{sid}")
def master_detail(sid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(MasterSheet, sid)
    if not s:
        raise HTTPException(404)
    used = set(db.scalars(select(PackingItem.master_row_id).where(PackingItem.master_row_id.in_([r.id for r in s.rows]))))
    ctx = editor_context(db, {"id": s.id, "name": s.name, "customer_id": s.customer_id, "photo_ids": s.photo_ids,
                              "note": s.note}, [row_dict(r, r.id in used) for r in s.rows], s.photo_ids)
    items = db.scalars(select(PackingItem).join(MasterRow).where(MasterRow.sheet_id == s.id)
                       .order_by(PackingItem.order_id.desc(), PackingItem.line_no)).all()
    return render(request, "master_edit.html", user, title=f"總表：{s.name}", sheet_obj=s, packing_items=items, **ctx,
                  flash=request.query_params.get("msg") or ("已儲存" if request.query_params.get("saved") else None))


def _apply_row(r: MasterRow, d: dict, valid_materials: set[int]):
    for f in ROW_FIELDS:
        v = d.get(f)
        if f in INT_FIELDS:
            v = int(v or 0)
        elif f == "total_qty":
            v = int(v) if v not in (None, "") else None
        else:
            v = str(v or "").strip()
        setattr(r, f, v)
    if r.pack_type not in PACK_TYPES:
        raise HTTPException(400, f"包裝種類不正確：{r.pack_type}")
    if not r.spec or r.pcs_per_box <= 0:
        raise HTTPException(400, f"規格與每箱支數必填（{r.spec}）")
    if r.pack_type == "散裝":
        r.pcs_per_pack = r.packs_per_box = 0
    elif r.pcs_per_pack <= 0:
        raise HTTPException(400, f"{r.spec} 每袋/盒支數必須大於 0")
    elif r.packs_per_box <= 0 or r.pcs_per_pack * r.packs_per_box != r.pcs_per_box:
        # 袋裝、盒裝：每箱支數 = 每袋盒支數 × 每箱袋盒數（例如 100 支/袋 × 25 袋 = 2,500 支/箱）
        raise HTTPException(400, f"{r.spec} {r.pack_type}：每袋/盒 {r.pcs_per_pack:,} 支 × 每箱 {r.packs_per_box:,} 袋/盒"
                                 f" 應等於每箱支數 {r.pcs_per_box:,}")
    # 沿用相同（包材, 層級）的舊規則，避免先 INSERT 新的再 DELETE 舊的撞到唯一鍵
    old = {(x.material_id, x.level): x for x in r.rules}
    rules = {}
    for m in d.get("materials") or []:
        mid, level = m.get("material_id"), m.get("level")
        if mid not in valid_materials:
            raise HTTPException(400, f"{r.spec} 有包材尚未對應")
        if level not in ("pack", "box", "pallet") or (mid, level) in rules:
            continue
        rule = old.get((mid, level)) or MasterRowMaterial(material_id=mid, level=level)
        rule.qty_per = max(1, int(m.get("qty_per") or 1))
        rules[(mid, level)] = rule
    r.rules = list(rules.values())


def _save(db: Session, s: MasterSheet, body: dict, user: User):
    sh = body.get("sheet") or {}
    s.name = str(sh.get("name") or "").strip()
    s.note = str(sh.get("note") or "")
    if not s.name:
        raise HTTPException(400, "請填寫總表名稱")
    if not db.get(Customer, sh.get("customer_id") or 0):
        raise HTTPException(400, "請選擇客戶")
    s.customer_id = sh["customer_id"]
    valid = set(db.scalars(select(Material.id)))
    existing = {r.id: r for r in s.rows}
    keep = set()
    for d in body.get("rows") or []:
        r = existing.get(d.get("id")) if d.get("id") else None
        if r is None:
            r = MasterRow(sheet=s)
            db.add(r)
        _apply_row(r, d, valid)
        if r.id:
            keep.add(r.id)
    gone = set(existing) - keep
    if gone:
        if db.scalar(select(func.count()).select_from(PackingItem).where(PackingItem.master_row_id.in_(gone))):
            raise HTTPException(400, "已被包裝單使用的總表列不能刪除")
        for rid in gone:
            db.delete(existing[rid])


def sheet_of(db: Session, customer_id, exclude: int | None = None) -> MasterSheet | None:
    """每個客戶只有一份總表；回傳既有的那份。"""
    q = select(MasterSheet).where(MasterSheet.customer_id == (customer_id or 0))
    if exclude:
        q = q.where(MasterSheet.id != exclude)
    return db.scalar(q.order_by(MasterSheet.id))


def _norm(t) -> str:
    return "".join(str(t or "").split()).lower()


def _same_item(a: dict, b: dict) -> bool:
    """同一個品項、同一種包裝：規格、包裝種類、每袋/盒支數相同（忽略空白大小寫；100 支/袋和 250 支/盒是不同列），
    而且兩邊都有品項代碼時代碼相同；有一邊沒代碼才比品項說明（說明常被模型讀成不同的字，代碼比較可靠）。"""
    if (_norm(a.get("spec")), a.get("pack_type")) != (_norm(b.get("spec")), b.get("pack_type")):
        return False
    if a.get("pack_type") != "散裝" and int(a.get("pcs_per_pack") or 0) != int(b.get("pcs_per_pack") or 0):
        return False
    if _norm(a.get("item_code")) and _norm(b.get("item_code")):
        return _norm(a.get("item_code")) == _norm(b.get("item_code"))
    return _norm(a.get("item_desc")) == _norm(b.get("item_desc"))


# 同一個品項、同一種包裝，下面這些不一樣就算衝突，要使用者選
CONFLICT_FIELDS = {"packs_per_box": "每箱袋/盒數", "pcs_per_box": "每箱支數", "boxes_per_pallet": "每架箱數",
                   "total_qty": "總額", "materials": "耗用包材"}
LEVEL_UNIT = {"pack": "袋盒", "box": "箱", "pallet": "架"}


def _rules(d: dict) -> set:
    return {(m.get("material_id"), m.get("level"), max(1, int(m.get("qty_per") or 1))) for m in d.get("materials") or []}


def _diff(new: dict, old: dict) -> list[str]:
    out = []
    for f in ("packs_per_box", "pcs_per_box", "boxes_per_pallet"):
        if f == "packs_per_box" and new.get("pack_type") == "散裝":
            continue
        if int(new.get(f) or 0) != int(old.get(f) or 0):
            out.append(f)
    nt, ot = new.get("total_qty"), old.get("total_qty")
    if (None if nt in (None, "") else int(nt)) != ot:
        out.append("total_qty")  # 新的沒寫、原本有＝要問沿用原本的還是改成不限量
    if _rules(new) != _rules(old):
        out.append("materials")
    return out


def _show(d: dict, f: str, names: dict) -> str:
    if f == "materials":
        return "；".join(sorted(f"{names.get(mid, '?')} {q}/{LEVEL_UNIT.get(lv, lv)}" for mid, lv, q in _rules(d))) or "（無）"
    v = d.get(f)
    if v in (None, ""):
        return "不限量" if f == "total_qty" else "—"
    return f"{int(v):,}"


def _label(d: dict) -> str:
    pack = d.get("pack_type") or ""
    if pack != "散裝":
        pack += f" {int(d.get('pcs_per_pack') or 0):,} 支/{'袋' if pack == '袋裝' else '盒'}"
    return " ".join(str(x) for x in (d.get("spec"), d.get("item_code"), d.get("item_desc"), pack) if x)


def _as_dict(r: MasterRow) -> dict:
    return {**{f: getattr(r, f) for f in ROW_FIELDS},
            "materials": [{"material_id": x.material_id, "level": x.level, "qty_per": x.qty_per} for x in r.rules]}


def _merge(db: Session, s: MasterSheet, body: dict, user: User) -> dict:
    """把新辨識（或手動輸入）的列併入既有總表。
    完全相同的列略過；同品項同包裝但數字或包材不同＝衝突，要依 body["resolutions"]（{列索引: replace/replace_unlimited/keep/both}）處理，
    還沒選的衝突回傳 {"conflicts": [...]}，什麼都不寫。"""
    valid = set(db.scalars(select(Material.id)))
    names = dict(db.execute(select(Material.id, Material.name)).all())
    used = set(db.scalars(select(PackingItem.master_row_id).where(PackingItem.master_row_id.in_([r.id for r in s.rows]))))
    choices = {str(k): v for k, v in (body.get("resolutions") or {}).items()}
    olds = [(r, _as_dict(r)) for r in s.rows]
    plan, conflicts = [], []
    for i, d in enumerate(body.get("rows") or []):
        hit = next(((r, h) for r, h in olds if _same_item(d, h)), None)
        if not hit:
            plan.append(("add", d, None))
            continue
        r, h = hit
        diff = _diff(d, h)
        if not diff:
            plan.append(("skip", d, r))
        elif choices.get(str(i)) in ("replace", "replace_unlimited", "keep", "both"):
            plan.append((choices[str(i)], d, r))
        else:
            conflicts.append({"index": i, "label": _label(d), "used": r.id in used,
                              "blank_total": d.get("total_qty") in (None, "") and h.get("total_qty") is not None, "fields": [
                {"name": CONFLICT_FIELDS[f], "old": _show(h, f, names), "new": _show(d, f, names)} for f in diff]})
    if conflicts:
        return {"conflicts": conflicts}

    added, replaced, skipped, new_rows = 0, 0, [], []
    for choice, d, r in plan:
        if choice == "add" and any(_same_item(d, n) and not _diff(d, n) for n in new_rows):
            choice = "skip"  # 這次上傳裡自己重複（例如兩頁都有同一列）
        if choice in ("add", "both"):
            row = MasterRow(sheet=s)
            db.add(row)
            _apply_row(row, d, valid)
            new_rows.append(d)
            added += 1
        elif choice in ("replace", "replace_unlimited"):
            merged = dict(d)
            for f in ("item_code", "item_desc", "order_ref", "note"):
                if not str(merged.get(f) or "").strip():
                    merged[f] = getattr(r, f)
            if merged.get("total_qty") in (None, "") and choice == "replace":  # 這次沒寫總額：使用者選沿用原本的
                merged["total_qty"] = r.total_qty
            _apply_row(r, merged, valid)
            replaced += 1
        else:
            skipped.append(" ".join(str(x) for x in (d.get("spec"), d.get("item_desc"), d.get("pack_type")) if x))
    new_photos = [p for p in (body.get("sheet") or {}).get("photo_ids") or [] if db.get(Photo, p)]
    s.photo_ids = list(dict.fromkeys(list(s.photo_ids or []) + new_photos))
    db.flush()
    refreshed = [o.order_nos for o in refresh_items(db, s.rows, user.id)]
    audit(db, user.id, "併入總表", s.name, {"added": added, "replaced": replaced, "skipped": skipped, "refreshed": refreshed})
    return {"id": s.id, "added": added, "replaced": replaced, "skipped": skipped, "refreshed": refreshed}


@router.post("/api/master-sheets")
async def master_create(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    body = await request.json()
    exist = sheet_of(db, (body.get("sheet") or {}).get("customer_id"))
    if exist:
        if not body.get("merge"):
            return JSONResponse({"detail": f"這個客戶已經有總表「{exist.name}」", "exists": {
                "id": exist.id, "name": exist.name, "rows": len(exist.rows)}}, status_code=409)
        with db.no_autoflush:
            res = _merge(db, exist, body, user)
        if "conflicts" in res:
            db.rollback()
            return JSONResponse({"detail": f"有 {len(res['conflicts'])} 列跟「{exist.name}」裡的同一列不一樣，請選擇要怎麼處理",
                                 "conflicts": res["conflicts"]}, status_code=409)
        db.commit()
        return res
    photo_ids = [p for p in (body.get("sheet") or {}).get("photo_ids") or [] if db.get(Photo, p)]
    s = MasterSheet(customer_id=0, name="", photo_ids=photo_ids, created_by=user.id)
    with db.no_autoflush:
        _save(db, s, body, user)
    db.add(s)
    db.flush()
    audit(db, user.id, "新增總表", s.name, {"rows": len(s.rows)})
    db.commit()
    return {"id": s.id}


@router.put("/api/master-sheets/{sid}")
async def master_update(sid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(MasterSheet, sid)
    if not s:
        raise HTTPException(404)
    body = await request.json()
    other = sheet_of(db, (body.get("sheet") or {}).get("customer_id"), exclude=s.id)
    if other:
        raise HTTPException(400, f"這個客戶已經有總表「{other.name}」，一個客戶只能有一份總表")
    with db.no_autoflush:
        _save(db, s, body, user)
    db.flush()
    refreshed = [o.order_nos for o in refresh_items(db, s.rows, user.id)]  # 用到這些列、還沒出貨的包裝單跟著重算
    audit(db, user.id, "修改總表", s.name, {"rows": body.get("rows"), "refreshed": refreshed})
    db.commit()
    return {"id": s.id, "refreshed": refreshed}


@router.get("/api/customers/{cid}/master-rows")
def customer_rows(cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(MasterRow).join(MasterSheet).where(MasterSheet.customer_id == cid)
                      .order_by(MasterSheet.id, MasterRow.id)).all()
    return [{"id": r.id, "label": f"[{r.sheet.name}] {r.label}", "sheet_id": r.sheet_id, "pack_type": r.pack_type,
             "pcs_per_pack": r.pcs_per_pack} for r in rows]


@router.get("/masters/{sid}/export")
def master_export(sid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(MasterSheet, sid)
    rows = []
    for r in s.rows:
        total = r.total_qty
        rows.append([r.spec, r.item_code, r.item_desc, r.pack_type, r.pcs_per_pack, r.packs_per_box, r.pcs_per_box,
                     r.boxes_per_pallet, r.pcs_per_box * r.boxes_per_pallet,
                     "；".join(f"{x.material.name} {x.qty_per}/{ {'pack': '袋盒', 'box': '箱', 'pallet': '架'}[x.level] }" for x in r.rules),
                     total - r.shipped_qty - r.reserved_qty if total is not None else "不限量",
                     total - r.shipped_qty if total is not None else "不限量", total if total is not None else "不限量",
                     r.reserved_qty, r.shipped_qty, r.order_ref, r.note])
    return excel.xlsx_response(f"總表_{s.name}", [
        "規格", "品項代碼", "品項說明", "包裝種類", "支/袋盒", "袋盒/箱", "支/箱", "箱/架", "支/架", "耗用包材",
        "預扣後", "剩餘量", "總額", "預扣", "已出貨", "訂單號碼", "備註"], rows)


# ---- 料件 ----
def _parts(db: Session):
    return db.execute(
        select(Customer.code, MasterRow.spec, MasterRow.item_code, MasterRow.item_desc, *progress.COLUMNS)
        .join(MasterSheet, MasterRow.sheet_id == MasterSheet.id).join(Customer, MasterSheet.customer_id == Customer.id)
        .group_by(Customer.code, MasterRow.spec, MasterRow.item_code, MasterRow.item_desc)
        .order_by(Customer.code, MasterRow.spec, MasterRow.item_code)).all()


def _part_view(p):
    code, spec, item_code, item_desc, *cols = p
    return {"customer": code, "spec": spec, "item_code": item_code, "item_desc": item_desc, **progress.view(*cols)}


@router.get("/parts")
def parts_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "parts.html", user, parts=[_part_view(p) for p in _parts(db)])


@router.get("/parts/export")
def parts_export(user: User = Depends(current_user), db: Session = Depends(get_db)):
    def lim(v):  # 沒有總額＝不限量
        return v if v is not None else "不限量"
    rows = [[p["customer"], p["spec"], p["item_code"], p["item_desc"], lim(p["after"]), lim(p["remain"]), lim(p["total"]),
             p["reserved"] + p["unl_reserved"], p["shipped"] + p["unl_shipped"]] for p in map(_part_view, _parts(db))]
    return excel.xlsx_response("料件庫存", ["客戶", "規格", "品項代碼", "品項說明", "預扣後", "剩餘量", "總額", "預扣", "已出貨"], rows)
