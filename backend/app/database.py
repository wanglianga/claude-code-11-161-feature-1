"""SQLite 持久层。所有金额均为整数分（INTEGER），不使用浮点。"""
from __future__ import annotations

import os
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DB_PATH = os.environ.get("GRANT_DB_PATH", "/tmp/grant_platform.db")
DATABASE_URL = f"sqlite:///{DB_PATH}"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    future=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema_upgrades() -> None:
    """对旧版 SQLite 做最小 additive 迁移（create_all 不会给已存在的表加列）。

    演练库每次重置会 drop/create；这里仅保证挂载的旧卷在新代码下也能启动。
    """
    inspector = inspect(engine)
    if "funds" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("funds")}
    with engine.begin() as conn:
        if "fund_kind" not in cols:
            conn.execute(text(
                "ALTER TABLE funds ADD COLUMN fund_kind VARCHAR(16) DEFAULT 'donation'"))
        if "corp_activity_id" not in cols:
            conn.execute(text(
                "ALTER TABLE funds ADD COLUMN corp_activity_id INTEGER"))
