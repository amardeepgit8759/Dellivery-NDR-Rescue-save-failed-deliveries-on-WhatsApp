from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _build_engine(db_url: str):
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    return create_engine(db_url, connect_args=connect_args, future=True)


settings = get_settings()
engine = _build_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

_SHIPMENT_MIGRATIONS = [
    ("ndr_id", "VARCHAR(64)"),
    ("attempt_no", "INTEGER"),
    ("attempted_at", "VARCHAR(64)"),
    ("courier_remark", "TEXT"),
    ("cod_amount", "INTEGER"),
    ("items", "JSON"),
]


def _migrate_sqlite_shipments() -> None:
    if not settings.database_url.startswith("sqlite"):
        return
    insp = inspect(engine)
    if "shipments" not in insp.get_table_names():
        return
    existing = {col["name"] for col in insp.get_columns("shipments")}
    with engine.begin() as conn:
        for col_name, col_type in _SHIPMENT_MIGRATIONS:
            if col_name not in existing:
                conn.execute(text(f"ALTER TABLE shipments ADD COLUMN {col_name} {col_type}"))


def init_db() -> None:
    from . import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _migrate_sqlite_shipments()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
