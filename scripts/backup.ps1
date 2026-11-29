# 每晚自動備份：資料庫完整匯出 + 上傳的照片，再上傳到雲端（系統「設定 › 備份」有登入 Google 帳號才上傳）。
# 保留規則：每天一份留 365 天；每年 1 月 1 日那份永久保留。照片只增不刪。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File scripts\backup.ps1
#   加 -IfRequested：只有網頁上按了「立即備份」才跑（由常駐的 backup-watch.ps1 呼叫），沒有要求就直接結束
# 設定（.env）：BACKUP_DIR 備份資料夾（預設專案底下的 backups）、BACKUP_CRYPT_PASSWORD 雲端加密密碼；
#   進階：BACKUP_REMOTE 直接指定自己用 rclone config 設好的遠端
param([string]$Database = "oldlee", [switch]$IfRequested)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$conf = @{}
if (Test-Path "$root\.env") {
    Get-Content "$root\.env" -Encoding UTF8 | Where-Object { $_ -match '^\s*([A-Za-z_]+)\s*=\s*(.*)$' } |
        ForEach-Object { $conf[$matches[1]] = $matches[2].Trim().Trim('"') }
}
$dir = if ($conf.BACKUP_DIR) { $conf.BACKUP_DIR } else { "$root\backups" }
. "$PSScriptRoot\_rclone.ps1"
$keepDays = 365
New-Item -ItemType Directory -Force "$dir\db", "$dir\uploads" | Out-Null
$log = "$dir\backup.log"
function Write-Log($msg) { Add-Content $log ("{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg) -Encoding UTF8; Write-Host $msg }
function Invoke-Native([string]$step) {
    # 前一個外部指令失敗就丟出錯誤，錯誤訊息帶步驟名稱
    if ($LASTEXITCODE -ne 0) { throw "$step (exit $LASTEXITCODE)" }
}

Push-Location $root
try {
    $db = (docker compose ps -q db); Invoke-Native "find-db"
    $app = (docker compose ps -q app); Invoke-Native "find-app"
    if (-not $db -or -not $app) { throw "find-containers" }
} finally { Pop-Location }

function Set-Status([string]$key, [string]$value) {
    # 寫進系統資料庫，首頁會讀來顯示提醒（只放英數字，避免編碼問題）
    $sql = "INSERT INTO app_settings(key, value) VALUES ('$key', '$value') ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
    docker exec $db psql -q -U oldlee -d $Database -c $sql | Out-Null
}
function Get-Status([string]$key) {
    ((docker exec $db psql -U oldlee -d $Database -tAc "SELECT value FROM app_settings WHERE key = '$key'") -join "").Trim()
}

# 網頁「立即備份」：網頁寫入 backup_request，這裡看到才跑
if ($IfRequested -and -not (Get-Status "backup_request")) { exit 0 }
# 已經有一份在跑（2 小時內開始的）就不重複跑
$running = Get-Status "backup_running"
if ($running -and ([datetime]$running) -gt (Get-Date).AddHours(-2)) { Write-Host "已經有備份在執行（$running 開始）"; exit 0 }

$now = Get-Date
$stamp = $now.ToString("yyyy-MM-dd_HHmm")
$iso = $now.ToString("yyyy-MM-ddTHH:mm:ss")
$step = "dump"
try {
    Write-Log ("開始備份 $Database" + $(if ($IfRequested) { "（網頁手動要求）" } else { "" }))
    Set-Status "backup_running" $iso
    Set-Status "backup_request" ""  # 這次就滿足了之前的要求
    Set-Status "backup_last_run" $iso

    # 1. 資料庫：在容器裡匯出成檔案再複製出來（PowerShell 5.1 用管線傳二進位會壞掉）
    $file = "$dir\db\${Database}_$stamp.dump"
    docker exec $db pg_dump -U oldlee -Fc -f /tmp/backup.dump $Database; Invoke-Native "pg_dump"
    docker exec $db pg_restore -l /tmp/backup.dump | Out-Null; Invoke-Native "pg_restore-check"
    docker cp "${db}:/tmp/backup.dump" $file | Out-Null; Invoke-Native "docker-cp-db"
    docker exec $db rm -f /tmp/backup.dump | Out-Null
    Write-Log ("資料庫 → {0}（{1:N0} KB）" -f $file, ((Get-Item $file).Length / 1KB))

    # 2. 照片：整個資料夾複製到本機鏡像（同名檔案內容不會變）
    $step = "photos"
    if ($Database -eq "oldlee") {
        docker cp "${app}:/data/uploads/." "$dir\uploads" | Out-Null; Invoke-Native "docker-cp-uploads"
        $n = (Get-ChildItem "$dir\uploads" -Recurse -File | Measure-Object).Count
        Write-Log "照片 → $dir\uploads（共 $n 個檔）"
    }

    # 3. 本機清舊檔：超過 365 天、而且不是 1 月 1 日那份的才刪
    $step = "prune"
    Get-ChildItem "$dir\db\*.dump" | Where-Object { $_.LastWriteTime -lt $now.AddDays(-$keepDays) -and $_.Name -notmatch '-01-01_' } |
        ForEach-Object { Remove-Item $_.FullName; Write-Log "刪除過期本機備份 $($_.Name)" }

    # 4. 雲端：只上傳新檔，照片不刪；資料庫的舊檔照同樣規則清掉
    $step = "cloud"
    $cloud = Get-CloudRemote $conf $db $Database
    if ($cloud) {
        $remote = $cloud.Remote; $rclone = $cloud.Rclone
        & $rclone copy $file "$remote/db"; Invoke-Native "rclone-db"
        if ($Database -eq "oldlee") { & $rclone copy "$dir\uploads" "$remote/uploads" --ignore-existing; Invoke-Native "rclone-uploads" }
        & $rclone delete "$remote/db" --min-age "${keepDays}d" --exclude "*-01-01_*"; Invoke-Native "rclone-prune"
        Write-Log "已上傳到雲端 $remote"
        Set-Status "backup_result" "ok"
    } else {
        Write-Log "還沒登入備份用的 Google 帳號，這次只存在本機"
        Set-Status "backup_result" "local_only"
    }
    Set-Status "backup_last_ok" $iso
    Write-Log "備份完成"
} catch {
    Write-Log "備份失敗（$step）：$($_.Exception.Message)"
    try { Set-Status "backup_result" "fail:$step" } catch { Write-Log "連狀態都寫不進資料庫：$($_.Exception.Message)" }
    exit 1
} finally {
    try { Set-Status "backup_running" "" } catch { }
}
