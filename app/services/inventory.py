"""計算與庫存邏輯（SPEC §4、§5）。所有函式只改 session，不 commit。"""
from math import ceil

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    STATUSES, AuditLog, Material, MaterialTxn, MasterRow, PackingItem, PackingItemMaterial,
    PackingOrder, StatusLog,
)


class FlowError(Exception):
    pass


def compute_counts(row: MasterRow, qty: int) -> dict:
    """數量 qty（支）→ 袋/盒數、箱數、架數。零頭一律進位（暫定）。"""
    packs = ceil(qty / row.pcs_per_pack) if row.pack_type != "散裝" and row.pcs_per_pack else 0
    boxes = ceil(qty / row.pcs_per_box) if row.pcs_per_box else 0
    pallets = ceil(boxes / row.boxes_per_pallet) if row.boxes_per_pallet else 0
    return {"packs": packs, "boxes": boxes, "pallets": pallets}


def compute_materials(row: MasterRow, counts: dict) -> dict[int, int]:
    """依總表列的耗用規則算出各包材用量 {material_id: qty}。"""
    level_count = {"pack": counts["packs"], "box": counts["boxes"], "pallet": counts["pallets"]}
    need: dict[int, int] = {}
    for rule in row.rules:
        need[rule.material_id] = need.get(rule.material_id, 0) + level_count[rule.level] * rule.qty_per
    return need


def row_left(row: MasterRow) -> int | None:
    """總表列還能排的量＝總額－已出貨－預扣；總額沒填＝不限量回傳 None。"""
    return None if row.total_qty is None else row.total_qty - row.shipped_qty - row.reserved_qty


def over_remaining(order: PackingOrder) -> dict[int, tuple[int, int]]:
    """還沒預扣（進單／待轉）的包裝單，各項次超過總表剩餘量多少：{item.id: (剩餘, 超過)}，沒超過的不列。"""
    out, used = {}, {}
    for it in order.items:
        row = it.master_row
        if not row or row.total_qty is None:
            continue
        left = row_left(row) - used.get(row.id, 0)
        used[row.id] = used.get(row.id, 0) + it.qty
        if it.qty > left:
            out[it.id] = (left, it.qty - left)
    return out


def fill_item(item: PackingItem, row: MasterRow) -> None:
    """依總表列重新計算項次的數量與包材計畫用量。"""
    item.master_row = row
    c = compute_counts(row, item.qty)
    item.packs, item.boxes, item.pallets = c["packs"], c["boxes"], c["pallets"]
    item.materials.clear()
    for mid, q in compute_materials(row, c).items():
        item.materials.append(PackingItemMaterial(material_id=mid, planned_qty=q, actual_qty=q))


def refresh_items(db: Session, rows: list[MasterRow], user_id: int | None) -> list[PackingOrder]:
    """總表列改了以後，用到它的包裝單依新的總表重算袋盒/箱/架數與包材計畫用量，回傳有變動的包裝單。
    已出貨的不動（紀錄要照當時扣的）；再出貨的批次本來就不算包材，也不動。
    已預扣（製作、待出貨）的單，包材預扣量跟著補扣或釋放差額。"""
    row_ids = [r.id for r in rows if r.id]
    if not row_ids:
        return []
    items = db.scalars(select(PackingItem).join(PackingOrder).where(
        PackingItem.master_row_id.in_(row_ids), PackingOrder.status != "已出貨", PackingOrder.parent_id.is_(None))
        .order_by(PackingItem.id)).all()
    changed: dict[int, PackingOrder] = {}
    for it in items:
        row, order = it.master_row, it.order
        c = compute_counts(row, it.qty)
        need = compute_materials(row, c)
        before: dict[int, int] = {}
        for m in it.materials:
            before[m.material_id] = before.get(m.material_id, 0) + m.planned_qty
        if (it.packs, it.boxes, it.pallets) == (c["packs"], c["boxes"], c["pallets"]) and before == need \
                and (it.pack_type, it.pcs_per_pack) == (row.pack_type, row.pcs_per_pack):
            continue
        if order.status in ("製作", "待出貨"):
            for mid in sorted(set(before) | set(need)):
                d = need.get(mid, 0) - before.get(mid, 0)
                if d:
                    _txn(db, db.get(Material, mid), "預扣" if d > 0 else "釋放", reserved=d, order=order,
                         user_id=user_id, note="總表修改，重算計畫用量")
        it.pack_type, it.pcs_per_pack = row.pack_type, row.pcs_per_pack
        fill_item(it, row)
        changed[order.id] = order
    db.flush()
    return list(changed.values())


