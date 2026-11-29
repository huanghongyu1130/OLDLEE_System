"""拍照辨識：總表正規化、包裝單辨識、項次對應總表列（SPEC §6）。"""
import re

from app.models import PACK_TYPES, Customer, Material, MasterRow
from app.services import llm

VENDOR_RE = re.compile(r"TQC-([A-Z0-9]+)-(\d+)", re.I)

MASTER_SYSTEM = """你是螺絲包裝廠的資料整理助理。使用者會給你客戶「包裝明細總表」的照片（可能多張、可能有表格線歪斜）。
請把整份總表正規化成 JSON。欄位值只用印刷字，手寫字不要寫進欄位。
但如果某格的印刷內容被手寫改過（劃掉、覆寫、旁邊另寫新的數字或尺寸），要在 warnings 寫出
「<規格> <包裝方式> 的 <欄位>：印刷是 X，手寫改成 Y，請確認要用哪個」，讓使用者決定；
單純的圈選、打勾、手寫編號或簽名不用提。

每一列代表「一個料件 × 一種包裝方式」，欄位：
- spec：螺絲規格欄的完整原文。格子裡有中文就連中文一起保留，不要拆到別的欄位、不要翻譯或省略，
  例如 "#10 X 1-1/2\\" 穿華司"、"#8 X 1/2\\" 路銹寶"、"#12-14 x 1\\""（中文是品項的一部分，"#10 X 1-1/2\\"" 和 "#10 X 1-1/2\\" 穿華司" 是不同料件）
- item_code：品項代碼。若原表是範圍寫法（如 "121434SD1B-12142SD1B" 對應多個規格），請依規律展開成該列自己的代碼（例如 #12-14x1" → "121401SD1B" 這種猜測要保守：無法確定就留空字串）
- item_desc：表上另有「品項／品名」欄時，該欄的中文說明照原文完整保留（例如 "黑鐵鑽尾"、"黑鐵PANCAKE"）；
  沒有這一欄就空字串（規格欄裡的中文留在 spec，不要搬過來）
- pack_type：只能是 "袋裝"、"盒裝"、"散裝" 其中之一
- pcs_per_pack：每袋或每盒支數；散裝填 0
- packs_per_box：每箱袋/盒數；散裝填 0
- pcs_per_box：每箱支數（袋裝、盒裝時應等於 pcs_per_pack × packs_per_box；表上對不起來就照表填，並寫進 warnings）
- boxes_per_pallet：每架（棧板）箱數
- order_ref：該列對應的訂單號碼（若有印刷的話），否則空字串
- note：該列的其他印刷備註
- materials：這一列包裝要消耗的包材陣列，每個元素：
  {"material_id": 從下方包材清單挑選的 id，找不到就 null,
   "material_text": 你從表上讀到的包材描述（例如 "小袋 20x25cm"、"外箱 27x27x16cm"）,
   "level": "pack"（每袋/盒）| "box"（每箱）| "pallet"（每架）,
   "qty_per": 每單位用幾個（整數）}
  一般至少包含：小袋或小盒（pack，散裝沒有）、外箱（box）、棧板（pallet）。
  表頭或備註提到的貼標、QR code 貼紙、封膜等附屬耗材，也請依其單位加入。
  表上沒寫外箱或棧板時，使用客戶預設值。

只輸出 JSON：{"rows": [...], "warnings": ["你不確定的地方"]}"""

PACKING_SYSTEM = """你是螺絲包裝廠的資料整理助理。使用者會給你一張「包裝單」照片。只讀印刷字，忽略所有手寫字、圈選與印章。
輸出 JSON：
{"sheet_no": 右上「單號」（例如 K2611052）,
 "sheet_date": 「日期」原文（民國年，例如 "115/11/18"）,
 "vendor_code": 形如 TQC-XX-NNNN 的編號（例如 "TQC-L3-7970"）,
 "items": [ {
   "order_no": 「訂單號碼」（例如 MV609037）,
   "line_no": 「項次」4 位數字字串（例如 "0010"）,
   "spec": 產品規格中的螺絲規格（例如 "#10-14X1-1/2"）,
   "cust_part": CUST PART（例如 "10112MD1B"）,
   "description": 產品規格中文描述＋英文 Description 合併成一行,
   "qty_mpcs": 「數量(MPCS)」數字（單位為千支，例如 2000.00 → 2000）,
   "pack_type": "袋裝" | "盒裝" | "散裝"（依包裝方式與訂單備註判斷：備註寫「散裝」就是散裝，即使包裝方式寫 PCS/BAG；寫「支/盒」就是盒裝；其餘袋裝）,
   "pcs_per_pack": 每袋/盒支數（例如 "250 PCS/BAG" → 250；散裝填 0）,
   "pcs_per_box_hint": 若是散裝，包裝方式的支數（例如 "13M PCS/BAG" → 13000），否則 0,
   "delivery_date": 「交貨期」原文
 } ],
 "notes": 「訂單備註」印刷文字原文,
 "warnings": ["你不確定的地方"]}
只輸出 JSON。"""

