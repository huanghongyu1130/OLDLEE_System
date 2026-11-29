# 包裝庫存系統

拍照上傳總表和包裝單，交給 LLM 辨識並核對後，系統會追蹤料件和包材的預扣、出貨與庫存。規格見 [docs/SPEC.md](docs/SPEC.md)，需求和待確認事項見 [docs/需求與待確認.md](docs/需求與待確認.md)。

## 啟動

1. 複製 `.env.example` 成 `.env`，填入 `SECRET_KEY`、`ADMIN_PASSWORD` 和 LLM 設定（`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`）。
2. 執行 `docker compose up -d --build`。
3. 本機打開 http://localhost:8000 ；手機連同一個 Wi-Fi，打開 `http://<這台電腦的IP>:8000`。

改了 `.env` 後要執行 `docker compose up -d` 讓設定生效。

## 第一次使用的順序

1. **包材**：建立小袋、小盒、外箱、棧板和附屬耗材，並登記入庫數量。
2. **客戶**：建立 U2、L3 等客戶，設定預設棧板和預設外箱。
3. **拍照上傳 → 總表**：辨識完成後核對，填入總額，再確認寫入。
4. **拍照上傳 → 包裝單**：辨識完成後核對對應的總表列，再確認建立。
5. **包裝單詳細頁**：依序推進狀態：待轉 → 製作（預扣）→ 待出貨 → 已出貨（正式扣除）。

## 資料

- 資料庫：Docker volume `pgdata`
- 原始照片：Docker volume `uploads`，永久保存

備份指令：

```
docker compose exec db pg_dump -U oldlee oldlee > backup.sql
```

## 開發

```
docker compose up -d db
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
docker compose exec db psql -U oldlee -c "CREATE DATABASE oldlee_test"   # 只需一次
.venv/Scripts/python -m pytest tests
```
