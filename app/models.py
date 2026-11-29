from datetime import date, datetime

from sqlalchemy import (
    JSON, BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# 包裝單狀態（依序）
STATUSES = ["進單", "待轉", "製作", "待出貨", "已出貨"]
RESULTS = ["銷單", "超重退板"]
PACK_TYPES = ["袋裝", "盒裝", "散裝"]
MATERIAL_CATEGORIES = ["小袋", "小盒", "外箱", "棧板", "附屬耗材"]
LEVELS = {"pack": "每袋/盒", "box": "每箱", "pallet": "每架"}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    display_name: Mapped[str] = mapped_column(String(50))
    password_hash: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Material(Base):
    __tablename__ = "materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    category: Mapped[str] = mapped_column(String(20))
    spec: Mapped[str] = mapped_column(String(200), default="")
    unit: Mapped[str] = mapped_column(String(20), default="個")
    stock_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    reserved_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    safety_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    @property
    def available(self) -> int:
        return self.stock_qty - self.reserved_qty


class MaterialTxn(Base):
    __tablename__ = "material_txns"
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    kind: Mapped[str] = mapped_column(String(20))  # 入庫/調整/預扣/釋放/出貨扣除/退回消耗/沖回出貨
    stock_delta: Mapped[int] = mapped_column(BigInteger, default=0)
    reserved_delta: Mapped[int] = mapped_column(BigInteger, default=0)
    packing_order_id: Mapped[int | None] = mapped_column(ForeignKey("packing_orders.id"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    material: Mapped[Material] = relationship()
    user: Mapped["User | None"] = relationship()


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(100), default="")
    default_pallet_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"))
    default_carton_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"))
    note: Mapped[str] = mapped_column(Text, default="")
    default_pallet: Mapped["Material | None"] = relationship(foreign_keys=[default_pallet_id])
    default_carton: Mapped["Material | None"] = relationship(foreign_keys=[default_carton_id])


class Photo(Base):
    __tablename__ = "photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # master / packing
    path: Mapped[str] = mapped_column(String(300))
    original_name: Mapped[str] = mapped_column(String(200), default="")
    llm_raw: Mapped[dict | None] = mapped_column(JSON)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MasterSheet(Base):
    __tablename__ = "master_sheets"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    name: Mapped[str] = mapped_column(String(200))
    photo_ids: Mapped[list] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    customer: Mapped[Customer] = relationship()
    rows: Mapped[list["MasterRow"]] = relationship(back_populates="sheet", order_by="MasterRow.id")


class MasterRow(Base):
    __tablename__ = "master_rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    sheet_id: Mapped[int] = mapped_column(ForeignKey("master_sheets.id"))
    spec: Mapped[str] = mapped_column(String(100))
    item_code: Mapped[str] = mapped_column(String(50), default="")
    item_desc: Mapped[str] = mapped_column(String(200), default="")
    pack_type: Mapped[str] = mapped_column(String(10))
    pcs_per_pack: Mapped[int] = mapped_column(Integer, default=0)  # 散裝為 0
    packs_per_box: Mapped[int] = mapped_column(Integer, default=0)
    pcs_per_box: Mapped[int] = mapped_column(Integer)
    boxes_per_pallet: Mapped[int] = mapped_column(Integer, default=48)
    total_qty: Mapped[int | None] = mapped_column(BigInteger)
    reserved_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    shipped_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    order_ref: Mapped[str] = mapped_column(String(100), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    sheet: Mapped[MasterSheet] = relationship(back_populates="rows")
    rules: Mapped[list["MasterRowMaterial"]] = relationship(
        back_populates="row", cascade="all, delete-orphan", order_by="MasterRowMaterial.id")

    @property
    def label(self) -> str:
        parts = [self.spec, self.item_code, self.item_desc, self.pack_type]
        if self.pcs_per_pack:
            parts.append(f"{self.pcs_per_pack}支/{'袋' if self.pack_type == '袋裝' else '盒'}")
        else:
            parts.append(f"{self.pcs_per_box}支/箱")
        return " ".join(p for p in parts if p)


class MasterRowMaterial(Base):
    __tablename__ = "master_row_materials"
    __table_args__ = (UniqueConstraint("row_id", "material_id", "level"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    row_id: Mapped[int] = mapped_column(ForeignKey("master_rows.id"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    level: Mapped[str] = mapped_column(String(10))  # pack / box / pallet
    qty_per: Mapped[int] = mapped_column(Integer, default=1)
    row: Mapped[MasterRow] = relationship(back_populates="rules")
    material: Mapped[Material] = relationship()


class PackingOrder(Base):
    __tablename__ = "packing_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    sheet_no: Mapped[str] = mapped_column(String(50), default="")
    sheet_date: Mapped[date | None] = mapped_column(Date)
    vendor_code: Mapped[str] = mapped_column(String(50), default="")
    status: Mapped[str] = mapped_column(String(10), default="進單")
    result: Mapped[str] = mapped_column(String(10), default="")
    returned_pallets: Mapped[int] = mapped_column(Integer, default=0)
    result_note: Mapped[str] = mapped_column(Text, default="")
    # 超重退板退回的板沿用原單號再出貨：第 2 批、第 3 批…，parent_id 指向上一批
    batch_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("packing_orders.id"))
    photo_id: Mapped[int | None] = mapped_column(ForeignKey("photos.id"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    customer: Mapped[Customer] = relationship()
    items: Mapped[list["PackingItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="PackingItem.line_no")
    logs: Mapped[list["StatusLog"]] = relationship(order_by="StatusLog.id")

    @property
    def order_nos(self) -> str:
        nos = ", ".join(sorted({i.order_no for i in self.items if i.order_no}))
        return f"{nos}（第 {self.batch_no} 批）" if self.batch_no > 1 else nos


class PackingItem(Base):
    __tablename__ = "packing_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("packing_orders.id"))
    order_no: Mapped[str] = mapped_column(String(50), default="")
    line_no: Mapped[str] = mapped_column(String(10), default="0010")
    spec: Mapped[str] = mapped_column(String(100), default="")
    cust_part: Mapped[str] = mapped_column(String(50), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    qty: Mapped[int] = mapped_column(BigInteger)  # 支
    pack_type: Mapped[str] = mapped_column(String(10), default="")
    pcs_per_pack: Mapped[int] = mapped_column(Integer, default=0)
    delivery_date: Mapped[date | None] = mapped_column(Date)
    master_row_id: Mapped[int] = mapped_column(ForeignKey("master_rows.id"))
    packs: Mapped[int] = mapped_column(Integer, default=0)
    boxes: Mapped[int] = mapped_column(Integer, default=0)
    pallets: Mapped[int] = mapped_column(Integer, default=0)
    shipped_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    order: Mapped[PackingOrder] = relationship(back_populates="items")
    master_row: Mapped[MasterRow] = relationship()
    materials: Mapped[list["PackingItemMaterial"]] = relationship(
        back_populates="item", cascade="all, delete-orphan", order_by="PackingItemMaterial.id")


class PackingItemMaterial(Base):
    __tablename__ = "packing_item_materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("packing_items.id"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    planned_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    actual_qty: Mapped[int] = mapped_column(BigInteger, default=0)
    item: Mapped[PackingItem] = relationship(back_populates="materials")
    material: Mapped[Material] = relationship()


class StatusLog(Base):
    __tablename__ = "status_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("packing_orders.id"))
    from_status: Mapped[str] = mapped_column(String(10), default="")
    to_status: Mapped[str] = mapped_column(String(10))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    user: Mapped["User | None"] = relationship()


class AppSetting(Base):
    """頁面上可改的系統設定（目前是 LLM 參數）；值留空代表沿用 .env。"""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(50))
    target: Mapped[str] = mapped_column(String(100), default="")
    detail: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    user: Mapped["User | None"] = relationship()


class LlmCall(Base):
    """每一次呼叫 AI（辨識、查詢、對應、測試連線）的結果與耗時，給後台監控用。"""
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    purpose: Mapped[str] = mapped_column(String(30))
    ok: Mapped[bool] = mapped_column(Boolean)
    ms: Mapped[int] = mapped_column(Integer)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
