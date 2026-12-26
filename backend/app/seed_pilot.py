"""Seed local SQLite/Postgres DB from project_data_Accio/ndr_events.jsonl.

Usage (from backend/):
    python -m app.seed_pilot --limit 50
    python -m app.seed_pilot --limit 2000
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import get_settings
from .db import SessionLocal, init_db
from .poller import ingest_ndr_event


def seed_from_pilot(data_dir: str | None = None, limit: int = 50) -> tuple[int, int]:
    init_db()
    cfg = get_settings()
    base_dir = Path(data_dir or cfg.pilot_data_dir)
    if not base_dir.is_absolute():
        base_dir = (Path(__file__).resolve().parents[1] / base_dir).resolve()

    ndr_file = base_dir / "ndr_events.jsonl"
    if not ndr_file.is_file():
        raise FileNotFoundError(f"Pilot NDR file not found: {ndr_file}")

    db = SessionLocal()
    ingested = 0
    skipped = 0
    try:
        with ndr_file.open(encoding="utf-8") as f:
            for idx, line in enumerate(f):
                if limit > 0 and idx >= limit:
                    break
                line = line.strip()
                if not line:
                    continue
                event = json.loads(line)
                if ingest_ndr_event(db, event, tms_api_key="pilot-local-mock"):
                    ingested += 1
                else:
                    skipped += 1
        print(f"Pilot seed complete from {ndr_file}: ingested={ingested}, skipped={skipped}")
        return ingested, skipped
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed DB from project_data_Accio/ndr_events.jsonl")
    parser.add_argument("--data-dir", default=None, help="Directory containing ndr_events.jsonl")
    parser.add_argument("--limit", type=int, default=50, help="Max NDR records to import (0 = all)")
    args = parser.parse_args()
    seed_from_pilot(data_dir=args.data_dir, limit=args.limit)


if __name__ == "__main__":
    main()