MATCH_SYSTEM = """你負責把包裝單的項次對應到客戶總表的某一列。
判斷依據（重要性由高到低）：規格（注意寫法差異，例如 "#10-14X1-1/2" 與 "#10 X 1-1/2\\"" 可能是同一個）、
CUST PART 與品項代碼的編碼規律、包裝種類、每袋/盒支數、品項說明。
同規格有多個品項時，必須用 CUST PART / 品項說明區分；無法確定就回傳 null，不要硬猜。
總表規格後面的中文（例如「穿華司」「路銹寶」）是品項的一部分，要跟包裝單的中文描述比對：包裝單沒提到穿華司，就不要對到穿華司那列。
包裝種類和每袋/盒支數必須跟總表列相同（例如 100 支/袋 和 250 支/盒 是不同列），不同就不是那一列。
只輸出 JSON：{"matches": [{"line_no": "0010", "master_row_id": 數字或 null, "reason": "簡短理由"}]}"""


def _int(v, default=0) -> int:
    try:
        return int(round(float(str(v).replace(",", "").strip())))
    except (TypeError, ValueError):
        return default


def parse_vendor(code: str) -> tuple[str, str] | None:
    m = VENDOR_RE.search(code or "")
    return (m.group(1).upper(), m.group(2)) if m else None


def material_catalog(materials: list[Material]) -> str:
    return "\n".join(f"id={m.id} | {m.category} | {m.name} | {m.spec}" for m in materials) or "（目前沒有任何包材）"


def normalize_master(data: dict, material_ids: set[int]) -> dict:
    rows = []
    for r in data.get("rows", []):
        pack_type = r.get("pack_type") if r.get("pack_type") in PACK_TYPES else "袋裝"
        mats = []
        for m in r.get("materials", []) or []:
            mid = m.get("material_id")
            mid = mid if isinstance(mid, int) and mid in material_ids else None
            level = m.get("level") if m.get("level") in ("pack", "box", "pallet") else "box"
            mats.append({"material_id": mid, "material_text": str(m.get("material_text") or ""),
                         "level": level, "qty_per": max(1, _int(m.get("qty_per"), 1))})
        rows.append({
            "spec": str(r.get("spec") or "").strip(),
            "item_code": str(r.get("item_code") or "").strip(),
            "item_desc": str(r.get("item_desc") or "").strip(),
            "pack_type": pack_type,
            "pcs_per_pack": 0 if pack_type == "散裝" else _int(r.get("pcs_per_pack")),
            "packs_per_box": 0 if pack_type == "散裝" else _int(r.get("packs_per_box")),
            "pcs_per_box": _int(r.get("pcs_per_box")),
            "boxes_per_pallet": _int(r.get("boxes_per_pallet"), 48) or 48,
            "total_qty": None,
            "order_ref": str(r.get("order_ref") or ""),
            "note": str(r.get("note") or ""),
            "materials": mats,
        })
    warnings = [str(w) for w in data.get("warnings", []) or []]
    for r in rows:
        if r["pack_type"] != "散裝" and r["pcs_per_pack"] and r["pcs_per_pack"] * r["packs_per_box"] != r["pcs_per_box"]:
            warnings.append(f"{r['spec']} {r['pack_type']}：每袋/盒 {r['pcs_per_pack']:,} 支 × 每箱 {r['packs_per_box']:,} 袋/盒"
                            f" 跟每箱支數 {r['pcs_per_box']:,} 對不起來，請看原圖確認")
    return {"rows": rows, "warnings": warnings}


MASTER_WORKERS = 3  # 多頁總表同時辨識的頁數


