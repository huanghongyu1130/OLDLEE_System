import pytest

from app.models import (
    Customer, Material, MasterRow, MasterRowMaterial, MasterSheet, PackingItem, PackingOrder,
)
from app.services import inventory as inv


def setup_l3(db):
    bag = Material(name="小袋 20x25", category="小袋", stock_qty=10000)
    carton = Material(name="外箱 27x27x16", category="外箱", stock_qty=2000)
    pallet = Material(name="棧板 105x102", category="棧板", stock_qty=50)
    label = Material(name="外箱標籤", category="附屬耗材", stock_qty=5000)
    db.add_all([bag, carton, pallet, label])
    db.flush()
    cust = Customer(code="L3", default_pallet_id=pallet.id)
    db.add(cust)
    db.flush()
    sheet = MasterSheet(customer_id=cust.id, name="L3 總表")
    db.add(sheet)
    db.flush()
    # #10-14 x 1-1/2" 250 支/袋、8 袋/箱 = 2000 支/箱、48 箱/架
    row = MasterRow(sheet_id=sheet.id, spec="#10-14 X 1-1/2\"", item_code="10112MD1B", pack_type="袋裝",
                    pcs_per_pack=250, packs_per_box=8, pcs_per_box=2000, boxes_per_pallet=48,
                    total_qty=3_000_000)
    row.rules = [MasterRowMaterial(material_id=bag.id, level="pack", qty_per=1),
                 MasterRowMaterial(material_id=carton.id, level="box", qty_per=1),
                 MasterRowMaterial(material_id=label.id, level="box", qty_per=2),
                 MasterRowMaterial(material_id=pallet.id, level="pallet", qty_per=1)]
    db.add(row)
    db.flush()
    order = PackingOrder(customer_id=cust.id, sheet_no="K2611052", vendor_code="TQC-L3-7970")
    item = PackingItem(order_no="MV609037", line_no="0010", qty=2_000_000, master_row_id=row.id)
    order.items.append(item)
    db.add(order)
    db.flush()
    inv.fill_item(item, row)
    db.flush()
    return dict(bag=bag, carton=carton, pallet=pallet, label=label, row=row, order=order, item=item)


def test_counts_bag():
    row = MasterRow(pack_type="袋裝", pcs_per_pack=250, pcs_per_box=2000, boxes_per_pallet=48)
    # 2,000,000 支 → 8000 袋 → 1000 箱 → 20.8 架進位 21
    assert inv.compute_counts(row, 2_000_000) == {"packs": 8000, "boxes": 1000, "pallets": 21}


def test_counts_bulk_u2():
    # U2 散裝 13,000 支/箱，1,664 MPCS → 128 箱 → 3 架
    row = MasterRow(pack_type="散裝", pcs_per_pack=0, pcs_per_box=13000, boxes_per_pallet=48)
    assert inv.compute_counts(row, 1_664_000) == {"packs": 0, "boxes": 128, "pallets": 3}


def test_counts_round_up_partial():
    row = MasterRow(pack_type="袋裝", pcs_per_pack=250, pcs_per_box=2000, boxes_per_pallet=48)
    assert inv.compute_counts(row, 2001) == {"packs": 9, "boxes": 2, "pallets": 1}


def test_planned_materials(db):
    s = setup_l3(db)
    planned = {m.material_id: m.planned_qty for m in s["item"].materials}
    assert planned == {s["bag"].id: 8000, s["carton"].id: 1000, s["label"].id: 2000, s["pallet"].id: 21}


def test_full_flow_sell(db):
    s = setup_l3(db)
    o = s["order"]
    inv.advance(db, o, None)  # 待轉
    inv.advance(db, o, None)  # 製作 → 預扣
    assert (s["bag"].stock_qty, s["bag"].reserved_qty) == (10000, 8000)
    assert s["row"].reserved_qty == 2_000_000
    inv.advance(db, o, None)  # 待出貨
    with pytest.raises(inv.FlowError):
        inv.advance(db, o, None)  # 出貨沒給結果
    inv.advance(db, o, None, result="銷單")
    assert o.status == "已出貨"
    assert (s["bag"].stock_qty, s["bag"].reserved_qty) == (2000, 0)
    assert (s["pallet"].stock_qty, s["pallet"].reserved_qty) == (29, 0)
    assert (s["row"].reserved_qty, s["row"].shipped_qty) == (0, 2_000_000)
    db.flush()
    db.refresh(o)
    assert [lg.to_status for lg in o.logs] == ["待轉", "製作", "待出貨", "已出貨"]


