"""端到端：登入 → 建包材/客戶 → 總表 → 包裝單（模擬 LLM）→ 狀態推進 → 匯出。"""
import io
import json

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

from app.main import app
from app.services import recognize


@pytest.fixture()
def client(db):
    with TestClient(app) as c:
        r = c.post("/login", data={"username": "admin", "password": "test-admin"}, follow_redirects=False)
        assert r.status_code == 303
        yield c


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buf, "JPEG")
    return buf.getvalue()


def add_customer(client, code, pallet=None):
    """客戶一定要有預設棧板；沒給就新建一個。"""
    if pallet is None:
        pallet = client.post("/api/materials", json={"name": f"棧板 {code}", "category": "棧板"}).json()["id"]
    return client.post("/api/customers", json={"code": code, "name": code.upper(), "default_pallet_id": pallet}).json()


def test_requires_login(db):
    with TestClient(app) as c:
        assert c.get("/", follow_redirects=False).headers["location"] == "/login"
        assert c.post("/api/materials", json={}).status_code == 401
        r = c.post("/login", data={"username": "admin", "password": "wrong"})
        assert "帳號或密碼錯誤" in r.text


def test_full_flow(client, monkeypatch):
    ids = {}
    for name, cat in [("小袋 20x25", "小袋"), ("外箱 27x27x16", "外箱"), ("棧板 105x102", "棧板")]:
        ids[cat] = client.post("/api/materials", json={"name": name, "category": cat}).json()["id"]
        client.post(f"/materials/{ids[cat]}/stock", data={"kind": "入庫", "qty": 10000})
    l3 = add_customer(client, "l3", ids["棧板"])
    assert l3["code"] == "L3"

    # 模擬 LLM 讀總表
    monkeypatch.setattr(recognize.llm, "ask_json", lambda *a, **k: {"rows": [{
        "spec": "#10-14 X 1-1/2\"", "item_code": "10112MD1B", "pack_type": "袋裝", "pcs_per_pack": 250,
        "packs_per_box": 8, "pcs_per_box": 2000, "boxes_per_pallet": 48, "materials": [
            {"material_id": ids["小袋"], "level": "pack", "qty_per": 1},
            {"material_id": ids["外箱"], "level": "box", "qty_per": 1},
            {"material_id": None, "material_text": "棧板 105x102", "level": "pallet", "qty_per": 1}]}]})
    r = client.post("/upload/master", data={"customer_id": l3["id"]},
                    files=[("files", ("m.jpg", jpeg(), "image/jpeg"))], follow_redirects=False)
    review_url = r.headers["location"]
    page = client.get(review_url)
    assert "核對總表辨識結果" in page.text and "10112MD1B" in page.text

    # 核對頁送出前：未對應的包材會被擋
    row = {"spec": "#10-14 X 1-1/2\"", "item_code": "10112MD1B", "pack_type": "袋裝", "pcs_per_pack": 250,
           "packs_per_box": 8, "pcs_per_box": 2000, "boxes_per_pallet": 48, "total_qty": 3_000_000,
           "materials": [{"material_id": ids["小袋"], "level": "pack", "qty_per": 1},
                         {"material_id": ids["外箱"], "level": "box", "qty_per": 1},
                         {"material_id": None, "level": "pallet", "qty_per": 1}]}
    sheet = {"name": "L3 總表", "customer_id": l3["id"], "photo_ids": [int(review_url.rsplit("/", 1)[1])]}
    assert client.post("/api/master-sheets", json={"sheet": sheet, "rows": [row]}).status_code == 400
    row["materials"][2]["material_id"] = ids["棧板"]
    sid = client.post("/api/master-sheets", json={"sheet": sheet, "rows": [row]}).json()["id"]
    rows = client.get(f"/api/customers/{l3['id']}/master-rows").json()
    assert len(rows) == 1
    rid = rows[0]["id"]

    # 模擬 LLM 讀包裝單 + 對應
    answers = iter([
        {"sheet_no": "K2611052", "sheet_date": "115/11/18", "vendor_code": "TQC-L3-7970",
         "items": [{"order_no": "MV609037", "line_no": "0010", "spec": "#10-14X1-1/2", "cust_part": "10112MD1B",
                    "qty_mpcs": "2000.00", "pack_type": "袋裝", "pcs_per_pack": 250, "delivery_date": "115/12/10"}]},
        {"matches": [{"line_no": "0010", "master_row_id": rid, "reason": "規格與 CUST PART 相符"}]},
    ])
    monkeypatch.setattr(recognize.llm, "ask_json", lambda *a, **k: next(answers))
    # 沒選客戶就上傳會被擋
    r = client.post("/upload/packing", files={"file": ("p.jpg", jpeg(), "image/jpeg")}, follow_redirects=False)
    assert r.status_code == 422
    r = client.post("/upload/packing", data={"customer_id": l3["id"]}, files={"file": ("p.jpg", jpeg(), "image/jpeg")},
                    follow_redirects=False)
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get(r.headers["location"])
    assert "MV609037" in page.text and f'"master_row_id": {rid}' in page.text
    assert '"customer_code": "L3"' in page.text and "不同" not in page.text  # 單上的 TQC-L3 跟選的客戶一致

    prev = client.post("/api/packing/preview", json={"items": [{"master_row_id": rid, "qty": 2_000_000}]}).json()
    assert prev["items"][0]["pallets"] == 21
    assert prev["items"][0]["materials"][0]["short"] is False

    body = {"photo_id": pid, "customer_id": l3["id"],
            "header": {"sheet_no": "K2611052", "sheet_date": "115/11/18", "vendor_code": "TQC-L3-7970"},
            "items": [{"order_no": "MV609037", "line_no": "0010", "spec": "#10-14X1-1/2", "qty": 2_000_000,
                       "master_row_id": rid, "delivery_date": "115/12/10"}]}
    oid = client.post("/api/packing", json=body).json()["id"]
    detail = client.get(f"/packing/{oid}")
    assert "115/11/18" in detail.text and "進單" in detail.text

    for _ in range(3):
        client.post(f"/packing/{oid}/advance", data={})
    r = client.post(f"/packing/{oid}/advance", data={"result": "超重退板", "returned_pallets": "1"})
    assert "已推進到" in r.text
    detail = client.get(f"/packing/{oid}").text
    assert "已出貨" in detail and "超重退板" in detail

    page = client.get("/materials").text
    assert "2,000" in page  # 小袋 10000 - 8000

    master = client.get(f"/masters/{sid}").text  # 總表頁列出用到它的包裝單
    assert "這份總表的包裝單" in master and f'href="/packing/{oid}"' in master and "MV609037" in master

    parts = client.get("/parts").text
    assert "1,904,000" in parts  # 2,000,000 - 96,000 已出貨

    wb = load_workbook(io.BytesIO(client.get("/packing/export").content))
    ws = wb.active
    assert ws.cell(1, 1).value == "訂單號碼" and ws.cell(2, 1).value == "MV609037"
    assert ws.cell(1, 2).value == "批次" and ws.cell(2, 2).value == 1 and ws.cell(2, 16).value == 1_904_000

    for url in ["/", "/masters", f"/masters/{sid}", "/customers", "/audit", "/users", "/query", "/upload",
                "/upload/packing/new", "/masters/new", "/parts/export", "/materials/export/list", "/audit/export",
                f"/masters/{sid}/export", f"/materials/{ids['小袋']}", f"/materials/{ids['小袋']}/export"]:
        assert client.get(url).status_code == 200, url


