# 實作計畫（v1）

| # | 步驟 | 驗證方式 |
|---|---|---|
| 1 | 專案骨架：FastAPI、設定、資料庫連線、`docker-compose.yml` | 容器能起來，`/healthz` 回 200 |
| 2 | 資料模型（SPEC §3）＋ 啟動時自動建表 ＋ 建立 admin | 資料表建立完成，能用 admin 登入 |
| 3 | 計算與庫存邏輯 `services/inventory.py`（SPEC §4、§5） | pytest：計算、預扣、出貨、超重退板、往回退 |
| 4 | LLM 介面 `services/llm.py`：總表正規化、包裝單辨識、總表列對應 | pytest 用假 LLM 驗證解析和擋下的邏輯 |
| 5 | 頁面：登入、首頁、客戶、包材、總表、料件、包裝單、上傳核對、帳號、操作紀錄 | 瀏覽器實際操作一輪 |
| 6 | 查詢 agent（READ ONLY SQL 工具） | pytest：寫入語句會被擋 |
| 7 | Excel 匯出 | 下載檔案用 openpyxl 讀回驗證 |
| 8 | 用 docker compose 啟動，跑完整流程，開瀏覽器 | 手動流程：建客戶 → 建包材 → 建總表 → 包裝單 → 推進到已出貨，數字正確 |

目錄結構：

```
app/
  main.py          進入點、路由註冊
  config.py        環境變數
  db.py            engine 和 session
  models.py        資料表
  auth.py          登入和密碼
  rocdate.py       民國日期
  services/
    inventory.py   計算、狀態流程、扣帳
    llm.py         OpenAI 相容呼叫和提示詞
    recognize.py   辨識流程（總表、包裝單）
    agent.py       查詢 agent
    excel.py       匯出
    photos.py      照片儲存
  routes/          各頁面路由
  templates/       Jinja2 樣板
  static/          CSS
tests/
Dockerfile
docker-compose.yml
.env.example
```