def test_overweight_return(db):
    s = setup_l3(db)
    o = s["order"]
    for _ in range(3):
        inv.advance(db, o, None)
    bag_pm = next(m for m in s["item"].materials if m.material_id == s["bag"].id)
    inv.advance(db, o, None, result="超重退板", returned_pallets=2, actual={bag_pm.id: 8010})
    # 每架 2000×48 = 96,000 支，退 2 板
    assert s["item"].shipped_qty == 2_000_000 - 192_000
    assert s["row"].shipped_qty == 1_808_000
    assert s["bag"].stock_qty == 10000 - 8010  # 實際用量
    assert s["bag"].reserved_qty == 0
    assert o.returned_pallets == 2


def test_overweight_requires_count(db):
    s = setup_l3(db)
    o = s["order"]
    for _ in range(3):
        inv.advance(db, o, None)
    with pytest.raises(inv.FlowError):
        inv.advance(db, o, None, result="超重退板", returned_pallets=0)


def test_overweight_cannot_exceed_pallets(db):
    s = setup_l3(db)
    o = s["order"]
    for _ in range(3):
        inv.advance(db, o, None)
    # 2,000,000 支 = 1000 箱 = 21 架
    with pytest.raises(inv.FlowError):
        inv.advance(db, o, None, result="超重退板", returned_pallets=22)
    assert o.status == "待出貨"


def test_rollback_from_making_requires_consumed(db):
    s = setup_l3(db)
    o = s["order"]
    inv.advance(db, o, None)
    inv.advance(db, o, None)  # 製作
    with pytest.raises(inv.FlowError):
        inv.rollback(db, o, None)
    inv.rollback(db, o, None, consumed={s["bag"].id: 300})
    assert o.status == "待轉"
    assert (s["bag"].stock_qty, s["bag"].reserved_qty) == (9700, 0)
    assert s["row"].reserved_qty == 0


def test_rollback_from_shipped_restores(db):
    s = setup_l3(db)
    o = s["order"]
    for _ in range(3):
        inv.advance(db, o, None)
    inv.advance(db, o, None, result="銷單")
    inv.rollback(db, o, None)
    assert o.status == "待出貨"
    assert (s["bag"].stock_qty, s["bag"].reserved_qty) == (10000, 8000)
    assert (s["row"].reserved_qty, s["row"].shipped_qty) == (2_000_000, 0)
    assert o.result == ""


def _planned(item):
    return {m.material.name: m.planned_qty for m in item.materials}


def test_refresh_after_master_change(db):
    """總表列改了包材規則或箱架數：還沒預扣的包裝單直接重算；已預扣的同步調整預扣量；已出貨的不動。"""
    s = setup_l3(db)
    row, order, item = s["row"], s["order"], s["item"]
    # 2,000,000 支：8,000 袋、1,000 箱、21 架；標籤每箱 2 張
    assert _planned(item)["外箱標籤"] == 2000 and item.pallets == 21

    shipped = PackingOrder(customer_id=order.customer_id, sheet_no="K0", status="已出貨")
    old_item = PackingItem(order_no="MV0", qty=2000, master_row_id=row.id)
    shipped.items.append(old_item)
    db.add(shipped)
    db.flush()
    inv.fill_item(old_item, row)
    db.flush()

    # 標籤改成每箱 3 張、每架改 40 箱、拿掉棧板
    row.boxes_per_pallet = 40
    row.rules = [r for r in row.rules if r.material_id != s["pallet"].id]
    next(r for r in row.rules if r.material_id == s["label"].id).qty_per = 3
    db.flush()
    changed = inv.refresh_items(db, [row], user_id=None)
    assert changed == [order]
    assert item.pallets == 25
    assert _planned(item) == {"小袋 20x25": 8000, "外箱 27x27x16": 1000, "外箱標籤": 3000}
    assert _planned(old_item)["外箱標籤"] == 2       # 已出貨的單不動
    assert inv.refresh_items(db, [row], user_id=None) == []  # 沒有差異就不重算

    # 推到製作（預扣），再改規則：預扣量跟著調整
    inv.advance(db, order, None)
    inv.advance(db, order, None)
    assert s["label"].reserved_qty == 3000
    next(r for r in row.rules if r.material_id == s["label"].id).qty_per = 1
    db.flush()
    assert inv.refresh_items(db, [row], user_id=None) == [order]
    assert s["label"].reserved_qty == 1000 and _planned(item)["外箱標籤"] == 1000
    # 出貨時扣的是新的計畫用量，預扣量歸零
    inv.advance(db, order, None)
    inv.advance(db, order, None, result="銷單")
    assert s["label"].reserved_qty == 0 and s["label"].stock_qty == 5000 - 1000