def test_unknown_customer_blocks(client):
    r = client.post("/api/packing", json={"customer_id": 999, "items": []})
    assert r.status_code == 400


def test_delete_blocked_after_making(client):
    """做過「製作」再退回「待轉」的單已有包材異動，不能刪除（原本會 500）。"""
    mid = client.post("/api/materials", json={"name": "外箱", "category": "外箱"}).json()["id"]
    cid = add_customer(client, "U2")["id"]
    row = {"spec": "#8", "pack_type": "散裝", "pcs_per_box": 5000, "boxes_per_pallet": 60,
           "materials": [{"material_id": mid, "level": "box", "qty_per": 1}]}
    client.post("/api/master-sheets", json={"sheet": {"name": "U2", "customer_id": cid, "photo_ids": []}, "rows": [row]})
    rid = client.get(f"/api/customers/{cid}/master-rows").json()[0]["id"]
    oid = client.post("/api/packing", json={"customer_id": cid, "header": {}, "items": [
        {"order_no": "MV1", "line_no": "0010", "qty": 10000, "master_row_id": rid}]}).json()["id"]
    client.post(f"/packing/{oid}/advance", data={})
    client.post(f"/packing/{oid}/advance", data={})  # 製作
    client.post(f"/packing/{oid}/rollback", data={f"consumed_{mid}": "0"})
    r = client.post(f"/packing/{oid}/delete")
    assert r.status_code == 200 and "不能刪除" in r.text
    assert client.get(f"/packing/{oid}").status_code == 200


def test_update_master_sheet_keeps_rules(client):
    """原封不動再存一次總表（原本規則先 INSERT 再 DELETE，撞唯一鍵 500）。"""
    bag = client.post("/api/materials", json={"name": "小袋", "category": "小袋"}).json()["id"]
    box = client.post("/api/materials", json={"name": "外箱", "category": "外箱"}).json()["id"]
    cid = add_customer(client, "L3")["id"]
    row = {"spec": "#10", "pack_type": "袋裝", "pcs_per_pack": 250, "packs_per_box": 8, "pcs_per_box": 2000,
           "boxes_per_pallet": 48, "materials": [{"material_id": bag, "level": "pack", "qty_per": 1},
                                                 {"material_id": box, "level": "box", "qty_per": 1}]}
    sheet = {"name": "L3", "customer_id": cid, "photo_ids": []}
    sid = client.post("/api/master-sheets", json={"sheet": sheet, "rows": [row]}).json()["id"]
    row["id"] = client.get(f"/api/customers/{cid}/master-rows").json()[0]["id"]
    assert client.put(f"/api/master-sheets/{sid}", json={"sheet": sheet, "rows": [row]}).status_code == 200
    row["materials"] = [{"material_id": bag, "level": "pack", "qty_per": 2}]
    assert client.put(f"/api/master-sheets/{sid}", json={"sheet": sheet, "rows": [row]}).status_code == 200
    page = client.get(f"/masters/{sid}").text
    init = json.loads(page.split('<script type="application/json" id="init">', 1)[1].split("</script>", 1)[0])
    rules = init["rows"][0]["materials"]
    assert [(m["material_id"], m["level"], m["qty_per"]) for m in rules] == [(bag, "pack", 2)]


