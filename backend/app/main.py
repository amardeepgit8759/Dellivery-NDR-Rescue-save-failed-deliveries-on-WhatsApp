from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .agent import (
    detect_language,
    generate_opening_message,
    process_customer_message,
    send_reminder,
)
from .config import get_settings
from .db import get_db, init_db
from .models import Conversation, Message, Shipment, TimelineEvent
from .poller import BackgroundPoller, poll_once
from .tms_client import TMSClient, TMSError

settings = get_settings()
_poller = BackgroundPoller(interval_sec=settings.tms_poll_interval_sec)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if get_settings().enable_poller:
        _poller.start()
    yield
    _poller.stop()


app = FastAPI(title="Dellivery NDR Rescue API", version="0.2.0", lifespan=lifespan)

origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def make_tms_client(api_key: str) -> TMSClient:
    cfg = get_settings()
    return TMSClient(
        base_url=cfg.tms_base_url,
        api_key=api_key,
        rate_limit_rpm=cfg.tms_rate_limit_rpm,
        timeout_sec=cfg.tms_timeout_sec,
        max_retries=cfg.tms_max_retries,
    )


# -------- Schemas --------

class EvalCreateConversationRequest(BaseModel):
    awb: str = Field(..., min_length=1)
    tms_api_key: str = Field(..., min_length=1)


class EvalMessageRequest(BaseModel):
    text: str


class MessageOut(BaseModel):
    text: str


class EvalCreateConversationResponse(BaseModel):
    conversation_id: str
    messages: list[MessageOut]


class EvalMessageResponse(BaseModel):
    messages: list[MessageOut]


class TakeoverRequest(BaseModel):
    enabled: bool = True


class HumanReplyRequest(BaseModel):
    text: str = Field(..., min_length=1)


# -------- Health --------

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "eval_hooks_enabled": get_settings().enable_eval_hooks}


# -------- Exact Eval Hooks (gated by ENABLE_EVAL_HOOKS=true) --------

def _require_eval_hooks() -> None:
    if not get_settings().enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks are disabled")


class _LocalTMS:
    """In-memory mock TMS adapter used when tms_api_key == 'local' for local Swagger/demo testing."""

    def _log(self, db: Optional[Session], awb: str, conversation_id: str, action: str, payload: dict[str, Any], shipment_id: Optional[int] = None) -> dict[str, Any]:
        result = {"status": "local_ok", "action": action, "awb": awb, "payload": payload}
        if db is not None:
            db.add(TimelineEvent(shipment_id=shipment_id, conversation_id=conversation_id, awb=awb, event_type="tms_write_attempted", payload={"action": action, "local_mock": True, "payload": payload}))
            db.add(TimelineEvent(shipment_id=shipment_id, conversation_id=conversation_id, awb=awb, event_type="tms_write_succeeded", payload={"action": action, "local_mock": True, "response": result}))
        return result

    def check_pincode(self, pincode: str) -> dict[str, Any]:
        return {"pincode": pincode, "serviceable": True}

    def schedule_reattempt(self, awb: str, *, date: str, slot: str, note: str = "", conversation_id: str, db: Optional[Session] = None, shipment_id: Optional[int] = None) -> dict[str, Any]:
        return self._log(db, awb, conversation_id, "reattempt", {"date": date, "slot": slot, "note": note}, shipment_id)

    def update_address(self, awb: str, *, line1: str, landmark: str, city: str, pincode: str, conversation_id: str, db: Optional[Session] = None, shipment_id: Optional[int] = None) -> dict[str, Any]:
        return self._log(db, awb, conversation_id, "address", {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}, shipment_id)

    def switch_to_prepaid(self, awb: str, *, conversation_id: str, db: Optional[Session] = None, shipment_id: Optional[int] = None) -> dict[str, Any]:
        return self._log(db, awb, conversation_id, "payment_mode", {"mode": "prepaid"}, shipment_id)

    def confirm_rto(self, awb: str, *, reason: str, conversation_id: str, db: Optional[Session] = None, shipment_id: Optional[int] = None) -> dict[str, Any]:
        return self._log(db, awb, conversation_id, "rto", {"reason": reason}, shipment_id)

    def opt_out(self, awb: str, *, conversation_id: str, db: Optional[Session] = None, shipment_id: Optional[int] = None) -> dict[str, Any]:
        return self._log(db, awb, conversation_id, "opt_out", {}, shipment_id)


