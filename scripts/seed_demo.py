"""產生展示用範例資料（只給測試站用，會清空資料庫）。

全部透過系統自己的 API 建立，庫存扣帳、狀態紀錄、操作紀錄都和實際操作一致；
最後把各筆紀錄的時間改成「過去兩個多月陸續發生」，首頁和操作紀錄才看得出時間感。

用法（環境變數同測試站 .claude/launch.json 的 qa 設定）：
    python -m scripts.seed_demo
資料庫名稱必須含 qa 或 demo，避免誤清正式資料。
"""
import math
import random
import secrets
import sys
from datetime import date, datetime, time, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import config
from app.db import Base, SessionLocal, engine
from app.main import app
from app.models import Customer, Material, MasterRow, MasterSheet

rng = random.Random(20261121)
NOW = datetime.now().replace(second=0, microsecond=0)
STEPS = ["進單", "待轉", "製作", "待出貨", "已出貨"]


def roc(d: date) -> str:
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"


def at(days_ago: float, hour: float | None = None) -> datetime:
    """幾天前的上班時間（08:30～17:30）。"""
    d = (NOW - timedelta(days=days_ago)).date()
    h = hour if hour is not None else rng.uniform(8.5, 17.5)
    t = datetime.combine(d, time(int(h), int(h % 1 * 60)))
    return min(t, NOW - timedelta(minutes=rng.randint(20, 90)))  # 今天的事不能發生在未來


def office(t: datetime) -> datetime:
    """落在下班時間的事件挪到隔天上班時間。"""
    h = t.hour + t.minute / 60
    if h < 8.5:
        t = t.replace(hour=8, minute=30) + timedelta(minutes=rng.randint(0, 120))
    elif h > 17.5:
        t = (t + timedelta(days=1)).replace(hour=8, minute=30) + timedelta(minutes=rng.randint(0, 120))
    return t


# ---------- 基本資料 ----------
# (名稱, 分類, 規格, 單位, 期初庫存)
MATERIALS = [
    ("小袋 20x25cm", "小袋", "夾鏈袋 4mil", "個", 60000),
    ("小袋 20x30cm", "小袋", "夾鏈袋 4mil", "個", 15000),
    ("小袋 20x23cm", "小袋", "夾鏈袋 4mil", "個", 20000),
    ("小袋 7.6x12.7cm", "小袋", "夾鏈袋+吊掛孔 4mil", "個", 80000),
    ("小袋 15x15cm", "小袋", "夾鏈袋+吊掛孔 4mil", "個", 12000),
    ("小盒 9.2x5.8x12.7cm", "小盒", "白盒", "個", 6000),
    ("小盒 12.8x8.5x18cm", "小盒", "白盒", "個", 2500),
    ("小盒 13.5x9x9cm", "小盒", "白盒", "個", 3000),
    ("小盒 12.5x11x25cm", "小盒", "白盒", "個", 4200),
    ("外箱 27x27x16cm", "外箱", "五層空白牛皮", "個", 3500),
    ("外箱 27x27x20cm", "外箱", "五層空白牛皮", "個", 2500),
    ("外箱 27x27x25cm", "外箱", "五層空白牛皮", "個", 1400),
    ("棧板 114x89", "棧板", "美式二面開松木燻蒸", "塊", 90),
    ("棧板 105x102", "棧板", "松木燻蒸", "塊", 110),
    ("QR-code 黑白貼標", "附屬耗材", "", "張", 40000),
    ("Pancake 貼紙（綠）", "附屬耗材", "", "張", 2000),
    ("bit 小包", "附屬耗材", "", "包", 1500),
]
LOW = {"小袋 15x15cm", "小盒 12.5x11x25cm", "外箱 27x27x25cm", "棧板 114x89"}  # 展示「低於安全量」

# (代碼, 名稱, 預設棧板, 預設外箱, 廠商編號)
CUSTOMERS = [
    ("U2", "U2 客戶（美國）", "棧板 114x89", "外箱 27x27x16cm", "TQC-U2-77241"),
    ("L3", "L3 客戶", "棧板 105x102", "外箱 27x27x20cm", "TQC-L3-7970"),
    ("K7", "K7 客戶", "棧板 105x102", "外箱 27x27x16cm", "TQC-K7-5512"),
]


def R(spec, code, desc, pack, per_pack, packs, bag=None, carton=None, extras=(), per_box=0, note=""):
    """總表一列。散裝時 per_box 直接給每箱支數。"""
    return {"spec": spec, "item_code": code, "item_desc": desc, "pack_type": pack,
            "pcs_per_pack": 0 if pack == "散裝" else per_pack, "packs_per_box": 0 if pack == "散裝" else packs,
            "pcs_per_box": per_box if pack == "散裝" else per_pack * packs, "boxes_per_pallet": 48,
            "bag": bag, "carton": carton, "extras": list(extras), "note": note}