def test_llm_settings_page(client):
    """設定頁：存檔後生效；金鑰留空保持原值、不回顯；留空欄位改用 .env。"""
    from app.services import llm
    assert client.get("/settings").status_code == 200
    form = {"base_url": "http://llm.local/v1", "model": "m1", "api_key": "sk-test-1",
            "temperature": "0.2", "max_tokens": "4000", "timeout": "90", "image_max_side": "1600"}
    r = client.post("/settings", data=form)
    assert r.status_code == 200 and "已儲存" in r.text and "sk-test-1" not in r.text
    s = llm.get_settings()
    assert (s["base_url"], s["model"], s["api_key"]) == ("http://llm.local/v1", "m1", "sk-test-1")
    assert (s["temperature"], s["max_tokens"], s["timeout"], s["image_max_side"]) == (0.2, 4000, 90.0, 1600)
    client.post("/settings", data={**form, "api_key": "", "model": ""})
    s = llm.get_settings()
    assert s["api_key"] == "sk-test-1" and s["model"] == llm.config.LLM_MODEL
    r = client.post("/settings", data={**form, "temperature": "5"})
    assert "溫度" in r.text and llm.get_settings()["temperature"] == 0.2


def test_agent_can_write(client, monkeypatch):
    """AI 助理直接寫入：新增包材、入庫、安全量、推進／退回包裝單；錯誤要回給模型、不寫入。"""
    from app.services import agent, llm

    def call(tool, **args):
        return {"id": tool, "type": "function", "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)}}

    script = iter([
        {"tool_calls": [call("create_material", name="小盒 12.5x11x19cm", category="小盒", source_text="小盒 12.5 x 11 x 19 cm")]},
        {"tool_calls": [call("stock_material", material="小盒 12.5x11x19cm", kind="入庫", qty=500),
                        call("stock_material", material="小盒 12.5x11x19cm", kind="入庫", qty=-5),
                        call("set_safety_qty", material="小盒 12.5x11x19cm", safety_qty=100)]},
        {"content": "好了"},
    ])
    monkeypatch.setattr(llm, "chat", lambda *a, **k: next(script))
    r = client.post("/api/query", json={"question": "補一個小盒"}).json()
    assert r["answer"] == "好了"
    ok = [a["ok"] for a in r["actions"]]
    assert ok == [True, True, False, True]
    assert r["actions"][0]["material"]["name"] == "小盒 12.5x11x19cm"
    assert r["actions"][0]["source_text"] == "小盒 12.5 x 11 x 19 cm"
    assert "必須大於 0" in r["actions"][2]["summary"]
    page = client.get("/materials").text
    assert "小盒 12.5x11x19cm" in page and "500" in page
    audit_page = client.get("/audit").text
    assert "AI 助理" in audit_page

    # 包裝單：建立一張再用助理推進、退回
    mid = r["actions"][0]["material"]["id"]
    cust = add_customer(client, "Z9")
    sid = client.post("/api/master-sheets", json={"sheet": {"name": "Z9 總表", "customer_id": cust["id"]}, "rows": [{
        "spec": "#8", "pack_type": "盒裝", "pcs_per_pack": 1000, "packs_per_box": 4, "pcs_per_box": 4000,
        "boxes_per_pallet": 48, "total_qty": 400000, "materials": [{"material_id": mid, "level": "pack", "qty_per": 1}]}]}).json()["id"]
    rid = client.get(f"/api/customers/{cust['id']}/master-rows").json()[0]["id"]
    oid = client.post("/api/packing", json={"customer_id": cust["id"], "header": {"sheet_no": "K9"}, "items": [
        {"order_no": "MZ001", "line_no": "0010", "qty": 40000, "master_row_id": rid}]}).json()["id"]
    script = iter([
        {"tool_calls": [call("advance_packing", order="MZ001"), call("advance_packing", order="K9")]},
        {"tool_calls": [call("rollback_packing", order=str(oid))]},  # 製作→待轉 沒給已消耗 → 失敗
        {"tool_calls": [call("rollback_packing", order=str(oid), consumed=[{"material": str(mid), "qty": 2}])]},
        {"content": "退回了"},
    ])
    r = client.post("/api/query", json={"question": "MZ001 開始做，然後退回"}).json()
    assert [a["ok"] for a in r["actions"]] == [True, True, False, True]
    assert "製作" in r["actions"][1]["summary"] and "已消耗" in r["actions"][2]["error"]
    detail = client.get(f"/packing/{oid}").text
    assert "待轉" in detail
    m = [x for x in client.get("/materials").text.split("\n") if "12.5x11x19" in x]
    assert m  # 頁面還在；數量用資料庫確認
    from app.db import SessionLocal
    from app.models import Material
    with SessionLocal() as s:
        mat = s.get(Material, mid)
        assert (mat.stock_qty, mat.reserved_qty) == (498, 0)  # 入庫 500、退回時已消耗 2、預扣已釋放


def test_one_sheet_per_customer_merge(client, monkeypatch):
    """一個客戶只有一份總表：再建一份會回 409 問要不要併入；併入時相同的列不重複加入。"""
    cust = add_customer(client, "Q1")
    row = lambda spec, per_box=2000: {"spec": spec, "pack_type": "袋裝", "pcs_per_pack": 250, "packs_per_box": per_box // 250,  # noqa: E731
                                      "pcs_per_box": per_box, "boxes_per_pallet": 48, "materials": []}
    sid = client.post("/api/master-sheets", json={"sheet": {"name": "Q1 總表", "customer_id": cust["id"]},
                                                  "rows": [row('#8 x 1"'), row('#10 x 1"'),
                                                           row('#6 x 1"') | {"item_code": "61A", "item_desc": "藍帽"}]}).json()["id"]
    body = {"sheet": {"name": "Q1 新總表", "customer_id": cust["id"]},
            "rows": [row('#8  X 1"'), row('#10 x 1"', 2500), row('#12 x 2"'),
                     row('#12 x 2"') | {"item_desc": "穿華司"},  # 沒有代碼時，品項說明不同＝不同料件
                     row('#6 x 1"') | {"item_code": "61A", "item_desc": "蓋帽"}]}
    r = client.post("/api/master-sheets", json=body)
    assert r.status_code == 409 and r.json()["exists"] == {"id": sid, "name": "Q1 總表", "rows": 3}
    # 同品項同包裝（#10 250 支/袋）但每箱支數不同 → 衝突，先列出來讓使用者選，什麼都不寫
    r = client.post("/api/master-sheets", json=body | {"merge": True})
    assert r.status_code == 409
    (c,) = r.json()["conflicts"]
    assert c["index"] == 1 and c["label"] == '#10 x 1" 袋裝 250 支/袋'
    assert {f["name"]: (f["old"], f["new"]) for f in c["fields"]} == {"每箱袋/盒數": ("8", "10"), "每箱支數": ("2,000", "2,500")}
    assert len(client.get(f"/api/customers/{cust['id']}/master-rows").json()) == 3
    r = client.post("/api/master-sheets", json=body | {"merge": True, "resolutions": {"1": "replace"}}).json()
    # 寫法只差空白大小寫也算同一列；兩邊都有品項代碼時只看代碼（說明讀成「藍帽」「蓋帽」不影響）
    assert r == {"id": sid, "added": 2, "replaced": 1, "skipped": ['#8  X 1" 袋裝', '#6 x 1" 蓋帽 袋裝'], "refreshed": []}
    rows = client.get(f"/api/customers/{cust['id']}/master-rows").json()
    assert len(rows) == 5 and {x["sheet_id"] for x in rows} == {sid}
    assert any("#10 x 1\"" in x["label"] for x in rows)

    # 選「兩列都留」：多一列；選「保留原本的」：不變
    more = {"sheet": body["sheet"], "rows": [row('#8 x 1"', 3000), row('#12 x 2"', 1000)], "merge": True}
    r = client.post("/api/master-sheets", json=more | {"resolutions": {"0": "both", "1": "keep"}}).json()
    assert (r["added"], r["replaced"], len(r["skipped"])) == (1, 0, 1)

    # 新的沒寫總額、原本有總額 → 也要問：沿用原本的總額，或改成不限量
    tq = row('#20 x 1"') | {"total_qty": 5000}
    client.post("/api/master-sheets", json=more | {"rows": [tq]})
    again = more | {"rows": [row('#20 x 1"')]}
    r = client.post("/api/master-sheets", json=again)
    (c,) = r.json()["conflicts"]
    assert c["blank_total"] and c["fields"] == [{"name": "總額", "old": "5,000", "new": "不限量"}]
    from app.db import SessionLocal
    from app.models import MasterRow
    from sqlalchemy import select

    def total():
        with SessionLocal() as s:
            return s.scalar(select(MasterRow.total_qty).where(MasterRow.sheet_id == sid, MasterRow.spec == '#20 x 1"'))
    client.post("/api/master-sheets", json=again | {"resolutions": {"0": "replace"}})
    assert total() == 5000
    client.post("/api/master-sheets", json=again | {"resolutions": {"0": "replace_unlimited"}})
    assert total() is None

    # 另一份總表不能改到這個客戶底下
    other = add_customer(client, "Q2")
    sid2 = client.post("/api/master-sheets", json={"sheet": {"name": "Q2 總表", "customer_id": other["id"]},
                                                   "rows": [row('#6 x 1"')]}).json()["id"]
    r = client.put(f"/api/master-sheets/{sid2}", json={"sheet": {"name": "Q2 總表", "customer_id": cust["id"]}, "rows": []})
    assert r.status_code == 400 and "已經有總表" in r.json()["detail"]

    # 拍照上傳：已有總表又沒選併入 → 擋下；選併入 → 核對頁標示將併入
    monkeypatch.setattr(recognize.llm, "ask_json", lambda *a, **k: {"rows": [row('#14 x 1"')]})
    r = client.post("/upload/master", data={"customer_id": cust["id"]}, files=[("files", ("m.jpg", jpeg(), "image/jpeg"))],
                    follow_redirects=False)
    assert "已經有總表" in r.headers["location"] or "%E5%B7%B2%E7%B6%93" in r.headers["location"]
    r = client.post("/upload/master", data={"customer_id": cust["id"], "merge": "1"},
                    files=[("files", ("m.jpg", jpeg(), "image/jpeg"))], follow_redirects=False)
    page = client.get(r.headers["location"]).text
    assert "將併入「Q1 總表」" in page and f'"merge_into": {{"id": {sid}' in page


def test_customer_needs_pallet(client):
    """每個客戶一定要有預設棧板，建立和修改時都擋。"""
    box = client.post("/api/materials", json={"name": "外箱 A", "category": "外箱"}).json()["id"]
    r = client.post("/api/customers", json={"code": "N1", "name": "N1"})
    assert r.status_code == 400 and "棧板" in r.json()["detail"]
    r = client.post("/api/customers", json={"code": "N1", "default_pallet_id": box})  # 外箱不能當棧板
    assert r.status_code == 400
    c = add_customer(client, "N1")
    r = client.post(f"/customers/{c['id']}", data={"name": "N1", "default_pallet_id": ""}, follow_redirects=False)
    assert "kind=bad" in r.headers["location"]
    assert "請選擇（必填）" in client.get("/customers").text


def test_pack_numbers_must_add_up(client):
    """每箱支數 = 每袋盒支數 × 每箱袋盒數；包裝單上的包裝方式要跟對應的總表列一樣。"""
    cust = add_customer(client, "P1")
    sheet = {"name": "P1 總表", "customer_id": cust["id"]}
    bag = {"spec": "#10", "pack_type": "袋裝", "pcs_per_pack": 100, "packs_per_box": 25, "pcs_per_box": 2000,
           "boxes_per_pallet": 48, "materials": []}
    r = client.post("/api/master-sheets", json={"sheet": sheet, "rows": [bag]})
    assert r.status_code == 400 and "應等於每箱支數" in r.json()["detail"]
    box = bag | {"pack_type": "盒裝", "pcs_per_pack": 250, "packs_per_box": 8}
    client.post("/api/master-sheets", json={"sheet": sheet, "rows": [bag | {"pcs_per_box": 2500}, box]})
    rows = {x["pack_type"]: x for x in client.get(f"/api/customers/{cust['id']}/master-rows").json()}
    item = {"order_no": "MV1", "line_no": "0010", "qty": 2500, "master_row_id": rows["袋裝"]["id"]}
    r = client.post("/api/packing", json={"customer_id": cust["id"], "items": [item | {"pack_type": "盒裝", "pcs_per_pack": 250}]})
    assert r.status_code == 400 and "單上是盒裝 250 支/盒，對應的總表列是袋裝 100 支/袋" in r.json()["detail"]
    r = client.post("/api/packing", json={"customer_id": cust["id"], "items": [item | {"pack_type": "袋裝", "pcs_per_pack": 100}]})
    assert r.status_code == 200
    r = client.post("/api/packing", json={"customer_id": cust["id"], "items": [item | {"pack_type": ""}]})  # 手動建立沒寫包裝
    assert r.status_code == 200


def test_default_materials(db):
    """包材表空的時候建立客戶提供的包材清單；已經有包材就不動。"""
    from app.default_materials import DEFAULT_MATERIALS, ensure_default_materials
    from app.models import Material
    n = ensure_default_materials(db)
    assert n == len(DEFAULT_MATERIALS) == len({m["name"] for m in DEFAULT_MATERIALS})
    names = {m.name: m.category for m in db.query(Material)}
    assert names["小袋 20X25"] == "小袋" and names["棧板 美式114X89"] == "棧板" and names["L柱 L42"] == "附屬耗材"
    assert ensure_default_materials(db) == 0


def test_reship_returned_pallets(client):
    """超重退板：退回的板沿用原單號建立第 2 批，直接待出貨、不再用包材；料件出完才算全數出貨。"""
    from app.db import SessionLocal
    from app.models import MasterRow, Material
    box = client.post("/api/materials", json={"name": "外箱 R", "category": "外箱"}).json()["id"]
    client.post(f"/materials/{box}/stock", data={"kind": "入庫", "qty": 1000})
    cid = add_customer(client, "R1")["id"]
    row = {"spec": "#8", "pack_type": "散裝", "pcs_per_box": 1000, "boxes_per_pallet": 10,
           "materials": [{"material_id": box, "level": "box", "qty_per": 1}]}
    client.post("/api/master-sheets", json={"sheet": {"name": "R1", "customer_id": cid}, "rows": [row]})
    rid = client.get(f"/api/customers/{cid}/master-rows").json()[0]["id"]
    oid = client.post("/api/packing", json={"customer_id": cid, "header": {"sheet_no": "K1"}, "items": [
        {"order_no": "MV608100", "line_no": "0010", "qty": 30000, "master_row_id": rid}]}).json()["id"]  # 30 箱 3 板
    for _ in range(3):
        client.post(f"/packing/{oid}/advance", data={})
    client.post(f"/packing/{oid}/advance", data={"result": "超重退板", "returned_pallets": "1"})

    r = client.post(f"/packing/{oid}/reship", follow_redirects=False)
    new_id = int(r.headers["location"].split("/packing/")[1].split("?")[0])
    assert new_id != oid
    page = client.get(f"/packing/{new_id}").text
    assert "MV608100（第 2 批）" in page and "待出貨" in page and "這一批不再用包材" in page
    assert "第 2 批" in client.get(f"/packing/{oid}").text
    assert "已經建立第 2 批" in client.post(f"/packing/{oid}/reship").text  # 不能重複建立
    assert "要先把那一批退回" in client.post(f"/packing/{oid}/rollback", data={}).text

    with SessionLocal() as db:
        r0 = db.get(MasterRow, rid)
        assert (r0.shipped_qty, r0.reserved_qty) == (20000, 10000)
    client.post(f"/packing/{new_id}/advance", data={"result": "銷單"})
    with SessionLocal() as db:
        r0 = db.get(MasterRow, rid)
        assert (r0.shipped_qty, r0.reserved_qty) == (30000, 0)
        assert db.get(Material, box).stock_qty == 1000 - 30  # 外箱只在第 1 批扣一次


def test_mixed_totals_progress(client, db):
    """沒填總數＝不限量；整張總表的進度只算有總數的列，不限量的列另外列出已出貨。"""
    import re

    from app.models import Customer, Material, MasterRow, MasterSheet
    pallet = Material(name="棧板 測試", category="棧板", stock_qty=10)
    db.add(pallet); db.flush()
    cust = Customer(code="MX", default_pallet_id=pallet.id); db.add(cust); db.flush()
    sheet = MasterSheet(customer_id=cust.id, name="MX 總表"); db.add(sheet); db.flush()
    common = dict(sheet_id=sheet.id, pack_type="散裝", pcs_per_pack=0, packs_per_box=0, pcs_per_box=1000, boxes_per_pallet=48)
    db.add_all([MasterRow(spec="A", item_code="A1", total_qty=1000, shipped_qty=400, reserved_qty=100, **common),
                MasterRow(spec="B", item_code="B1", total_qty=None, shipped_qty=5000, reserved_qty=0, **common)])
    db.commit()

    def text(url):
        return re.sub(r"<[^>]+>|\s+", " ", client.get(url).text)

    masters = text("/masters")
    assert "500 ／ 600 ／ 1,000" in masters or "500／600／1,000" in masters.replace(" ", "")
    assert "不限量 1 列" in masters and "5,000" in masters
    dash = text("/")
    assert "40%" in dash.replace(" ", "")
    parts = text("/parts")
    assert "不限量" in parts  # B1 沒總數
    assert "-4,400" not in masters + dash + parts  # 舊的錯誤：已出貨把不限量的列也算進去


def test_over_remaining_warns_but_allows(client, db):
    from app.models import Customer, Material, MasterRow, MasterSheet
    pallet = Material(name="棧板 測試2", category="棧板", stock_qty=10)
    db.add(pallet); db.flush()
    cust = Customer(code="OV", default_pallet_id=pallet.id); db.add(cust); db.flush()
    sheet = MasterSheet(customer_id=cust.id, name="OV 總表"); db.add(sheet); db.flush()
    common = dict(sheet_id=sheet.id, pack_type="散裝", pcs_per_pack=0, packs_per_box=0, pcs_per_box=1000, boxes_per_pallet=48)
    lim = MasterRow(spec="A", item_code="A1", total_qty=10_000, shipped_qty=4_000, reserved_qty=1_000, **common)
    unl = MasterRow(spec="B", item_code="B1", total_qty=None, **common)
    db.add_all([lim, unl]); db.commit()

    # 確認頁預覽：同一列兩個項次要累加；不限量的列永遠不警告
    items = [{"master_row_id": lim.id, "qty": 3_000}, {"master_row_id": lim.id, "qty": 4_000},
             {"master_row_id": unl.id, "qty": 9_999_999}]
    pv = client.post("/api/packing/preview", json={"items": items}).json()["items"]
    assert [(p["left"], p["over"]) for p in pv] == [(5_000, 0), (2_000, 2_000), (None, 0)]

    # 照樣可以建立；明細頁顯示警告
    body = {"customer_id": cust.id, "header": {}, "items": [
        {"order_no": "OV1", "line_no": "0010", "qty": 3_000, "master_row_id": lim.id},
        {"order_no": "OV1", "line_no": "0020", "qty": 4_000, "master_row_id": lim.id}]}
    oid = client.post("/api/packing", json=body).json()["id"]
    page = client.get(f"/packing/{oid}").text
    assert "超過總表剩餘量" in page and "項次 0020：超過 2,000 支" in page and "項次 0010" not in page.split("超過總表剩餘量")[1].split("</ul>")[0]


def test_backup_alert_on_dashboard(client, db):
    from datetime import datetime, timedelta

    from app.models import AppSetting

    def put(**kv):
        for k, v in kv.items():
            db.merge(AppSetting(key=k, value=v))
        db.commit()

    assert "還沒有任何備份紀錄" in client.get("/").text
    now = datetime.now().isoformat(timespec="seconds")
    put(backup_result="fail:cloud", backup_last_ok=now)
    assert "「上傳雲端」失敗" in client.get("/").text
    put(backup_result="local_only")
    assert "只存在這台電腦" in client.get("/").text
    put(backup_result="ok")
    assert "備份：" not in client.get("/").text
    put(backup_last_ok=(datetime.now() - timedelta(days=2)).isoformat(timespec="seconds"))
    assert "超過一天半沒有成功備份" in client.get("/").text
    from app.services import llm
    assert not any(k.startswith("backup_") for k in llm.get_settings())  # 備份狀態不會混進 LLM 設定


def test_backup_request_button(client, db):
    from app.models import AppSetting

    assert client.get("/api/backup/status").json()["state"] == "idle"
    r = client.post("/api/backup/request").json()
    assert r["state"] == "queued" and r["requested"]
    first = r["requested"]
    assert client.post("/api/backup/request").json()["requested"] == first  # 重按不會重複排入
    # 主機接手：backup.ps1 清掉要求、標記執行中，跑完再清掉
    db.merge(AppSetting(key="backup_request", value="")); db.merge(AppSetting(key="backup_running", value="2026-11-26T17:00:00"))
    db.commit()
    assert client.get("/api/backup/status").json()["state"] == "running"
    db.merge(AppSetting(key="backup_running", value="")); db.merge(AppSetting(key="backup_result", value="ok"))
    db.commit()
    st = client.get("/api/backup/status").json()
    assert (st["state"], st["result"]) == ("idle", "ok")
    assert "立即備份" in client.get("/settings").text


def test_gdrive_login_flow(client, monkeypatch):
    from app.services import gdrive

    out = 'NOTICE: Waiting for code...\nPaste the following into your remote machine --->\n{"access_token":"a","refresh_token":"r","expiry":"x"}\n<---End paste\n'
    assert json.loads(gdrive.parse_token(out))["refresh_token"] == "r"
    import base64
    inner = json.dumps({"access_token": "a", "refresh_token": "r2", "expiry": "x"})
    b64 = base64.urlsafe_b64encode(json.dumps({"token": inner}).encode()).decode().rstrip("=")
    assert json.loads(gdrive.parse_token(f"--->\n{b64}\n<---End paste\n"))["refresh_token"] == "r2"
    assert gdrive.parse_token("NOTICE: Waiting for code...") is None
    assert gdrive.parse_token('--->\n{"access_token":"a"}\n<---End paste') is None  # 沒有 refresh_token 不算

    page = client.get("/settings").text
    assert "備份用的 Google 帳號" in page and "尚未登入" in page

    monkeypatch.setattr(gdrive, "start", lambda: {"status": "waiting", "url": "http://127.0.0.1:53682/auth?state=x",
                                                  "error": "", "email": "", "linked": False, "linked_at": ""})
    assert client.post("/api/gdrive/login").json()["status"] == "waiting"

    gdrive._save({"gdrive_token": '{"refresh_token":"r"}', "gdrive_email": "backup@example.com", "gdrive_linked_at": "2026-11-26 10:00"})
    st = client.get("/api/gdrive/status").json()
    assert st["linked"] and st["email"] == "backup@example.com"
    assert "refresh_token" not in client.get("/settings").text  # 授權內容不會出現在頁面上
    assert not client.post("/api/gdrive/logout").json()["linked"]


def test_monitor_page(client, monkeypatch):
    """後台監控：登入失敗、AI 呼叫成敗都會記錄；頁面四區都在，當前使用者算在線上。"""
    from app.services import llm

    with TestClient(app) as other:
        other.post("/login", data={"username": "nobody", "password": "x"})

    class Resp:
        def __init__(self, ok): self.ok = ok
        def raise_for_status(self):
            if not self.ok:
                import httpx
                raise httpx.ConnectError("連不上")
        def json(self): return {"choices": [{"message": {"content": "OK"}}]}
    monkeypatch.setattr(llm, "get_settings", lambda: {"base_url": "http://x", "model": "m", "api_key": "", "temperature": 0,
                                                      "max_tokens": 0, "timeout": 5})
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Resp(True))
    llm.chat([{"role": "user", "content": "hi"}], purpose="測試連線")
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Resp(False))
    with pytest.raises(llm.LLMError):
        llm.chat([{"role": "user", "content": "hi"}], purpose="辨識總表")

    page = client.get("/monitor").text
    for s in ("系統健康", "連線正常", "備份與 AI", "使用者活動", "營運數字", "最近 14 天每日包裝單"):
        assert s in page, s
    assert "nobody" in page                       # 登入失敗的帳號
    assert "在線上" in page                        # 自己正在用
    assert "辨識總表" in page and "測試連線" in page and "（50%）" in page   # 2 次呼叫、1 次失敗


