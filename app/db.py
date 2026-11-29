from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app import config

# 資料庫容器預設 UTC；紀錄時間用 server_default=now()，要以台灣時間存，否則畫面會慢 8 小時
engine = create_engine(config.DATABASE_URL, pool_pre_ping=True,
                       connect_args={"options": "-c timezone=Asia/Taipei"})
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def upgrade_schema() -> None:
    """create_all 不會幫既有的表加欄位；新欄位在這裡補上（可重複執行）。"""
    with engine.begin() as c:
        c.exec_driver_sql("ALTER TABLE packing_orders ADD COLUMN IF NOT EXISTS batch_no integer NOT NULL DEFAULT 1")
        c.exec_driver_sql("ALTER TABLE packing_orders ADD COLUMN IF NOT EXISTS parent_id integer REFERENCES packing_orders(id)")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
