import os
from pathlib import Path

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://oldlee:oldlee@localhost:5433/oldlee")
SECRET_KEY = os.getenv("SECRET_KEY", "change-me")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", "./data/uploads"))
DEFAULT_MATERIALS = os.getenv("DEFAULT_MATERIALS", "1") != "0"  # 包材表空的時候建立預設包材

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "180"))

RCLONE_EXE = os.getenv("RCLONE_EXE", "rclone")  # 備份用 Google 帳號登入
BACKUP_CRYPT_PASSWORD = os.getenv("BACKUP_CRYPT_PASSWORD", "")  # 雲端備份的加密密碼（在 .env）
# 自己在 Google Cloud 建的 OAuth 用戶端（rclone 內建共用的那組會停用）；留空就用 rclone 內建的
GDRIVE_CLIENT_ID = os.getenv("GDRIVE_CLIENT_ID", "")
GDRIVE_CLIENT_SECRET = os.getenv("GDRIVE_CLIENT_SECRET", "")