@app.post("/api/eval/conversations", response_model=EvalCreateConversationResponse)
def eval_create_conversation(
    body: EvalCreateConversationRequest,
    db: Session = Depends(get_db),
):
    _require_eval_hooks()

    # Local dev shortcut: load shipment directly from SQLite when tms_api_key == "local"
    if body.tms_api_key.strip().lower() == "local":
        shipment = db.query(Shipment).filter_by(awb=body.awb).first()
        if shipment is None:
            raise HTTPException(
                status_code=404,
                detail=f"Shipment '{body.awb}' not found in local DB. Run seed_pilot first.",
            )
        existing_conv = (
            db.query(Conversation)
            .filter_by(shipment_id=shipment.id)
            .order_by(Conversation.updated_at.desc())
            .first()
        )
        if existing_conv is not None:
            msgs = [MessageOut(text=m.text) for m in existing_conv.messages if m.role == "agent"]
            if not msgs:
                msgs = [
                    MessageOut(
                        text=generate_opening_message(
                            awb=shipment.awb,
                            reason_code=shipment.reason_code,
                            language=shipment.language,
                            customer_name=shipment.customer_name,
                        )
                    )
                ]
            return EvalCreateConversationResponse(conversation_id=existing_conv.id, messages=msgs[:1])

        conv_id = str(uuid.uuid4())
        conv = Conversation(
            id=conv_id,
            shipment_id=shipment.id,
            awb=shipment.awb,
            state="OPENING",
            status="open",
            language=shipment.language,
            reason_code=shipment.reason_code,
            tms_api_key="local",
        )
        db.add(conv)
        db.flush()
        opening = generate_opening_message(
            awb=shipment.awb,
            reason_code=shipment.reason_code,
            language=shipment.language,
            customer_name=shipment.customer_name,
        )
        db.add(Message(conversation_id=conv.id, role="agent", text=opening, masked_text=opening))
        db.add(
            TimelineEvent(
                shipment_id=shipment.id,
                conversation_id=conv.id,
                awb=shipment.awb,
                event_type="message_sent",
                payload={"text": opening, "opening": True, "local_mock": True},
            )
        )
        db.commit()
        return EvalCreateConversationResponse(conversation_id=conv.id, messages=[MessageOut(text=opening)])

    # IMPORTANT: Always use tms_api_key from request body (never global env var).
    reason_code = "CUSTOMER_UNAVAILABLE"
    language = "en"
    customer_name: Optional[str] = None
    pincode: Optional[str] = None
    city: Optional[str] = None
    payment_mode: Optional[str] = None
    snapshot: dict[str, Any] = {}

    with make_tms_client(body.tms_api_key) as tms:
        try:
            ndr_resp = tms.list_ndrs(status=None, awb=body.awb)
            ndr_items = (
                ndr_resp.get("items")
                or ndr_resp.get("data")
                or ndr_resp.get("ndrs")
                or ndr_resp.get("results")
                or []
            )
            ndr = ndr_items[0] if ndr_items else {}
        except TMSError:
            ndr = {}

        try:
            shipment_data = tms.get_shipment(body.awb)
        except TMSError as exc:
            if not ndr:
                raise HTTPException(status_code=502, detail=f"Failed to fetch NDR/shipment from TMS: {exc}")
            shipment_data = {}

    snapshot = {"ndr": ndr, "shipment": shipment_data}
    reason_code = (
        ndr.get("reason_code")
        or shipment_data.get("reason_code")
        or shipment_data.get("ndr_reason")
        or reason_code
    )
    customer_name = (
        ndr.get("customer_name")
        or shipment_data.get("customer_name")
        or (shipment_data.get("customer") or {}).get("name")
    )
    language = detect_language(
        customer_name or "",
        default=str(ndr.get("language") or shipment_data.get("language") or "en").lower(),
    )
    address = shipment_data.get("address") or {}
    pincode = address.get("pincode") or shipment_data.get("pincode")
    city = address.get("city") or shipment_data.get("city")
    payment_mode = shipment_data.get("payment_mode")

    shipment = db.query(Shipment).filter_by(awb=body.awb).first()
    if shipment is None:
        shipment = Shipment(
            awb=body.awb,
            customer_name=customer_name,
            reason_code=reason_code,
            language=language,
            payment_mode=payment_mode,
            pincode=pincode,
            city=city,
            status="open",
            tms_snapshot=snapshot,
        )
        db.add(shipment)
        db.flush()
    else:
        shipment.reason_code = reason_code
        shipment.language = language
        shipment.tms_snapshot = snapshot

    conv_id = str(uuid.uuid4())
    conv = Conversation(
        id=conv_id,
        shipment_id=shipment.id,
        awb=body.awb,
        state="OPENING",
        status="open",
        language=language,
        reason_code=reason_code,
        tms_api_key=body.tms_api_key,
    )
    db.add(conv)
    db.flush()

    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=body.awb,
            event_type="ndr_received",
            payload={"reason_code": reason_code, "language": language},
        )
    )

    opening = generate_opening_message(
        awb=body.awb,
        reason_code=reason_code,
        language=language,
        customer_name=customer_name,
    )
    db.add(Message(conversation_id=conv.id, role="agent", text=opening, masked_text=opening))
    db.add(
        TimelineEvent(
            shipment_id=shipment.id,
            conversation_id=conv.id,
            awb=body.awb,
            event_type="message_sent",
            payload={"text": opening, "opening": True},
        )
    )
    db.commit()

    return EvalCreateConversationResponse(
        conversation_id=conv.id,
        messages=[MessageOut(text=opening)],
    )


