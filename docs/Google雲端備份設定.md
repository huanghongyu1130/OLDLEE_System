# Google 雲端備份設定（自己的 OAuth 用戶端）

rclone 內建、大家共用的 Google 登入用戶端在 2026 年內會停用，所以備份改用自己在 Google Cloud 建的用戶端。
**這份設定只要做一次**；之後部署到其他主機，沿用同一組 `GDRIVE_CLIENT_ID` / `GDRIVE_CLIENT_SECRET` 即可（見最後一節）。

目前已建好：
- Google Cloud 專案：`oldlee-backup`（OLDLEE-backup）
- 用戶端：「OLDLEE 系統備份」（電腦版應用程式）
- 說明／隱私權政策頁：<https://huanghongyu1130.github.io/oldlee-backup/>（GitHub repo `huanghongyu1130/oldlee-backup`，Google 要求正式版一定要有這兩個網址）
- 發布狀態：實際運作中（正式版，授權不會 7 天過期；只用非機密範圍、沒有標誌，所以不需要送審）

## 從頭建立的步驟

1. 建立專案：<https://console.cloud.google.com/projectcreate>，名稱 `OLDLEE-backup`。
   ![建立專案](images/gdrive/01-建立專案.jpg)
2. 啟用 Google Drive API：API 程式庫搜尋 Google Drive API → 「啟用」。
   ![啟用 Drive API](images/gdrive/02-啟用DriveAPI.jpg)
3. Google Auth Platform › 總覽 → 「開始」。
   ![開始](images/gdrive/03-驗證平台開始.jpg)
   - 應用程式名稱 `OLDLEE 備份`、使用者支援電子郵件選自己的信箱。
     ![應用程式資訊](images/gdrive/04-應用程式資訊.jpg)
   - 目標對象選 **外部**。
     ![外部](images/gdrive/05-目標對象外部.jpg)
   - 聯絡資訊填信箱 → 勾選同意《Google API 服務：使用者資料政策》→ 建立。
     ![同意政策](images/gdrive/06-同意政策.jpg)
4. 用戶端 › 建立用戶端：類型 **電腦版應用程式**，名稱 `OLDLEE 系統備份` → 建立。
   跳出的視窗裡有用戶端 ID 和**用戶端密鑰（關掉後就看不到了）**，馬上填進 `.env`：
   ```
   GDRIVE_CLIENT_ID=xxxxxxxx.apps.googleusercontent.com
   GDRIVE_CLIENT_SECRET=GOCSPX-xxxxxxxx
   ```
   ![建立電腦版用戶端](images/gdrive/07-建立電腦版用戶端.jpg)
5. 資料存取權 › 新增或移除範圍：手動輸入 `https://www.googleapis.com/auth/drive.file` → 新增至資料表 → 更新 → Save。它會出現在「非機密範圍」。
   ![drive.file](images/gdrive/08-資料存取權drive.file.jpg)
6. 品牌：填應用程式首頁、隱私權政策連結，授權網域加 `huanghongyu1130.github.io` → 儲存。
   （少了這兩個網址或網域，「發布應用程式」按鈕會一直是灰的。）
   ![品牌網址與授權網域](images/gdrive/09-品牌網址與授權網域.jpg)
7. 目標對象 → 「發布應用程式」→ 確認。狀態變成「實際運作中」。
   ![發布確認](images/gdrive/10-發布確認.jpg)
   ![實際運作中](images/gdrive/11-實際運作中.jpg)
8. 重新啟動系統讓它讀到新的 `.env`：`docker compose up -d --force-recreate app`
9. 在**主機**打開 <http://localhost:8000/settings> →「備份」→ 登入 Google（已登入過的按「換帳號」）。

## 部署到另一台主機

1. 複製專案，`.env` 裡帶上同一組 `GDRIVE_CLIENT_ID` / `GDRIVE_CLIENT_SECRET`（同一個用戶端可以給很多台主機用）。
2. **`BACKUP_CRYPT_PASSWORD` 每台主機各自產生一組新的**，並請對方抄下來放在主機以外的地方。
3. 主機安裝 rclone：`winget install Rclone.Rclone`。
4. `docker compose up -d --build`，在那台主機上用對方要放備份的 Google 帳號登入（設定頁 › 備份）。
5. 手動跑一次 `scripts\backup.ps1`，確認 `backup.log` 有「已上傳到雲端」。
6. 建立兩個工作排程：「OLDLEE 每晚備份」和「OLDLEE 立即備份」常駐程式（見 [備份與還原.md](備份與還原.md)）。

注意：`drive.file` 是「每個用戶端各自分開」的。換了用戶端以後，新的看不到舊用戶端建立的備份資料夾，所以雲端硬碟裡可能會有兩個 `OLDLEE_backup`，舊的可以手動刪掉。