def test_monitor_review_fixes(client, monkeypatch):
    """code review 修正：登入失敗不洗首頁、有上限；一區壞掉不會整頁 500；非管理員看不到使用者活動；沒設定 AI 不算失敗。"""
    from app.routes import monitor as mon
    from app.services import llm, monitor

    monitor._login_fails.clear()
    with TestClient(app) as other:
        for _ in range(monitor.LOGIN_FAIL_LIMIT + 5):
            other.post("/login", data={"username": "flood", "password": "x"})
    page = client.get("/monitor").text
    assert page.count("flood") == monitor.LOGIN_FAIL_LIMIT        # 超過上限的不再記
    assert "登入失敗" not in client.get("/").text.split("最近操作")[1]  # 首頁最近操作不顯示

    monkeypatch.setattr(mon, "_ops", lambda db: 1 / 0)
    r = client.get("/monitor")
    assert r.status_code == 200 and "營運數字暫時讀不到" in r.text and "系統健康" in r.text
    assert "後台監控「營運數字」讀取失敗" in r.text                     # 原因記進最近的錯誤

    client.post("/users", data={"username": "worker", "display_name": "現場", "password": "pw123456"})
    with TestClient(app) as w:
        w.post("/login", data={"username": "worker", "password": "pw123456"})
        p = w.get("/monitor").text
        assert "系統健康" in p and "使用者活動" not in p and "flood" not in p

    from app.db import SessionLocal
    from app.models import LlmCall
    from sqlalchemy import func, select
    with SessionLocal() as s:
        before = s.scalar(select(func.count(LlmCall.id)))
    monkeypatch.setattr(llm, "get_settings", lambda: {"base_url": "", "model": "", "api_key": "", "temperature": 0,
                                                      "max_tokens": 0, "timeout": 5})
    with pytest.raises(llm.LLMError):
        llm.chat([{"role": "user", "content": "hi"}], purpose="辨識總表")
    with SessionLocal() as s:
        assert s.scalar(select(func.count(LlmCall.id))) == before