def audit(db: Session, user_id: int | None, action: str, target: str = "", detail: dict | None = None):
    db.add(AuditLog(user_id=user_id, action=action, target=target, detail=detail))


def _txn(db, mat: Material, kind, stock=0, reserved=0, order=None, user_id=None, note=""):
    mat.stock_qty += stock
    mat.reserved_qty += reserved
    db.add(MaterialTxn(material_id=mat.id, kind=kind, stock_delta=stock, reserved_delta=reserved,
                       packing_order_id=order.id if order else None, user_id=user_id, note=note))


def adjust_material(db: Session, mat: Material, delta: int, kind: str, user_id: int | None, note: str = ""):
    _txn(db, mat, kind, stock=delta, user_id=user_id, note=note)


def _reserve(db, order: PackingOrder, user_id, sign: int):
    kind = "預扣" if sign > 0 else "釋放"
    for item in order.items:
        item.master_row.reserved_qty += sign * item.qty
        for m in item.materials:
            _txn(db, m.material, kind, reserved=sign * m.planned_qty, order=order, user_id=user_id)


def _ship(db, order: PackingOrder, user_id, sign: int):
    """sign=+1 正式扣除；-1 沖回。"""
    for item in order.items:
        row = item.master_row
        row.reserved_qty -= sign * item.qty
        row.shipped_qty += sign * item.shipped_qty
        for m in item.materials:
            _txn(db, m.material, "出貨扣除" if sign > 0 else "沖回出貨",
                 stock=-sign * m.actual_qty, reserved=-sign * m.planned_qty, order=order, user_id=user_id)


def log_status(db, order, frm, to, user_id, note=""):
    order.status = to
    db.add(StatusLog(order_id=order.id, from_status=frm, to_status=to, user_id=user_id, note=note))


def advance(db: Session, order: PackingOrder, user_id: int | None, *, result: str = "",
            returned_pallets: int = 0, actual: dict[int, int] | None = None, note: str = "") -> None:
    """往前推一步。進入「已出貨」時必須給 result；actual 為 {PackingItemMaterial.id: 實際用量}。"""
    idx = STATUSES.index(order.status)
    if idx == len(STATUSES) - 1:
        raise FlowError("已出貨，無法再往前")
    to = STATUSES[idx + 1]
    if to == "製作":
        _reserve(db, order, user_id, +1)
    elif to == "已出貨":
        if result not in ("銷單", "超重退板"):
            raise FlowError("出貨必須選擇結果：銷單或超重退板")
        if result == "超重退板" and returned_pallets <= 0:
            raise FlowError("超重退板必須填寫退回板數")
        total_pallets = sum(it.pallets for it in order.items)
        if result == "超重退板" and returned_pallets > total_pallets:
            raise FlowError(f"退回板數不能超過這張單的 {total_pallets} 板")
        order.result = result
        order.returned_pallets = returned_pallets if result == "超重退板" else 0
        order.result_note = note
        _set_actual(order, actual)
        _set_shipped(order)
        _ship(db, order, user_id, +1)
    log_status(db, order, STATUSES[idx], to, user_id, note)


