"""拍照上傳 → LLM 辨識 → 核對頁。"""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user
from app.db import get_db
from app.models import Customer, Material, MasterRow, MasterSheet, Photo, User
from app.routes.masters import editor_context, sheet_of
from app.routes.materials import customer_dict
from app.services import llm, photos, recognize
from app.services.inventory import audit
from app.web import render

router = APIRouter()


@router.get("/upload")
def upload_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    sheets = {s.customer_id: {"id": s.id, "name": s.name, "rows": len(s.rows)}
              for s in db.scalars(select(MasterSheet).order_by(MasterSheet.id.desc()))}
    return render(request, "upload.html", user, customers=db.scalars(select(Customer).order_by(Customer.code)).all(),
                  sheets=sheets, flash=request.query_params.get("msg"), flash_kind=request.query_params.get("kind"))


def _save_photos(db, files: list[UploadFile], kind: str, user: User) -> list[Photo]:
    out = []
    for f in files:
        data = f.file.read()
        if not data:
            continue
        p = Photo(kind=kind, path=photos.save_upload(data, f.filename or "photo.jpg"),
                  original_name=f.filename or "", uploaded_by=user.id)
        db.add(p)
        out.append(p)
    if not out:
        raise HTTPException(400, "沒有收到照片")
    db.flush()
    return out


# ---- 總表 ----
@router.post("/upload/master")
def upload_master(customer_id: int = Form(...), files: list[UploadFile] = File(...), merge: str = Form(""),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    cust = db.get(Customer, customer_id)
    if not cust:
        return RedirectResponse("/upload?kind=bad&msg=請先選擇客戶", status_code=303)
    exist = sheet_of(db, cust.id)
    if exist and not merge:
        return RedirectResponse(f"/upload?kind=bad&msg={cust.code} 已經有總表「{exist.name}」，要併入請在上傳時選「併入」",
                                status_code=303)
    ps = _save_photos(db, files, "master", user)
    mats = db.scalars(select(Material).where(Material.active)).all()
    try:
        res = recognize.recognize_master([photos.to_data_url(p.path) for p in ps], cust, mats)
        error = ""
    except llm.LLMError as e:
        res, error = {"raw": None, "rows": [], "warnings": []}, str(e)
    ps[0].llm_raw = {"photo_ids": [p.id for p in ps], "customer_id": cust.id, "rows": res["rows"],
                     "merge_into": exist.id if exist else None,
                     "warnings": res["warnings"], "raw": res["raw"], "error": error}
    audit(db, user.id, "上傳總表照片", cust.code, {"photos": [p.id for p in ps], "error": error})
    db.commit()
    return RedirectResponse(f"/upload/master/{ps[0].id}", status_code=303)


@router.get("/upload/master/{pid}")
def review_master(pid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(Photo, pid)
    if not p or p.kind != "master" or not p.llm_raw:
        raise HTTPException(404)
    d = p.llm_raw
    cust = db.get(Customer, d["customer_id"])
    target = sheet_of(db, cust.id)  # 上傳後才有人建了總表，也一樣併入
    merge = {"id": target.id, "name": target.name, "rows": len(target.rows)} if target else None
    sheet = {"id": None, "name": target.name if target else f"{cust.code} 總表", "customer_id": cust.id,
             "photo_ids": d["photo_ids"], "note": "", "merge_into": merge}
    for r in d["rows"]:
        r["used"] = False
    ctx = editor_context(db, sheet, d["rows"], d["photo_ids"], warnings=d.get("warnings"), error=d.get("error"))
    title = f"核對總表辨識結果（將併入「{target.name}」）" if target else "核對總表辨識結果"
    return render(request, "master_edit.html", user, title=title, review=True, **ctx)


# ---- 包裝單 ----
def _packing_result(db, photo: Photo, cust: Customer) -> dict:
    """客戶由使用者上傳前選定；單上的廠商編號只拿來核對，不一致時提醒。"""
    try:
        res = recognize.recognize_packing(photos.to_data_url(photo.path))
    except llm.LLMError as e:
        return {"customer_id": cust.id, "header": {"sheet_no": "", "sheet_date": "", "vendor_code": "", "customer_code": cust.code},
                "items": [], "notes": "", "warnings": [], "raw": None, "error": str(e)}
    warnings = list(res["warnings"])
    if res["customer_code"] and res["customer_code"] != cust.code:
        warnings.insert(0, f"單上的廠商編號是 {res['vendor_code']}（{res['customer_code']}），跟選的客戶 {cust.code} 不同，請確認客戶有沒有選錯")
    error = ""
    rows = db.scalars(select(MasterRow).join(MasterSheet).where(MasterSheet.customer_id == cust.id)).all()
    try:
        recognize.match_rows(res["items"], rows)
    except llm.LLMError as e:
        error = f"對應總表列失敗：{e}"
    header = {k: res[k] for k in ("sheet_no", "sheet_date", "vendor_code")} | {"customer_code": cust.code}
    return {"customer_id": cust.id, "header": header, "items": res["items"], "notes": res["notes"],
            "warnings": warnings, "raw": res["raw"], "error": error}


@router.post("/upload/packing")
def upload_packing(customer_id: int = Form(...), file: UploadFile = File(...),
                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    cust = db.get(Customer, customer_id)
    if not cust:
        return RedirectResponse("/upload?kind=bad&msg=請先選擇客戶", status_code=303)
    p = _save_photos(db, [file], "packing", user)[0]
    p.llm_raw = _packing_result(db, p, cust)
    audit(db, user.id, "上傳包裝單照片", p.llm_raw["header"].get("sheet_no", ""),
          {"photo": p.id, "customer": cust.code, "error": p.llm_raw["error"]})
    db.commit()
    return RedirectResponse(f"/upload/packing/{p.id}", status_code=303)


def _review_packing(request, user, db, photo_id, d):
    init = {"photo_id": photo_id, "header": d["header"], "items": d["items"], "notes": d.get("notes", ""),
            "warnings": d.get("warnings", []), "error": d.get("error", ""),
            "customers": [customer_dict(c) for c in db.scalars(select(Customer).order_by(Customer.code))],
            "pallets": [{"id": m.id, "name": m.name} for m in db.scalars(
                select(Material).where(Material.category == "棧板", Material.active).order_by(Material.name))]}
    return render(request, "packing_review.html", user, init=init, photo_id=photo_id)


@router.get("/upload/packing/new")
def review_packing_blank(request: Request, customer_id: int | None = None, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    cust = db.get(Customer, customer_id) if customer_id else None
    d = {"header": {"sheet_no": "", "sheet_date": "", "vendor_code": "", "customer_code": cust.code if cust else ""}, "items": []}
    return _review_packing(request, user, db, None, d)


@router.get("/upload/packing/{pid}")
def review_packing(pid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(Photo, pid)
    if not p or p.kind != "packing" or not p.llm_raw:
        raise HTTPException(404)
    return _review_packing(request, user, db, p.id, p.llm_raw)


@router.post("/upload/packing/{pid}/retry")
def retry_packing(pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(Photo, pid)
    if not p or p.kind != "packing":
        raise HTTPException(404)
    old = p.llm_raw or {}
    cust = db.get(Customer, old.get("customer_id") or 0) or db.scalar(
        select(Customer).where(Customer.code == (old.get("header") or {}).get("customer_code", "")))
    if not cust:
        return RedirectResponse("/upload?kind=bad&msg=找不到這張包裝單的客戶，請重新上傳並選擇客戶", status_code=303)
    p.llm_raw = _packing_result(db, p, cust)
    db.commit()
    return RedirectResponse(f"/upload/packing/{p.id}", status_code=303)