def test_live_version(client, db):
    """資料有寫入才換版本號；登入、AI 呼叫紀錄這類不影響畫面數字的寫入不換；沒登入不能問。"""
    from app.services import monitor

    v0 = client.get("/api/live").json()["v"]
    with TestClient(app) as other:
        assert other.get("/api/live").status_code == 401
        other.post("/login", data={"username": "admin", "password": "test-admin"})  # 只寫操作紀錄
    monitor.record_llm("測試", True, 10)                                            # 只寫 AI 呼叫紀錄
    assert client.get("/api/live").json()["v"] == v0

    mid = client.post("/api/materials", json={"name": "小盒 live", "category": "小盒"}).json()["id"]
    v1 = client.get("/api/live").json()["v"]
    assert v1 != v0
    client.post(f"/materials/{mid}/stock", data={"kind": "入庫", "qty": 5})
    assert client.get("/api/live").json()["v"] != v1


def test_master_change_refreshes_packing(client, db):
    """改總表的包材規則後，還沒出貨的包裝單計畫用量跟著變，存檔回應列出重算了哪些包裝單。"""
    from app.models import PackingOrder

    ids = {cat: client.post("/api/materials", json={"name": f"{cat} r", "category": cat}).json()["id"]
           for cat in ("小袋", "外箱", "棧板")}
    cust = add_customer(client, "r1", ids["棧板"])
    row = {"spec": "#8 X 1\"", "pack_type": "袋裝", "pcs_per_pack": 100, "packs_per_box": 10, "pcs_per_box": 1000,
           "boxes_per_pallet": 50, "materials": [{"material_id": ids["小袋"], "level": "pack", "qty_per": 1},
                                                 {"material_id": ids["外箱"], "level": "box", "qty_per": 1}]}
    sheet = {"name": "R1 總表", "customer_id": cust["id"], "photo_ids": []}
    sid = client.post("/api/master-sheets", json={"sheet": sheet, "rows": [row]}).json()["id"]
    rid = client.get(f"/api/customers/{cust['id']}/master-rows").json()[0]["id"]
    oid = client.post("/api/packing", json={"customer_id": cust["id"], "header": {"sheet_no": "K1"}, "items": [
        {"order_no": "MV1", "line_no": "0010", "qty": 100_000, "master_row_id": rid}]}).json()["id"]

    def planned():
        db.expire_all()
        return {m.material.name: m.planned_qty for it in db.get(PackingOrder, oid).items for m in it.materials}
    assert planned() == {"小袋 r": 1000, "外箱 r": 100}

    row = {**row, "id": rid, "materials": row["materials"] + [{"material_id": ids["棧板"], "level": "pallet", "qty_per": 1}]}
    row["materials"][1]["qty_per"] = 2
    res = client.put(f"/api/master-sheets/{sid}", json={"sheet": sheet, "rows": [row]}).json()
    assert res["refreshed"] == ["MV1"]
    assert planned() == {"小袋 r": 1000, "外箱 r": 200, "棧板 r": 2}
    assert client.put(f"/api/master-sheets/{sid}", json={"sheet": sheet, "rows": [row]}).json()["refreshed"] == []