def next_batch_of(db: Session, order: PackingOrder) -> PackingOrder | None:
    return db.scalar(select(PackingOrder).where(PackingOrder.parent_id == order.id))


def reship(db: Session, order: PackingOrder, user_id: int | None, note: str = "") -> PackingOrder:
    """超重退板退回的板沿用原單號再出貨：建立下一批，項次數量是沒出貨的支數，直接進「待出貨」。
    板子已經包好，不再算包材；料件重新預扣，出貨時再正式扣。"""
    if order.status != "已出貨" or order.result != "超重退板":
        raise FlowError("只有「超重退板」的包裝單可以把退回的板再出貨")
    if (nxt := next_batch_of(db, order)):
        raise FlowError(f"退回的板已經建立第 {nxt.batch_no} 批")
    new = PackingOrder(customer_id=order.customer_id, sheet_no=order.sheet_no, sheet_date=order.sheet_date,
                       vendor_code=order.vendor_code, photo_id=order.photo_id, created_by=user_id,
                       batch_no=order.batch_no + 1, parent_id=order.id)
    for it in order.items:
        left = it.qty - it.shipped_qty
        if left <= 0:
            continue
        row = it.master_row
        c = compute_counts(row, left)
        new.items.append(PackingItem(order_no=it.order_no, line_no=it.line_no, spec=it.spec, cust_part=it.cust_part,
                                     description=it.description, qty=left, pack_type=it.pack_type,
                                     pcs_per_pack=it.pcs_per_pack, delivery_date=it.delivery_date, master_row=row,
                                     packs=c["packs"], boxes=c["boxes"], pallets=c["pallets"]))
        row.reserved_qty += left
    if not new.items:
        raise FlowError("這張單沒有退回的數量")
    db.add(new)
    db.flush()
    log_status(db, new, "", "待出貨", user_id,
               note or f"上一批超重退 {order.returned_pallets} 板，退回的板再出貨")
    return new


def rollback(db: Session, order: PackingOrder, user_id: int | None, *,
             consumed: dict[int, int] | None = None, note: str = "") -> None:
    """往回退一步。製作→待轉 時 consumed 為 {material_id: 已消耗量}（必填，可為 0）。"""
    idx = STATUSES.index(order.status)
    if idx == 0:
        raise FlowError("進單無法再往回")
    if order.status == "已出貨" and (nxt := next_batch_of(db, order)):
        raise FlowError(f"退回的板已經建立第 {nxt.batch_no} 批，要先把那一批退回到「待轉」並刪除，才能退回這張")
    frm, to = order.status, STATUSES[idx - 1]
    if frm == "製作":
        if consumed is None:
            raise FlowError("退回待轉時必須填寫已消耗的包材")
        _reserve(db, order, user_id, -1)
        for mid, q in consumed.items():
            if q:
                mat = db.get(Material, mid)
                _txn(db, mat, "退回消耗", stock=-q, order=order, user_id=user_id, note=note)
    elif frm == "已出貨":
        _ship(db, order, user_id, -1)
        order.result, order.returned_pallets = "", 0
        for item in order.items:
            item.shipped_qty = 0
    log_status(db, order, frm, to, user_id, note or "往回退")


def _set_actual(order: PackingOrder, actual: dict[int, int] | None):
    for item in order.items:
        for m in item.materials:
            m.actual_qty = actual.get(m.id, m.planned_qty) if actual else m.planned_qty


def _set_shipped(order: PackingOrder):
    """銷單：全數出貨。超重退板：從最後一個項次開始扣掉退回板的支數。"""
    for item in order.items:
        item.shipped_qty = item.qty
    if order.result != "超重退板":
        return
    left = order.returned_pallets
    for item in reversed(order.items):
        if left <= 0:
            break
        row = item.master_row
        per_pallet = row.pcs_per_box * row.boxes_per_pallet
        take = min(left, item.pallets)
        item.shipped_qty = max(0, item.qty - take * per_pallet)
        left -= take
