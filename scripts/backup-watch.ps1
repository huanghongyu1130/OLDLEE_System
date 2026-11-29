# 常駐程式：每秒看一次網頁有沒有按「立即備份」，有就執行 backup.ps1。
# 由工作排程器在開機時啟動一次（見 docs\備份與還原.md），之後一直在背景跑。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File scripts\backup-watch.ps1
param([string]$Database = "oldlee", [int]$Seconds = 1)
$root = Split-Path $PSScriptRoot -Parent
$db = $null

while ($true) {
    try {
        # 容器重建後 id 會變，所以查不到時重新找
        if (-not $db) { Push-Location $root; $db = (docker compose ps -q db 2>$null); Pop-Location }
        if ($db) {
            $req = ((docker exec $db psql -U oldlee -d $Database -tAc "SELECT value FROM app_settings WHERE key = 'backup_request'" 2>$null) -join "").Trim()
            if ($LASTEXITCODE -ne 0) { $db = $null }
            elseif ($req) {
                & powershell -NoProfile -ExecutionPolicy Bypass -File "$PSScriptRoot\backup.ps1" -Database $Database -IfRequested
            }
        }
    } catch { $db = $null }
    Start-Sleep -Seconds $Seconds
}
