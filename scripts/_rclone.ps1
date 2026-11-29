# backup.ps1 / restore.ps1 共用：決定雲端遠端並設定好 rclone。
# 優先用 .env 的 BACKUP_REMOTE（自己用 rclone config 設好的遠端）；
# 沒有的話用系統「設定 › 備份」登入的 Google 帳號（授權存在資料庫），加上 .env 的 BACKUP_CRYPT_PASSWORD 加密。

function Find-Rclone {
    $c = Get-Command rclone -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in "$env:LOCALAPPDATA\Microsoft\WinGet\Links\rclone.exe", "$env:ProgramFiles\rclone\rclone.exe") {
        if (Test-Path $p) { return $p }
    }
    $hit = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter rclone.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $hit.FullName }
    return $null
}

function Get-CloudRemote($conf, [string]$dbContainer, [string]$database) {
    # 回傳 @{ Remote = "遠端:路徑"; Rclone = "rclone.exe 路徑" }；沒有設定雲端就回傳 $null
    $rclone = Find-Rclone
    if ($conf.BACKUP_REMOTE) {
        if (-not $rclone) { throw "no-rclone" }
        return @{ Remote = $conf.BACKUP_REMOTE; Rclone = $rclone }
    }
    $token = (docker exec $dbContainer psql -U oldlee -d $database -tAc "SELECT value FROM app_settings WHERE key = 'gdrive_token'") -join ""
    if (-not $token.Trim()) { return $null }
    if (-not $rclone) { throw "no-rclone" }
    if (-not $conf.BACKUP_CRYPT_PASSWORD) { throw "no-crypt-password" }
    $env:RCLONE_CONFIG_GDRIVE_TYPE = "drive"
    $env:RCLONE_CONFIG_GDRIVE_SCOPE = "drive.file"
    $env:RCLONE_CONFIG_GDRIVE_TOKEN = $token.Trim()
    if ($conf.GDRIVE_CLIENT_ID) {  # 授權是用自己的 OAuth 用戶端拿的，更新授權時也要用同一組
        $env:RCLONE_CONFIG_GDRIVE_CLIENT_ID = $conf.GDRIVE_CLIENT_ID
        $env:RCLONE_CONFIG_GDRIVE_CLIENT_SECRET = $conf.GDRIVE_CLIENT_SECRET
    }
    $env:RCLONE_CONFIG_GCRYPT_TYPE = "crypt"
    $env:RCLONE_CONFIG_GCRYPT_REMOTE = "gdrive:OLDLEE_backup"
    $env:RCLONE_CONFIG_GCRYPT_PASSWORD = (& $rclone obscure $conf.BACKUP_CRYPT_PASSWORD)
    return @{ Remote = "gcrypt:backup"; Rclone = $rclone }
}