PANCAKE = [("bit 小包", "box", 1), ("Pancake 貼紙（綠）", "box", 1)]
PANCAKE_NOTE = "每箱放一袋 bit／外箱貼一張 Pancake 貼紙（綠）"
QR = [("QR-code 黑白貼標", "pack", 1)]

# (客戶, 總表名稱, 建立於幾天前, 列, 是否全部出完)；一個客戶只有一份總表
SHEETS = [
    ("U2", "U2 總表", 66, [
        R('#8 X 1/2"', "", "", "袋裝", 100, 100, "小袋 7.6x12.7cm", extras=QR),
        R('#8 X 1/2"', "", "", "盒裝", 1000, 10, "小盒 9.2x5.8x12.7cm", extras=QR),
        R('#8 X 1/2"', "", "", "散裝", 0, 0, per_box=13000),
        R('#8 X 1/2" 路銹寶', "", "", "袋裝", 75, 120, "小袋 7.6x12.7cm", extras=QR),
        R('#8 X 3/4"', "", "", "盒裝", 800, 10, "小盒 9.2x5.8x12.7cm", extras=QR),
        R('#10 X 1"', "", "", "盒裝", 1000, 6, "小盒 12.8x8.5x18cm", "外箱 27x27x20cm", QR),
        R('#10 X 1-1/2"', "", "", "袋裝", 100, 25, "小袋 15x15cm", extras=QR),
        R('#10 X 1-1/2"', "", "", "盒裝", 250, 8, "小盒 13.5x9x9cm", "外箱 27x27x20cm", QR),
        R('#10 X 1-1/2" 穿華司', "", "", "盒裝", 1000, 4, "小盒 12.5x11x25cm", "外箱 27x27x25cm", QR),
        R('#10 X 1-1/2" 穿華司', "", "", "散裝", 0, 0, per_box=3500),
        R('#10 X 2"', "", "", "盒裝", 1000, 4, "小盒 12.5x11x25cm", "外箱 27x27x25cm", QR),
        R('#12 X 3"', "", "", "散裝", 0, 0, per_box=1400),
    ], False),
    ("L3", "L3 總表", 78, [
        R('#14 x 1"', "141FG1B", "黑鐵尖尾", "袋裝", 250, 8, "小袋 20x25cm"),
        R('#14 x 2"', "142FG1B", "黑鐵尖尾", "袋裝", 250, 4, "小袋 20x30cm"),
        R('#12-14 x 3/4"', "121434SD1B", "黑鐵鑽尾", "袋裝", 250, 10, "小袋 20x25cm"),
        R('#12-14 x 2"', "12142SD1B", "黑鐵鑽尾", "袋裝", 250, 6, "小袋 20x25cm"),
        R('1/4-14 x 7/8"', "141478SD1B", "黑鐵鑽尾", "袋裝", 250, 10, "小袋 20x25cm"),
        R('#12-14 x 3/4"', "121434CH1B", "黑鐵突緣鑽尾", "袋裝", 250, 10, "小袋 20x25cm"),
        R('1/4-14 x 7/8"', "141478CH1B", "黑鐵突緣鑽尾", "袋裝", 250, 10, "小袋 20x25cm"),
        R('#10 x 1"', "101PH", "黑鐵PANCAKE", "袋裝", 250, 20, "小袋 20x23cm", extras=PANCAKE, note=PANCAKE_NOTE),
        R('#10-14 X 1-1/2"', "10112PC1B", "不鏽鋼蓋帽", "袋裝", 250, 10, "小袋 20x25cm"),
        R('#10-15 X 1-1/2"', "10112PZ1B", "鋅錠蓋帽", "袋裝", 250, 8, "小袋 20x30cm"),
    ], False),
    ("K7", "K7 總表", 36, [
        R('#6 x 1"', "61DW1B", "細牙石膏板螺絲", "袋裝", 500, 10, "小袋 20x25cm"),
        R('#6 x 1-1/4"', "6114DW1B", "細牙石膏板螺絲", "袋裝", 500, 8, "小袋 20x30cm"),
        R('#8 x 1-1/4"', "8114WD1B", "木工螺絲", "盒裝", 500, 10, "小盒 9.2x5.8x12.7cm"),
        R('#8 x 2"', "82WD1B", "木工螺絲", "散裝", 0, 0, per_box=6000),
    ], False),
]