def recognize_master(image_urls: list[str], customer: Customer, materials: list[Material]) -> dict:
    """總表可能很多頁：每頁各問一次模型（同時最多 3 頁），再依頁序合併。
    部分頁失敗時保留其他頁的結果，失敗頁寫進 warnings；全部失敗才丟 LLMError。"""
    from concurrent.futures import ThreadPoolExecutor

    # 先在主執行緒取好所有資料，執行緒裡只呼叫模型，不碰資料庫 session
    defaults = (f"客戶 {customer.code} 預設棧板：{customer.default_pallet.name if customer.default_pallet else '未設定'}；"
                f"預設外箱：{customer.default_carton.name if customer.default_carton else '未設定'}")
    text = f"{defaults}\n\n包材清單：\n{material_catalog(materials)}\n\n請正規化這份總表。"
    ids = {m.id for m in materials}
    n = len(image_urls)

    def one(i):
        page = text if n == 1 else f"{text}\n這是總表的第 {i + 1} 頁（共 {n} 頁），只整理這一頁上的列；表頭可能只印在第 1 頁。"
        try:
            return llm.ask_json(MASTER_SYSTEM, page, [image_urls[i]], purpose="辨識總表"), None
        except llm.LLMError as e:
            return None, str(e)

    with ThreadPoolExecutor(max_workers=MASTER_WORKERS) as pool:
        results = list(pool.map(one, range(n)))
    if all(err for _, err in results):
        raise llm.LLMError(results[0][1] if n == 1 else f"{n} 頁都辨識失敗：{results[0][1]}")
    rows, warnings = [], []
    for i, (raw, err) in enumerate(results):
        tag = f"第 {i + 1} 頁：" if n > 1 else ""
        if err:
            warnings.append(f"{tag}辨識失敗（{err}），這頁的列請手動補上")
            continue
        r = normalize_master(raw, ids)
        rows += r["rows"]
        warnings += [tag + w for w in r["warnings"]]
    return {"raw": [raw for raw, _ in results], "rows": rows, "warnings": warnings}


def normalize_packing(data: dict) -> dict:
    items = []
    for i, it in enumerate(data.get("items", []) or []):
        pack_type = it.get("pack_type") if it.get("pack_type") in PACK_TYPES else "袋裝"
        line = re.sub(r"\D", "", str(it.get("line_no") or "")) or f"{(i + 1) * 10:04d}"
        items.append({
            "order_no": str(it.get("order_no") or "").strip(),
            "line_no": line.zfill(4),
            "spec": str(it.get("spec") or "").strip(),
            "cust_part": str(it.get("cust_part") or "").strip(),
            "description": str(it.get("description") or "").strip(),
            "qty": round(float(str(it.get("qty_mpcs") or 0).replace(",", "") or 0) * 1000),
            "pack_type": pack_type,
            "pcs_per_pack": 0 if pack_type == "散裝" else _int(it.get("pcs_per_pack")),
            "delivery_date": str(it.get("delivery_date") or ""),
            "master_row_id": None,
            "match_reason": "",
        })
    vendor = str(data.get("vendor_code") or "").strip().upper()
    parsed = parse_vendor(vendor)
    return {
        "sheet_no": str(data.get("sheet_no") or "").strip(),
        "sheet_date": str(data.get("sheet_date") or ""),
        "vendor_code": vendor,
        "customer_code": parsed[0] if parsed else "",
        "items": items,
        "notes": str(data.get("notes") or ""),
        "warnings": [str(w) for w in data.get("warnings", []) or []],
    }


def recognize_packing(image_url: str) -> dict:
    raw = llm.ask_json(PACKING_SYSTEM, "請辨識這張包裝單。", [image_url], purpose="辨識包裝單")
    return {"raw": raw, **normalize_packing(raw)}


def match_rows(items: list[dict], rows: list[MasterRow]) -> list[dict]:
    """為每個項次填上 master_row_id（找不到為 None）。"""
    if not rows:
        return items
    valid = {r.id for r in rows}
    catalog = "\n".join(f"id={r.id} | 總表「{r.sheet.name}」| {r.label}" for r in rows)
    lines = "\n".join(
        f"line_no={it['line_no']} | 規格 {it['spec']} | CUST PART {it['cust_part']} | {it['pack_type']} "
        f"| {it['pcs_per_pack']}支/袋盒 | {it['description']}" for it in items)
    data = llm.ask_json(MATCH_SYSTEM, f"總表列：\n{catalog}\n\n包裝單項次：\n{lines}", purpose="對應總表列")
    by_line = {str(m.get("line_no")): m for m in data.get("matches", []) or []}
    for it in items:
        m = by_line.get(it["line_no"]) or {}
        rid = m.get("master_row_id")
        it["master_row_id"] = rid if isinstance(rid, int) and rid in valid else None
        it["match_reason"] = str(m.get("reason") or "")
    return items
