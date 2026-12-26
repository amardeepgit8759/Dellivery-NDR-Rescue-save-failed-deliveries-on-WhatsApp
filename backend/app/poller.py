"""Paginated TMS NDR polling worker (50/page, 25 rpm rate-limited, idempotent ingestion)."""
from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from .agent import detect_language, generate_opening_message
from .config import get_settings
from .db import SessionLocal
from .models import Conversation, Message, Shipment, TimelineEvent
from .tms_client import TMSClient, TMSError

logger = logging.getLogger(__name__)


def ingest_ndr_event(
    db: Session,
    event: dict[str, Any],
    tms_api_key: str = "",
) -> bool:
    """Idempotently ingest a single NDR event into shipments + conversations + timeline_events.

    Returns True if a new conversation was created, False if the AWB already exists.
    """
    awb = str(event.get("awb") or "").strip()
    if not awb:
        return False

    existing = db.query(Shipment).filter_by(awb=awb).first()
    if existing is not None:
        return False

    customer = event.get("customer") or {}
    address = event.get("address") or {}

    customer_name = customer.get("name") or event.get("customer_name")
    pref_lang = customer.get("preferred_language") or event.get("language") or "en"
    language = detect_language(customer_name or "", default=str(pref_lang).lower())
    reason_code = str(event.get("reason_code") or "CUSTOMER_NOT_REACHABLE")

    # Strip phone number from snapshot stored locally for safety hygiene
    safe_event = dict(event)
    if isinstance(safe_event.get("customer"), dict):
        safe_cust = dict(safe_event["customer"])
        if safe_cust.get("phone"):
            safe_cust["phone"] = "[REDACTED]"
        safe_event["customer"] = safe_cust

    shipment = Shipment(
        awb=awb,
        ndr_id=event.get("ndr_id"),
        brand_code=event.get("brand"),
        customer_name=customer_name,
        reason_code=reason_code,
        language=language,
        payment_mode=event.get("payment_mode") or "COD",
        cod_amount=event.get("cod_amount"),
        attempt_no=event.get("attempt_no"),
        attempted_at=event.get("attempted_at"),
        courier_remark=event.get("courier_remark"),
        items=event.get("items") or [],
        pincode=address.get("pincode") or event.get("pincode"),
        city=address.get("city") or event.get("city"),
        status="open",
        tms_snapshot=safe_event,
    )
    db.add(shipment)
    db.flush()

    conv = Conversation(
        id=str(uuid.uuid4()),
        shipment_id=shipment.id,
        awb=awb,
        state="OPENING",
        status="open",
        language=language,
        reason_code=reason_code,
        tms_api_key=tms_api_key,
    )
    db.add(conv)
    db.flush()

    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=awb,
            event_type="ndr_received",
            payload={
                "ndr_id": event.get("ndr_id"),
                "brand": event.get("brand"),
                "reason_code": reason_code,
                "language": language,
                "attempt_no": event.get("attempt_no"),
            },
        )
    )

    opening = generate_opening_message(
        awb=awb,
        reason_code=reason_code,
        language=language,
        customer_name=customer_name,
    )
    db.add(Message(conversation_id=conv.id, role="agent", text=opening, masked_text=opening))
    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=awb,
            event_type="message_sent",
            payload={"text": opening, "opening": True},
        )
    )
    db.commit()
    return True


def poll_once(
    db: Session,
    *,
    api_key: Optional[str] = None,
    per_page: Optional[int] = None,
    max_pages: int = 50,
    tms_client: Optional[TMSClient] = None,
) -> dict[str, Any]:
    """Fetch open NDRs from TMS (paginated at 50/page) and ingest new records idempotently."""
    cfg = get_settings()
    key = api_key if api_key is not None else cfg.tms_api_key
    page_size = per_page or cfg.tms_poll_per_page

    owns = tms_client is None
    client = tms_client or TMSClient(
        base_url=cfg.tms_base_url,
        api_key=key,
        rate_limit_rpm=cfg.tms_rate_limit_rpm,
        timeout_sec=cfg.tms_timeout_sec,
        max_retries=cfg.tms_max_retries,
    )
    try:
        events = client.fetch_all_ndrs(status="open", per_page=page_size, max_pages=max_pages)
    except TMSError as exc:
        logger.warning("TMS poll failed: %s", exc)
        return {"fetched": 0, "ingested": 0, "skipped": 0, "error": str(exc)}
    finally:
        if owns:
            client.close()

    ingested = 0
    skipped = 0
    for ev in events:
        if ingest_ndr_event(db, ev, tms_api_key=key):
            ingested += 1
        else:
            skipped += 1

    return {"fetched": len(events), "ingested": ingested, "skipped": skipped, "error": None}


class BackgroundPoller:
    """Optional daemon thread that polls TMS every `interval_sec` seconds."""

    def __init__(self, interval_sec: int = 60):
        self.interval_sec = max(10, interval_sec)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="tms-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)

    def _run(self) -> None:
        while not self._stop.is_set():
            db = SessionLocal()
            try:
                res = poll_once(db)
                logger.info("TMS poll cycle: %s", res)
            except Exception as exc:
                logger.exception("Unexpected poller error: %s", exc)
            finally:
                db.close()
            self._stop.wait(self.interval_sec)