# 每張總表開幾張包裝單：(張數, 最早幾天前, 最晚幾天前)
ORDER_PLAN = {0: (10, 60, 0.3), 1: (13, 74, 0.2), 2: (5, 32, 1.5)}
ORDER_PREFIX = {"U2": "MA605", "L3": "MV609", "K7": "KS512"}
GAPS = {"待轉": (0.3, 1.5), "製作": (0.8, 3), "待出貨": (1.5, 4), "已出貨": (0.8, 2.5)}


class Seeder:
    def __init__(self):
        self.last = {}
        self.clients = {}
        self.mat = {}

    # ---- 時間 ----
    def mark(self):
        with engine.connect() as c:
            for t in ("audit_logs", "status_logs", "material_txns", "packing_orders", "master_sheets"):
                self.last[t] = c.execute(text(f"select coalesce(max(id), 0) from {t}")).scalar()

    def stamp(self, when: datetime):
        """把上次 mark 之後新增的紀錄時間改成 when。"""
        with engine.begin() as c:
            for t, last in self.last.items():
                c.execute(text(f"update {t} set created_at = :w where id > :i"), {"w": when, "i": last})
        self.mark()

    # ---- 帳號 ----
    def login(self, username, password):
        c = TestClient(app)
        r = c.post("/login", data={"username": username, "password": password}, follow_redirects=False)
        assert r.status_code == 303, f"{username} 登入失敗"
        return c

    def run(self):
        url = engine.url
        if not any(k in (url.database or "") for k in ("qa", "demo")):
            sys.exit(f"資料庫 {url.database} 名稱不含 qa 或 demo，為避免清掉正式資料，停止執行。")
        with TestClient(app):  # 啟動流程：建表、建管理員
            pass
        keep = {"users", "app_settings"}
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables if t.name not in keep)
        with engine.begin() as c:
            c.execute(text(f"truncate {tables} restart identity cascade"))
            c.execute(text("delete from users where username <> :u"), {"u": config.ADMIN_USERNAME})
        self.mark()

        admin = self.login(config.ADMIN_USERNAME, config.ADMIN_PASSWORD)
        staff = {"wang": "王小明（倉管）", "chen": "陳美玲（生管）", "lin": "林志豪（包裝組長）"}
        for u, name in staff.items():
            pw = secrets.token_urlsafe(12)  # 展示帳號，密碼不公開；要登入請到「帳號」頁重設
            admin.post("/users", data={"username": u, "display_name": name, "password": pw})
            self.clients[u] = self.login(u, pw)
        self.clients["admin"] = admin
        self.stamp(at(80, 9))

        self.base_data()
        events = self.plan()
        events.sort(key=lambda e: e[0])
        for when, fn in events:
            fn()
            self.stamp(when)
        self.safety()
        self.stamp(at(78, 11))  # 安全量是依最後庫存算的，但當作一開始就設好
        self.reorder_audit()
        self.report()

    def reorder_audit(self):
        """首頁「最近操作」依 id 排序；把操作紀錄依時間重新編號（沒有別的表參照它）。"""
        cols = ", ".join(c.name for c in Base.metadata.tables["audit_logs"].columns if c.name != "id")
        with engine.begin() as c:
            c.execute(text("create temp table a_tmp as select * from audit_logs"))
            c.execute(text("truncate audit_logs restart identity"))
            c.execute(text(f"insert into audit_logs ({cols}) select {cols} from a_tmp order by created_at, id"))
            c.execute(text("drop table a_tmp"))

    # ---- 包材與客戶 ----
    def base_data(self):
        admin, wang = self.clients["admin"], self.clients["wang"]
        for name, cat, spec, unit, _ in MATERIALS:
            admin.post("/materials", data={"name": name, "category": cat, "spec": spec, "unit": unit, "safety_qty": 0})
        with SessionLocal() as db:
            self.mat = {m.name: m for m in db.scalars(select(Material))}
        self.stamp(at(79, 10))
        for name, *_, qty in MATERIALS:
            wang.post(f"/materials/{self.mat[name].id}/stock", data={"kind": "入庫", "qty": qty, "note": "期初庫存"})
        self.stamp(at(79, 14))
        for code, name, pallet, carton, _ in CUSTOMERS:
            admin.post("/api/customers", json={"code": code, "name": name, "default_pallet_id": self.mat[pallet].id,
                                               "default_carton_id": self.mat[carton].id})
        self.stamp(at(79, 15))

    # ---- 總表與包裝單排程 ----
    def plan(self):
        events = []
        with SessionLocal() as db:
            cust = {c.code: c for c in db.scalars(select(Customer))}
        default = {c[0]: (c[2], c[3]) for c in CUSTOMERS}
        vendor = {c[0]: c[4] for c in CUSTOMERS}
        seq = {"sheet": 2611001, **{k: rng.randint(1, 5) * 10 for k in ORDER_PREFIX}}

        for si, (code, name, ago, rows, done) in enumerate(SHEETS):
            n, start, end = ORDER_PLAN[si]
            orders = []
            for k in range(n):
                created = start - (start - end) * (k / max(n - 1, 1)) ** 0.6 + rng.uniform(-1, 1)  # 越近越密
                created = max(created, 0.15)
                picks = rng.sample(range(len(rows)), k=min(len(rows), rng.choice([1, 1, 2, 2, 3])))
                items = []
                for ri in sorted(picks):
                    r = rows[ri]
                    pallets = rng.choice([1, 1, 2, 2, 3, 4]) if r["pack_type"] != "散裝" else rng.choice([1, 2])
                    extra_boxes = rng.choice([0, 0, 12, 24])
                    items.append((ri, (pallets * r["boxes_per_pallet"] + extra_boxes) * r["pcs_per_box"]))
                orders.append((created, items))
            # 總額：出完的總表剛好等於需求；其他依需求放大到整板
            demand = [0] * len(rows)
            for _, items in orders:
                for ri, q in items:
                    demand[ri] += q
            for ri, r in enumerate(rows):
                per_pallet = r["pcs_per_box"] * r["boxes_per_pallet"]
                r["total_qty"] = demand[ri] if done else (
                    math.ceil(demand[ri] * rng.uniform(1.3, 2.2) / per_pallet) * per_pallet if demand[ri]
                    else rng.randint(2, 6) * per_pallet)
            sheet_ref = {}
            events.append((at(ago, 10.5), lambda c=code, nm=name, rs=rows, ref=sheet_ref: self.make_sheet(cust[c], nm, rs, ref, default[c])))

            for created, items in orders:
                seq["sheet"] += 1
                seq[code] += rng.randint(1, 25)
                order = {"customer": cust[code].id, "sheet_no": f"K{seq['sheet']}", "vendor": vendor[code],
                         "order_no": f"{ORDER_PREFIX[code]}{seq[code]:03d}", "items": items, "rows": rows,
                         "ref": sheet_ref, "created": at(created), "id": None}
                events.append((order["created"], lambda o=order: self.make_order(o)))
                # 近兩週的單停在各種狀態，較舊的都出貨了；依序推進，超過現在也會停
                ago = (NOW - order["created"]).total_seconds() / 86400
                target = "已出貨" if ago > 14 or done else rng.choice(["進單", "待轉", "製作", "製作", "待出貨", "待出貨", "已出貨"])
                t = order["created"]
                rolled = False
                for to in STEPS[1:STEPS.index(target) + 1]:
                    t = office(t + timedelta(days=rng.uniform(*GAPS[to]) * (0.5 if ago < 6 else 1)))
                    if t > NOW - timedelta(hours=1):
                        break
                    if to == "已出貨":
                        overweight = rng.random() < 0.15 and sum(self.pallets(rows, items)) > 1
                        events.append((t, lambda o=order, ow=overweight: self.ship(o, ow)))
                    else:
                        events.append((t, lambda o=order: self.advance(o, "lin")))
                    if to == "製作" and not rolled and code == "U2" and rng.random() < 0.3:
                        # 偶爾退回待轉再重新製作，展示退回流程
                        rolled = True
                        t = office(t + timedelta(hours=rng.uniform(2, 6)))
                        events.append((t, lambda o=order: self.rollback(o)))
                        t = office(t + timedelta(days=rng.uniform(0.5, 1.5)))
                        events.append((t, lambda o=order: self.advance(o, "lin")))
        # 期間補貨
        for days, mats in ((47, {"小袋 20x25cm": 40000, "外箱 27x27x16cm": 1500, "外箱 27x27x20cm": 1200,
                                 "棧板 105x102": 60, "小盒 9.2x5.8x12.7cm": 4000}),
                           (19, {"小袋 7.6x12.7cm": 30000, "QR-code 黑白貼標": 20000, "小袋 20x30cm": 10000,
                                 "棧板 114x89": 30, "小盒 13.5x9x9cm": 2000})):
            for name, qty in mats.items():
                events.append((at(days), lambda n=name, q=qty: self.clients["wang"].post(
                    f"/materials/{self.mat[n].id}/stock", data={"kind": "入庫", "qty": q, "note": "廠商送貨"})))
        return events

    @staticmethod
    def pallets(rows, items):
        return [math.ceil(q / rows[ri]["pcs_per_box"] / rows[ri]["boxes_per_pallet"]) for ri, q in items]

    def make_sheet(self, cust, name, rows, ref, default):
        pallet, carton = default
        body_rows = []
        for r in rows:
            mats = []
            if r["bag"]:
                mats.append({"material_id": self.mat[r["bag"]].id, "level": "pack", "qty_per": 1})
            mats.append({"material_id": self.mat[r["carton"] or carton].id, "level": "box", "qty_per": 1})
            mats.append({"material_id": self.mat[pallet].id, "level": "pallet", "qty_per": 1})
            for n, level, q in r["extras"]:
                mats.append({"material_id": self.mat[n].id, "level": level, "qty_per": q})
            body_rows.append({k: r[k] for k in ("spec", "item_code", "item_desc", "pack_type", "pcs_per_pack",
                                                "packs_per_box", "pcs_per_box", "boxes_per_pallet", "total_qty", "note")}
                             | {"order_ref": "", "materials": mats})
        sid = self.clients["chen"].post("/api/master-sheets", json={
            "sheet": {"name": name, "customer_id": cust.id, "note": ""}, "rows": body_rows}).json()["id"]
        with SessionLocal() as db:
            ids = list(db.scalars(select(MasterRow.id).where(MasterRow.sheet_id == sid).order_by(MasterRow.id)))
        ref.update(enumerate(ids))

    def make_order(self, o):
        d = o["created"].date()
        items = []
        for k, (ri, qty) in enumerate(o["items"]):
            r = o["rows"][ri]
            items.append({"order_no": o["order_no"], "line_no": f"{(k + 1) * 10:04d}", "spec": r["spec"],
                          "cust_part": r["item_code"], "description": r["item_desc"], "qty": qty,
                          "master_row_id": o["ref"][ri], "delivery_date": roc(d + timedelta(days=rng.randint(18, 30)))})
        r = self.clients["chen"].post("/api/packing", json={
            "customer_id": o["customer"], "header": {"sheet_no": o["sheet_no"], "sheet_date": roc(d), "vendor_code": o["vendor"]},
            "items": items})
        assert r.status_code == 200, r.text
        o["id"] = r.json()["id"]

    def advance(self, o, who, data=None):
        r = self.clients[who].post(f"/packing/{o['id']}/advance", data=data or {}, follow_redirects=False)
        assert r.status_code == 303 and "bad" not in r.headers["location"], r.headers.get("location")

    def ship(self, o, overweight):
        if overweight:
            n = max(1, sum(self.pallets(o["rows"], o["items"])) // 3)
            self.advance(o, "wang", {"result": "超重退板", "returned_pallets": n, "note": "地磅超重"})
        else:
            self.advance(o, "wang", {"result": "銷單"})

    def rollback(self, o):
        r = self.clients["lin"].post(f"/packing/{o['id']}/rollback", data={"note": "客戶改交期，先停做"},
                                     follow_redirects=False)
        assert "bad" not in r.headers["location"], r.headers["location"]

    # ---- 安全量：大部分設在可用量的 1/4，少數設高一點展示補貨提醒 ----
    def safety(self):
        with SessionLocal() as db:
            mats = list(db.scalars(select(Material)))
        for m in mats:
            avail = m.stock_qty - m.reserved_qty
            if m.name in LOW:
                safety = max(10, math.ceil(avail * 1.4 / 10) * 10)
            else:
                safety = max(10, avail // 4 // 10 * 10)
            self.clients["admin"].post(f"/materials/{m.id}/edit", data={
                "name": m.name, "category": m.category, "spec": m.spec, "unit": m.unit,
                "safety_qty": safety, "active": "1"})

    def report(self):
        with engine.connect() as c:
            print("包裝單狀態：", dict(c.execute(text("select status, count(*) from packing_orders group by status")).all()))
            print("總表：", c.execute(text("select count(*) from master_sheets")).scalar(), "份，",
                  c.execute(text("select count(*) from master_rows")).scalar(), "列")
            print("包材：", c.execute(text("select count(*) from materials")).scalar(), "種，低於安全量：",
                  c.execute(text("select count(*) from materials where stock_qty - reserved_qty < safety_qty")).scalar())
            neg = c.execute(text("select name from materials where stock_qty < 0 or stock_qty - reserved_qty < 0")).scalars().all()
            print("庫存變負的包材：", neg or "無")


if __name__ == "__main__":
    Seeder().run()
