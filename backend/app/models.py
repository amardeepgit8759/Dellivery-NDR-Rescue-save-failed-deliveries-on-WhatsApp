from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class BrandConfig(Base):
    __tablename__ = "brand_configs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    brand_code = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    tone = Column(String(64), nullable=False, default="polite_helpful")
    allowed_actions = Column(
        JSON,
        nullable=False,
        default=lambda: ["reattempt", "address", "payment_mode", "rto", "opt_out"],
    )
    enabled_languages = Column(
        JSON,
        nullable=False,
        default=lambda: ["en", "hi", "hinglish", "ta"],
    )
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class Shipment(Base):
    __tablename__ = "shipments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    awb = Column(String(64), unique=True, nullable=False, index=True)
    ndr_id = Column(String(64), nullable=True, index=True)
    brand_code = Column(String(64), nullable=True, index=True)
    customer_name = Column(String(128), nullable=True)
    reason_code = Column(String(64), nullable=True, index=True)
    language = Column(String(16), nullable=False, default="en")
    payment_mode = Column(String(32), nullable=True)
    cod_amount = Column(Integer, nullable=True)
    attempt_no = Column(Integer, nullable=True)
    attempted_at = Column(String(64), nullable=True)
    courier_remark = Column(Text, nullable=True)
    items = Column(JSON, nullable=True, default=list)
    pincode = Column(String(16), nullable=True)
    city = Column(String(64), nullable=True)
    status = Column(String(32), nullable=False, default="open", index=True)
    tms_snapshot = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)

    conversations = relationship("Conversation", back_populates="shipment")
    timeline_events = relationship("TimelineEvent", back_populates="shipment")


class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(String(64), primary_key=True)
    shipment_id = Column(Integer, ForeignKey("shipments.id"), nullable=False, index=True)
    awb = Column(String(64), nullable=False, index=True)
    state = Column(String(32), nullable=False, default="OPENING", index=True)
    status = Column(String(32), nullable=False, default="open", index=True)
    language = Column(String(16), nullable=False, default="en")
    reason_code = Column(String(64), nullable=True)
    tms_api_key = Column(String(256), nullable=True)

    human_takeover = Column(Boolean, nullable=False, default=False)
    reminder_sent = Column(Boolean, nullable=False, default=False)

    extracted_outcome = Column(JSON, nullable=False, default=dict)
    pending_action = Column(JSON, nullable=True)
    pii_map = Column(JSON, nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)

    shipment = relationship("Shipment", back_populates="conversations")
    messages = relationship("Message", back_populates="conversation", order_by="Message.id")
    timeline_events = relationship(
        "TimelineEvent", back_populates="conversation", order_by="TimelineEvent.id"
    )


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String(64), ForeignKey("conversations.id"), nullable=False, index=True)
    role = Column(String(16), nullable=False)  # customer | agent | human_ops | system
    text = Column(Text, nullable=False)
    masked_text = Column(Text, nullable=True)
    meta = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    conversation = relationship("Conversation", back_populates="messages")


class TimelineEvent(Base):
    __tablename__ = "timeline_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    shipment_id = Column(Integer, ForeignKey("shipments.id"), nullable=True, index=True)
    conversation_id = Column(String(64), ForeignKey("conversations.id"), nullable=True, index=True)
    awb = Column(String(64), nullable=False, index=True)
    event_type = Column(String(64), nullable=False, index=True)
    payload = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    shipment = relationship("Shipment", back_populates="timeline_events")
    conversation = relationship("Conversation", back_populates="timeline_events")


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("idem_key", name="uq_idempotency_key"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    idem_key = Column(String(64), nullable=False, index=True)
    awb = Column(String(64), nullable=False, index=True)
    conversation_id = Column(String(64), nullable=False, index=True)
    action = Column(String(64), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False, default=dict)
    status = Column(String(32), nullable=False, default="pending")  # pending | succeeded | failed
    response_body = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
