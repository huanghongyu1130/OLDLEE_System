# 從備份還原。
#   列出本機與雲端有哪些備份：  scripts\restore.ps1 -List
#   還原到測試資料庫（不影響正式資料）：scripts\restore.ps1 -File oldlee_2026-11-26_2200.dump -Target oldlee_restoretest
#   還原正式資料（會覆蓋現在的資料，會先自動備份一次）：scripts\restore.ps1 -File oldlee_2026-11-26_2200.dump -Photos
# 本機找不到檔案時會自動從雲端（BACKUP_REMOTE）下載。
param([string]$File, [string]$Target = "oldlee", [switch]$Photos, [switch]$List, [switch]$Yes)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$conf = @{}
if (Test-Path "$root\.env") {
    Get-Content "$root\.env" -Encoding UTF8 | Where-Object { $_ -match '^\s*([A-Za-z_]+)\s*=\s*(.*)$' } |
        ForEach-Object { $conf[$matches[1]] = $matches[2].Trim().Trim('"') }
}
$dir = if ($conf.BACKUP_DIR) { $conf.BACKUP_DIR } else { "$root\backups" }
. "$PSScriptRoot\_rclone.ps1"
function Assert-Ok([string]$step) { if ($LASTEXITCODE -ne 0) { throw "$step 失敗 (exit $LASTEXITCODE)" } }

Push-Location $root
try { $db = (docker compose ps -q db); $app = (docker compose ps -q app) } finally { Pop-Location }
if (-not $db) { throw "找不到資料庫容器，請先啟動系統（docker compose up -d）" }
$cloud = Get-CloudRemote $conf $db "oldlee"
$remote = if ($cloud) { $cloud.Remote } else { $null }
$rclone = if ($cloud) { $cloud.Rclone } else { $null }

if ($List) {
    Write-Host "== 本機 $dir\db =="
    Get-ChildItem "$dir\db\*.dump" -ErrorAction SilentlyContinue | Sort-Object Name | ForEach-Object { "{0}  {1:N0} KB" -f $_.Name, ($_.Length / 1KB) }
    if ($remote) { Write-Host "== 雲端 $remote/db =="; & $rclone lsf "$remote/db" }
    exit 0
}
if (-not $File) { throw "請用 -File 指定要還原的備份檔名（先用 -List 看有哪些）" }

$name = Split-Path $File -Leaf
$local = if (Test-Path $File) { (Resolve-Path $File).Path } else { "$dir\db\$name" }
if (-not (Test-Path $local)) {
    if (-not $remote) { throw "本機找不到 $local，也沒有設定雲端" }
    Write-Host "本機沒有，從雲端下載 $name"
    & $rclone copy "$remote/db/$name" "$dir\db"; Assert-Ok "下載"
    if (-not (Test-Path $local)) { throw "雲端也找不到 $name" }
}

if ($Target -eq "oldlee") {
    if (-not $Yes) {
        Write-Host "這會用 $name 覆蓋「正式資料」，現在的資料會被取代（還原前會先自動備份一次）。"
        if ((Read-Host "確定要還原請輸入 YES") -ne "YES") { Write-Host "已取消"; exit 1 }
    }
    & "$PSScriptRoot\backup.ps1"; Assert-Ok "還原前備份"
}

docker cp $local "${db}:/tmp/restore.dump" | Out-Null; Assert-Ok "複製備份檔"
$exists = docker exec $db psql -U oldlee -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$Target'"
if (-not $exists) { docker exec $db createdb -U oldlee $Target; Assert-Ok "建立資料庫" }
if ($Target -eq "oldlee" -and $app) { docker stop $app | Out-Null }  # 還原時先停系統，避免有人同時在寫
try {
    docker exec $db pg_restore -U oldlee -d $Target --clean --if-exists --no-owner --single-transaction /tmp/restore.dump
    Assert-Ok "還原資料庫"
} finally {
    docker exec $db rm -f /tmp/restore.dump | Out-Null
    if ($Target -eq "oldlee" -and $app) { docker start $app | Out-Null }
}
Write-Host "資料庫已還原到 $Target"

if ($Photos) {
    if ($remote) { & $rclone copy "$remote/uploads" "$dir\uploads" --ignore-existing; Assert-Ok "下載照片" }
    if (-not $app) { throw "找不到系統容器，照片沒有還原" }
    docker cp "$dir\uploads\." "${app}:/data/uploads" | Out-Null; Assert-Ok "還原照片"
    Write-Host "照片已還原"
}