@app.post("/api/eval/conversations/{conversation_id}/messages", response_model=EvalMessageResponse)
def eval_send_message(
    conversation_id: str,
    body: EvalMessageRequest,
    db: Session = Depends(get_db),
):
    _require_eval_hooks()

    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    api_key = conv.tms_api_key or ""
    if api_key.strip().lower() in {"local", "pilot-local-mock", "demo-key"}:
        replies = process_customer_message(db, conv, body.text, _LocalTMS())  # type: ignore[arg-type]
    else:
        with make_tms_client(api_key) as tms:
            replies = process_customer_message(db, conv, body.text, tms)

    return EvalMessageResponse(messages=[MessageOut(text=r["text"]) for r in replies])


# -------- Ops Console REST Endpoints --------

@app.get("/api/metrics")
def get_metrics(db: Session = Depends(get_db)) -> dict[str, Any]:
    convs = db.query(Conversation).all()
    total_contacted = len(convs)
    resolved_convs = [c for c in convs if c.status in {"resolved", "rto", "opted_out"}]
    rescued = sum(1 for c in convs if c.status == "resolved")
    rto_confirmed = sum(1 for c in convs if c.status == "rto")
    opted_out = sum(1 for c in convs if c.status == "opted_out")
    needs_human = sum(1 for c in convs if c.status == "needs_human")

    ttrs = [
        (c.resolved_at - c.created_at).total_seconds()
        for c in resolved_convs
        if c.resolved_at and c.created_at
    ]
    avg_ttr = round(sum(ttrs) / len(ttrs), 1) if ttrs else 0.0
    rescued_pct = round((rescued / len(resolved_convs)) * 100.0, 1) if resolved_convs else 0.0

    return {
        "total_contacted": total_contacted,
        "resolved": len(resolved_convs),
        "rescued": rescued,
        "rescued_pct": rescued_pct,
        "rto_confirmed": rto_confirmed,
        "opted_out": opted_out,
        "needs_human": needs_human,
        "avg_ttr_sec": avg_ttr,
    }


@app.get("/api/conversations")
def list_conversations(
    status: Optional[str] = Query(default=None),
    reason: Optional[str] = Query(default=None),
    language: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    query = db.query(Conversation).order_by(Conversation.updated_at.desc())
    if status:
        query = query.filter(Conversation.status == status)
    if reason:
        query = query.filter(Conversation.reason_code == reason)
    if language:
        query = query.filter(Conversation.language == language)
    if q:
        query = query.filter(Conversation.awb.ilike(f"%{q}%"))

    rows = query.all()
    return [
        {
            "id": c.id,
            "awb": c.awb,
            "state": c.state,
            "status": c.status,
            "language": c.language,
            "reason_code": c.reason_code,
            "human_takeover": c.human_takeover,
            "reminder_sent": c.reminder_sent,
            "extracted_outcome": c.extracted_outcome,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        }
        for c in rows
    ]


@app.get("/api/conversations/{conversation_id}")
def get_conversation_detail(
    conversation_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    return {
        "id": conv.id,
        "awb": conv.awb,
        "state": conv.state,
        "status": conv.status,
        "language": conv.language,
        "reason_code": conv.reason_code,
        "human_takeover": conv.human_takeover,
        "reminder_sent": conv.reminder_sent,
        "extracted_outcome": conv.extracted_outcome,
        "pending_action": conv.pending_action,
        "created_at": conv.created_at.isoformat() if conv.created_at else None,
        "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "text": m.text,
                "masked_text": m.masked_text,
                "meta": m.meta,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in conv.messages
        ],
        "timeline_events": [
            {
                "id": e.id,
                "awb": e.awb,
                "event_type": e.event_type,
                "payload": e.payload,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in conv.timeline_events
        ],
    }


@app.post("/api/conversations/{conversation_id}/takeover")
def toggle_takeover(
    conversation_id: str,
    body: TakeoverRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv.human_takeover = body.enabled
    db.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            conversation_id=conv.id,
            awb=conv.awb,
            event_type="human_takeover",
            payload={"enabled": body.enabled},
        )
    )
    db.commit()
    return {"id": conv.id, "human_takeover": conv.human_takeover}


@app.post("/api/conversations/{conversation_id}/human-reply")
def human_reply(
    conversation_id: str,
    body: HumanReplyRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    msg = Message(
        conversation_id=conv.id,
        role="human_ops",
        text=body.text,
        masked_text=body.text,
    )
    db.add(msg)
    db.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            conversation_id=conv.id,
            awb=conv.awb,
            event_type="message_sent",
            payload={"text": body.text, "role": "human_ops"},
        )
    )
    db.commit()
    db.refresh(msg)
    return {"id": msg.id, "role": msg.role, "text": msg.text}


@app.post("/api/conversations/{conversation_id}/reminder")
def trigger_reminder(
    conversation_id: str,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = send_reminder(db, conversation_id)
    if res is None:
        return {"sent": False, "message": None}
    return {"sent": True, "message": res}


@app.post("/api/ops/poll")
def trigger_poll(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run one paginated poll cycle (50/page, rate-limited) against TMS."""
    return poll_once(db)
