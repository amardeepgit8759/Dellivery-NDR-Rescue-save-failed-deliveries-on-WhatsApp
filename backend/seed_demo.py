"""Populate local SQLite DB with realistic multilingual NDR demo conversations.

Usage (from backend/):
    python seed_demo.py
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.db import SessionLocal, init_db
from app.models import Conversation, Message, Shipment, TimelineEvent


def _ts(minutes_ago: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)


DEMO_ITEMS = [
    {
        "id": "demo-conv-en-1",
        "awb": "DLV-900101",
        "customer_name": "Ananya Iyer",
        "reason_code": "CUSTOMER_UNAVAILABLE",
        "language": "en",
        "state": "COMMITTED",
        "status": "resolved",
        "pincode": "560038",
        "city": "Bengaluru",
        "payment_mode": "COD",
        "extracted_outcome": {"date": "2026-12-28", "slot": "morning"},
        "reminder_sent": False,
        "resolved_min_ago": 8,
        "created_min_ago": 18,
        "messages": [
            ("agent", "Hi Ananya Iyer, we missed you while attempting delivery for your order (AWB: DLV-900101). Please share your preferred date and slot (morning, afternoon, or evening) for a re-attempt. Reply STOP to opt out.", 18),
            ("customer", "Please deliver on 2026-12-28 morning, call 9876543210", 14),
            ("agent", "Please confirm: should I schedule a re-attempt for 2026-12-28 (morning)? (Yes/No)", 13),
            ("customer", "Yes, confirm please", 9),
            ("agent", "Thank you! Your delivery re-attempt has been scheduled.", 8),
        ],
        "events": [
            ("ndr_received", {"reason_code": "CUSTOMER_UNAVAILABLE", "language": "en"}, 18),
            ("message_sent", {"opening": True}, 18),
            ("pii_masked", {"types": ["PHONE"]}, 14),
            ("message_received", {"text_masked": "Please deliver on 2026-12-28 morning, call [PHONE_1]"}, 14),
            ("tms_write_attempted", {"action": "reattempt", "idempotency_key": "sha256:9f3c...a1b2"}, 9),
            ("tms_write_succeeded", {"action": "reattempt", "status": "reattempt_scheduled"}, 8),
            ("message_sent", {"state": "COMMITTED"}, 8),
        ],
    },
    {
        "id": "demo-conv-hi-2",
        "awb": "DLV-900102",
        "customer_name": "राहुल वर्मा",
        "reason_code": "ADDRESS_INCOMPLETE",
        "language": "hi",
        "state": "OPENING",
        "status": "open",
        "pincode": "110001",
        "city": "New Delhi",
        "payment_mode": "Prepaid",
        "extracted_outcome": {},
        "reminder_sent": False,
        "resolved_min_ago": None,
        "created_min_ago": 25,
        "messages": [
            ("agent", "नमस्ते राहुल वर्मा, आपका ऑर्डर (AWB: DLV-900102) अधूरे पते के कारण डिलीवर नहीं हो सका। कृपया सही पता, लैंडमार्क और पिनकोड साझा करें ताकि हम पुनः डिलीवरी शेड्यूल कर सकें। बंद करने के लिए STOP लिखें।", 25),
        ],
        "events": [
            ("ndr_received", {"reason_code": "ADDRESS_INCOMPLETE", "language": "hi"}, 25),
            ("message_sent", {"opening": True, "language": "hi"}, 25),
        ],
    },
    {
        "id": "demo-conv-hinglish-3",
        "awb": "DLV-900103",
        "customer_name": "Karan Mehta",
        "reason_code": "COD_NOT_READY",
        "language": "hinglish",
        "state": "CONFIRMING",
        "status": "open",
        "pincode": "400050",
        "city": "Mumbai",
        "payment_mode": "COD",
        "extracted_outcome": {"switch_prepaid": True},
        "reminder_sent": False,
        "resolved_min_ago": None,
        "created_min_ago": 12,
        "messages": [
            ("agent", "Hi Karan Mehta! Aapka order (AWB: DLV-900103) COD cash ready na hone ki wajah se deliver nahi ho paya. Kya aap kal/next slot choose karna chahenge ya prepaid switch karna chahenge? Reply STOP to opt out.", 12),
            ("customer", "Bhai online UPI prepaid kar do", 6),
            ("agent", "Please confirm karein: kya hum is order ko prepaid switch kar dein? (Yes/No)", 5),
        ],
        "events": [
            ("ndr_received", {"reason_code": "COD_NOT_READY", "language": "hinglish"}, 12),
            ("message_sent", {"opening": True}, 12),
            ("message_received", {"text_masked": "Bhai online UPI prepaid kar do"}, 6),
            ("message_sent", {"state": "CONFIRMING", "pending_action": "payment_mode"}, 5),
        ],
    },
    {
        "id": "demo-conv-ta-4",
        "awb": "DLV-900104",
        "customer_name": "கார்த்திக்",
        "reason_code": "CUSTOMER_REFUSED",
        "language": "ta",
        "state": "CLOSED_REFUSED",
        "status": "rto",
        "pincode": "600001",
        "city": "Chennai",
        "payment_mode": "COD",
        "extracted_outcome": {"action": "rto"},
        "reminder_sent": False,
        "resolved_min_ago": 4,
        "created_min_ago": 15,
        "messages": [
            ("agent", "வணக்கம் கார்த்திக், உங்கள் ஆர்டர் (AWB: DLV-900104) ஏற்கப்படவில்லை என தகவல் கிடைத்தது. இதை திரும்ப அனுப்ப (RTO) விரும்புகிறீர்களா அல்லது மறுமுறை டெலிவரி வேண்டுமா? நிறுத்த STOP என அனுப்பவும்.", 15),
            ("customer", "வேண்டாம், திருப்பி அனுப்புங்க", 9),
            ("agent", "உறுதிப்படுத்தவும்: இந்த ஆர்டரை திரும்ப அனுப்ப (RTO) உறுதிப்படுத்தலாமா? (ஆம்/இல்லை)", 8),
            ("customer", "ஆம்", 5),
            ("agent", "உங்கள் ஆர்டர் திரும்ப அனுப்ப (RTO) உறுதிப்படுத்தப்பட்டுள்ளது. நன்றி!", 4),
        ],
        "events": [
            ("ndr_received", {"reason_code": "CUSTOMER_REFUSED", "language": "ta"}, 15),
            ("message_sent", {"opening": True}, 15),
            ("tms_write_attempted", {"action": "rto", "idempotency_key": "sha256:c17b...e920"}, 5),
            ("tms_write_succeeded", {"action": "rto", "status": "rto_confirmed"}, 4),
        ],
    },
    {
        "id": "demo-conv-en-5",
        "awb": "DLV-900105",
        "customer_name": "Vikram Rao",
        "reason_code": "CUSTOMER_UNAVAILABLE",
        "language": "en",
        "state": "NEEDS_HUMAN",
        "status": "needs_human",
        "pincode": "500034",
        "city": "Hyderabad",
        "payment_mode": "Prepaid",
        "extracted_outcome": {},
        "reminder_sent": True,
        "resolved_min_ago": None,
        "created_min_ago": 35,
        "messages": [
            ("agent", "Hi Vikram Rao, we missed you while attempting delivery for your order (AWB: DLV-900105). Please share your preferred date and slot (morning, afternoon, or evening) for a re-attempt. Reply STOP to opt out.", 35),
            ("agent", "Friendly reminder: please reply with your preferred delivery slot or updated address for order AWB DLV-900105.", 22),
            ("customer", "This is a scam and worst service!", 19),
            ("agent", "I'm sorry for the frustration. I'm connecting you with a human support specialist who can assist you shortly.", 18),
        ],
        "events": [
            ("ndr_received", {"reason_code": "CUSTOMER_UNAVAILABLE", "language": "en"}, 35),
            ("reminder_sent", {"text": "Friendly reminder sent"}, 22),
            ("message_received", {"text_masked": "This is a scam and worst service!"}, 19),
            ("message_sent", {"escalated": True, "state": "NEEDS_HUMAN"}, 18),
        ],
    },
]


def seed() -> None:
    init_db()
    db = SessionLocal()
    added = 0
    try:
        for item in DEMO_ITEMS:
            if db.query(Conversation).filter_by(id=item["id"]).first():
                continue

            shipment = db.query(Shipment).filter_by(awb=item["awb"]).first()
            if not shipment:
                shipment = Shipment(
                    awb=item["awb"],
                    customer_name=item["customer_name"],
                    reason_code=item["reason_code"],
                    language=item["language"],
                    payment_mode=item["payment_mode"],
                    pincode=item["pincode"],
                    city=item["city"],
                    status=item["status"],
                    tms_snapshot={"demo": True},
                )
                db.add(shipment)
                db.flush()

            conv = Conversation(
                id=item["id"],
                shipment_id=shipment.id,
                awb=item["awb"],
                state=item["state"],
                status=item["status"],
                language=item["language"],
                reason_code=item["reason_code"],
                tms_api_key="demo-key",
                reminder_sent=item["reminder_sent"],
                extracted_outcome=item["extracted_outcome"],
                created_at=_ts(item["created_min_ago"]),
                updated_at=_ts(item["resolved_min_ago"] or 2),
                resolved_at=_ts(item["resolved_min_ago"]) if item["resolved_min_ago"] is not None else None,
            )
            db.add(conv)
            db.flush()

            for role, text, mins in item["messages"]:
                db.add(
                    Message(
                        conversation_id=conv.id,
                        role=role,
                        text=text,
                        masked_text=text,
                        created_at=_ts(mins),
                    )
                )

            for ev_type, payload, mins in item["events"]:
                db.add(
                    TimelineEvent(
                        shipment_id=shipment.id,
                        conversation_id=conv.id,
                        awb=item["awb"],
                        event_type=ev_type,
                        payload=payload,
                        created_at=_ts(mins),
                    )
                )
            added += 1

        db.commit()
        print(f"Seeded {added} demo conversation(s).")
    finally:
        db.close()


if __name__ == "__main__":
    seed()
