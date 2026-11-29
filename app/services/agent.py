"""AI 助理：唯讀 SQL 查詢，加上包材與包裝單的寫入工具（app/services/agent_actions.py）。"""
import json
import re
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from app.db import Base, engine
from app.services import agent_actions, llm

MAX_STEPS = 12
MAX_ROWS = 200

SCHEMA_NOTES = """資料表說明（數量單位一律為「支」或「個」）：
- customers：客戶。code 為 U2、L3 等。
- materials：包材。stock_qty 目前總額、reserved_qty 預扣量，可用量 = stock_qty - reserved_qty，safety_qty 安全量。
- material_txns：包材異動。kind：入庫/調整/預扣/釋放/出貨扣除/退回消耗/沖回出貨。stock_delta、reserved_delta 為異動量。
- master_sheets：總表。master_rows：總表列（料件 × 包裝方式），total_qty 總額（NULL＝不限量，沒有上限、不算剩餘量）、reserved_qty 預扣、shipped_qty 已出貨；
  剩餘量 = total_qty - shipped_qty，預扣後 = total_qty - shipped_qty - reserved_qty。
- master_row_materials：總表列的包材耗用規則，level：pack 每袋/盒、box 每箱、pallet 每架；qty_per 每單位用量。
- packing_orders：包裝單（一張紙）。status：進單/待轉/製作/待出貨/已出貨；result：銷單/超重退板；returned_pallets 退回板數。
- packing_items：包裝單項次。order_no 訂單號碼（主要識別）、qty 數量、packs/boxes/pallets 袋盒/箱/架數、shipped_qty 實際出貨。
- packing_item_materials：項次的包材計畫用量 planned_qty 與實際用量 actual_qty。
- status_logs：狀態變更紀錄；users：使用者；audit_logs：操作紀錄。"""

SYSTEM = f"""你是螺絲包裝廠庫存系統的 AI 助理，用繁體中文回答。
需要資料時呼叫 run_sql（PostgreSQL，只允許單一 SELECT / WITH 查詢）。回答要附上關鍵數字，日期用民國年。
你也可以直接修改資料（呼叫後立即寫入，不會再請使用者確認）：
- 包材：create_material 新增、stock_material 入庫或盤點調整、set_safety_qty 設安全量
- 包裝單：advance_packing 往前推一步、rollback_packing 往回退一步
修改規則：
- 動手前先用 run_sql 查清楚對象（包材 id、包裝單目前狀態），新增包材前確認沒有同名或同尺寸的。
- 數量、出貨結果（銷單／超重退板與退回板數）、退回時已消耗的包材，使用者沒說就先問，絕對不要自己編。
- 對象有好幾個可能時先列出來問使用者，不要猜。
- 包材名稱格式「分類 尺寸」，例如「小盒 12.5x11x19cm」；從總表補包材時把總表原文放進 source_text。
- 推進一次只走一步；使用者要從進單一路推到已出貨，就依序呼叫多次。
- 做完用一兩句話（或表格）說明改了什麼、改完的數字。其他資料（總表、客戶、帳號）目前不能用你修改，請使用者到對應頁面操作。
呈現方式：只要有兩筆以上資料、或要比較多個數字，一律用 Markdown 表格呈現（欄名用中文，數字加千分位，不要放 id 欄）；
表格前用一句話說結論，表格後最多補一兩句提醒。只有單一數字的問題才用一句話回答。
{SCHEMA_NOTES}

資料表欄位：
{{schema}}"""

TOOLS = [{
    "type": "function",
    "function": {
        "name": "run_sql",
        "description": "在唯讀交易中執行一個 SELECT 查詢，最多回傳 200 列。",
        "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]},
    },
}]


def schema_text() -> str:
    return "\n".join(f"- {t.name}({', '.join(c.name for c in t.columns if 'password' not in c.name)})"
                     for t in Base.metadata.sorted_tables)


def _jsonable(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def run_sql(sql: str) -> dict:
    sql = sql.strip().rstrip(";")
    if ";" in sql or not re.match(r"^\s*(select|with)\b", sql, re.I):
        return {"error": "只允許單一 SELECT 或 WITH 查詢"}
    if re.search(r"password", sql, re.I):
        return {"error": "不可查詢密碼欄位"}
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = 5000"))
            res = conn.execute(text(sql))
            cols = list(res.keys())
            rows = [[_jsonable(v) for v in r] for r in res.fetchmany(MAX_ROWS)]
            return {"columns": cols, "rows": rows}
        except Exception as e:  # 查詢錯誤回給模型自行修正
            return {"error": str(e).splitlines()[0][:300]}
        finally:
            trans.rollback()


def ask(question: str, history: list[dict] | None = None, user_id: int | None = None) -> dict:
    """回傳 {"answer": str, "queries": [sql...], "actions": [寫入結果...]}。"""
    messages = [{"role": "system", "content": SYSTEM.replace("{schema}", schema_text())}]
    messages += history or []
    messages.append({"role": "user", "content": question})
    queries, actions = [], []
    tools = TOOLS + (agent_actions.TOOLS if user_id else [])
    for _ in range(MAX_STEPS):
        msg = llm.chat(messages, tools=tools, purpose="AI 助理")
        calls = msg.get("tool_calls") or []
        if not calls:
            return {"answer": msg.get("content") or "", "queries": queries, "actions": actions}
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for c in calls:
            name = (c.get("function") or {}).get("name", "")
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except (KeyError, ValueError, TypeError):
                args = {}
            if user_id and name in agent_actions.NAMES:
                result = agent_actions.run(name, args, user_id)
                actions.append(result)
            else:
                sql = str(args.get("sql", ""))
                queries.append(sql)
                result = run_sql(sql)
            messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                             "content": json.dumps(result, ensure_ascii=False)})
    return {"answer": "步驟過多，請把問題問得更具體一點。", "queries": queries, "actions": actions}
