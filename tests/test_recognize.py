from app.services import agent, recognize
from app.services.llm import parse_json


def test_parse_vendor():
    assert recognize.parse_vendor("TQC-L3-7970") == ("L3", "7970")
    assert recognize.parse_vendor("tqc-u2-77241") == ("U2", "77241")
    assert recognize.parse_vendor("PO: 0000007880") is None


def test_parse_json_with_fence():
    assert parse_json('好的\n```json\n{"a": 1}\n```') == {"a": 1}


def test_normalize_packing_l3_sheet():
    # 模擬 LLM 讀圖 1（L3 包裝單）的輸出
    raw = {"sheet_no": "K2611052", "sheet_date": "115/11/18", "vendor_code": "TQC-L3-7970",
           "items": [{"order_no": "MV609037", "line_no": "10", "spec": "#10-14X1-1/2", "cust_part": "10112MD1B",
                      "qty_mpcs": "2,000.00", "pack_type": "袋裝", "pcs_per_pack": "250", "delivery_date": "115/12/10"}]}
    r = recognize.normalize_packing(raw)
    assert r["customer_code"] == "L3"
    it = r["items"][0]
    assert (it["line_no"], it["qty"], it["pcs_per_pack"], it["master_row_id"]) == ("0010", 2_000_000, 250, None)


def test_normalize_packing_bulk_forces_zero_pack():
    raw = {"vendor_code": "TQC-U2-7724", "items": [{"qty_mpcs": 1664, "pack_type": "散裝", "pcs_per_pack": 13000}]}
    it = recognize.normalize_packing(raw)["items"][0]
    assert (it["pack_type"], it["pcs_per_pack"], it["qty"]) == ("散裝", 0, 1_664_000)


def test_normalize_master_drops_unknown_material_ids():
    raw = {"rows": [{"spec": "#10 X 1\"", "pack_type": "盒裝", "pcs_per_pack": 1000, "packs_per_box": 6,
                     "pcs_per_box": 6000, "boxes_per_pallet": 48,
                     "materials": [{"material_id": 1, "material_text": "小盒 #45", "level": "pack", "qty_per": 1},
                                   {"material_id": 999, "material_text": "外箱 27x27x20", "level": "box"}]}]}
    row = recognize.normalize_master(raw, {1})["rows"][0]
    assert [m["material_id"] for m in row["materials"]] == [1, None]
    assert row["materials"][1]["qty_per"] == 1


def test_match_rows_rejects_invalid_ids(monkeypatch):
    class R:
        def __init__(self, i):
            self.id, self.label = i, f"row{i}"
            self.sheet = type("S", (), {"name": "總表"})()
    monkeypatch.setattr(recognize.llm, "ask_json", lambda *a, **k: {"matches": [
        {"line_no": "0010", "master_row_id": 2, "reason": "規格相同"},
        {"line_no": "0020", "master_row_id": 77}]})
    items = [{"line_no": "0010", "spec": "", "cust_part": "", "pack_type": "", "pcs_per_pack": 0, "description": ""},
             {"line_no": "0020", "spec": "", "cust_part": "", "pack_type": "", "pcs_per_pack": 0, "description": ""}]
    out = recognize.match_rows(items, [R(1), R(2)])
    assert [i["master_row_id"] for i in out] == [2, None]


def test_agent_sql_is_read_only(db):
    assert "error" in agent.run_sql("DELETE FROM materials")
    assert "error" in agent.run_sql("select 1; drop table materials")
    assert "error" in agent.run_sql("select password_hash from users")
    # 即使用 WITH 包裝寫入，READ ONLY 交易也會擋下
    assert "error" in agent.run_sql("with x as (insert into customers(code,name,note) values('ZZ','','') returning 1) select * from x")
    assert agent.run_sql("select count(*) as n from materials") == {"columns": ["n"], "rows": [[0]]}


def test_recognize_master_multi_page(monkeypatch):
    """多頁總表：每頁各辨識一次，依頁序合併；某頁失敗時保留其他頁並寫警告。"""
    from types import SimpleNamespace
    from app.services import llm

    pages = {"p1": {"rows": [{"spec": "A", "pcs_per_box": 100}], "warnings": ["表頭模糊"]},
             "p2": None,
             "p3": {"rows": [{"spec": "C1", "pcs_per_box": 1}, {"spec": "C2", "pcs_per_box": 2}]}}
    seen = []

    def fake(system, text, images, **k):
        assert len(images) == 1
        seen.append(text)
        if pages[images[0]] is None:
            raise llm.LLMError("逾時")
        return pages[images[0]]

    monkeypatch.setattr(llm, "ask_json", fake)
    cust = SimpleNamespace(code="U2", default_pallet=None, default_carton=None)
    r = recognize.recognize_master(["p1", "p2", "p3"], cust, [])
    assert [x["spec"] for x in r["rows"]] == ["A", "C1", "C2"]
    assert r["warnings"][0] == "第 1 頁：表頭模糊"
    assert r["warnings"][1].startswith("第 2 頁：辨識失敗")
    assert len(r["raw"]) == 3 and r["raw"][1] is None
    assert all("共 3 頁" in t for t in seen)

    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: (_ for _ in ()).throw(llm.LLMError("掛了")))
    try:
        recognize.recognize_master(["p1"], cust, [])
        raise AssertionError("應該丟錯")
    except llm.LLMError as e:
        assert str(e) == "掛了"


def test_packing_warns_when_vendor_differs(db, monkeypatch):
    """包裝單上的廠商編號跟使用者選的客戶不同時要提醒，但以使用者選的客戶為準。"""
    from types import SimpleNamespace
    from app.models import Customer
    from app.routes import upload
    from app.services import llm, photos

    cust = Customer(code="U2", name="U2")
    db.add(cust)
    db.flush()
    monkeypatch.setattr(photos, "to_data_url", lambda *a, **k: "data:")
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {
        "sheet_no": "K1", "vendor_code": "TQC-L3-7970",
        "items": [{"order_no": "MV1", "line_no": "0010", "spec": "#8", "qty_mpcs": "1", "pcs_per_pack": 100}]})
    r = upload._packing_result(db, SimpleNamespace(path="x"), cust)
    assert r["header"]["customer_code"] == "U2" and r["customer_id"] == cust.id
    assert "TQC-L3-7970" in r["warnings"][0] and "U2" in r["warnings"][0]


def test_db_uses_taiwan_time(db):
    """紀錄時間由資料庫 now() 產生，連線時區必須是台灣，否則畫面上的時間會慢 8 小時。"""
    from datetime import datetime
    from sqlalchemy import text
    assert db.execute(text("show timezone")).scalar() == "Asia/Taipei"
    now = db.execute(text("select now()::timestamp")).scalar()
    assert abs((now - datetime.now()).total_seconds()) < 120


def test_master_warns_when_box_count_wrong():
    raw = {"rows": [{"spec": "#10", "pack_type": "袋裝", "pcs_per_pack": 100, "packs_per_box": 25, "pcs_per_box": 2000}]}
    out = recognize.normalize_master(raw, set())
    assert any("對不起來" in w for w in out["warnings"])
    assert "手寫改成" in recognize.MASTER_SYSTEM
