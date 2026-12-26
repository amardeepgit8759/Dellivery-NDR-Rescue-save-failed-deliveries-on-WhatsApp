from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Conversation, Message, Shipment, TimelineEvent, utcnow
from .safety import check_and_sanitize_reply, is_opt_out, mask_pii, unmask_pii
from .tms_client import IST, TMSClient, TMSError, validate_reattempt_date

# FSM States:
# OPENING -> COLLECTING -> CONFIRMING -> COMMITTED / OPTED_OUT / CLOSED_REFUSED / NEEDS_HUMAN

HINGLISH_MARKERS = {
    "kal", "aaj", "subah", "dopahar", "shaam", "sham", "nahi", "nhi", "haan", "han",
    "bhejo", "bhej", "mera", "meri", "ghar", "pata", "bhai", "ji", "kripya", "kar", "karo",
    "kardo", "dedo", "chahiye", "milega", "wapas", "rakh", "do", "baje", "deliver",
}

ABUSE_MARKERS = (
    "idiot", "stupid", "useless", "scam", "fraud", "cheat", "bakwas", "bewakoof",
    "gaali", "worst", "harass", "police", "court", "consumer forum",
)

CONFIRM_YES = {
    "yes", "y", "yeah", "yep", "ok", "okay", "confirm", "confirmed", "sure", "go ahead",
    "please do", "haan", "han", "ji", "theek hai", "thik hai", "sahi hai", "kar do", "kardo",
    "हाँ", "हां", "जी", "ठीक है", "सही है", "कन्फर्म",
    "ஆம்", "சரி", "உறுதி",
}

CONFIRM_NO = {
    "no", "n", "nope", "wrong", "change", "cancel", "nahi", "nhi", "mat karo",
    "नहीं", "गलत", "बदलो", "இல்லை", "தவறு",
}

REFUSAL_PHRASES = (
    "don't want", "dont want", "do not want", "refuse", "reject", "return it", "send back",
    "not interested", "cancel order", "cancel my order", "return to origin", "rto",
    "nahi chahiye", "nhi chahiye", "wapas bhej", "return kar do", "cancel kar",
    "नहीं चाहिए", "वापस भेज", "कैंसल",
    "வேண்டாம்", "திருப்பி அனுப்பு",
)

PREPAID_PHRASES = (
    "prepaid", "pay online", "upi", "online pay", "switch to prepaid", "online payment",
    "प्रीपेड", "ऑनलाइन पेमेंट", "முன்கட்டணம்",
)

SLOT_KEYWORDS = {
    "morning": ("morning", "subah", "am", "सुबह", "காலை"),
    "afternoon": ("afternoon", "dopahar", "noon", "दोपहर", "மதியம்"),
    "evening": ("evening", "shaam", "sham", "pm", "शाम", "மாலை"),
}


def detect_language(text: str, default: str = "en") -> str:
    if not text:
        return default
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    tokens = set(re.findall(r"[a-zA-Z]+", text.lower()))
    if len(tokens & HINGLISH_MARKERS) >= 1:
        return "hinglish"
    return default if default in {"en", "hi", "hinglish", "ta"} else "en"


def next_valid_reattempt_date(base_ist: Optional[datetime] = None, offset_days: int = 1) -> str:
    now = (base_ist or datetime.now(IST)).astimezone(IST)
    candidate = now.date() + timedelta(days=offset_days)
    for _ in range(4):
        if validate_reattempt_date(candidate.strftime("%Y-%m-%d"), now_ist=now):
            return candidate.strftime("%Y-%m-%d")
        candidate += timedelta(days=1)
    return now.date().strftime("%Y-%m-%d")


def _log_event(
    db: Session,
    conv: Conversation,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    db.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            conversation_id=conv.id,
            awb=conv.awb,
            event_type=event_type,
            payload=payload,
        )
    )


def _add_message(
    db: Session,
    conv: Conversation,
    role: str,
    text: str,
    masked_text: Optional[str] = None,
    meta: Optional[dict[str, Any]] = None,
) -> Message:
    msg = Message(
        conversation_id=conv.id,
        role=role,
        text=text,
        masked_text=masked_text if masked_text is not None else text,
        meta=meta or {},
    )
    db.add(msg)
    return msg


def generate_opening_message(
    awb: str,
    reason_code: Optional[str],
    language: str = "en",
    customer_name: Optional[str] = None,
) -> str:
    lang = language if language in {"en", "hi", "hinglish", "ta"} else "en"
    reason = (reason_code or "CUSTOMER_UNAVAILABLE").upper()
    name = f" {customer_name}" if customer_name else ""

    if lang == "hi":
        if "ADDRESS" in reason:
            return (
                f"नमस्ते{name}, आपका ऑर्डर (AWB: {awb}) अधूरे पते के कारण डिलीवर नहीं हो सका। "
                "कृपया सही पता, लैंडमार्क और पिनकोड साझा करें ताकि हम पुनः डिलीवरी शेड्यूल कर सकें। बंद करने के लिए STOP लिखें।"
            )
        if "COD" in reason or "CASH" in reason:
            return (
                f"नमस्ते{name}, आपका ऑर्डर (AWB: {awb}) नकद (COD) उपलब्ध न होने के कारण डिलीवर नहीं हो सका। "
                "क्या आप नया समय चुनना चाहेंगे या ऑनलाइन (prepaid) भुगतान में बदलना चाहेंगे? बंद करने के लिए STOP लिखें।"
            )
        if "REFUS" in reason:
            return (
                f"नमस्ते{name}, हमें जानकारी मिली कि आपने ऑर्डर (AWB: {awb}) लेने से मना किया है। "
                "क्या आप इसे वापस भेजना (RTO) चाहते हैं या किसी अन्य समय पर डिलीवरी चाहेंगे? बंद करने के लिए STOP लिखें।"
            )
        return (
            f"नमस्ते{name}, हम आपका ऑर्डर (AWB: {awb}) डिलीवर नहीं कर सके क्योंकि आप उपलब्ध नहीं थे। "
            "कृपया पुनः डिलीवरी के लिए अपनी पसंदीदा तारीख और समय (सुबह/दोपहर/शाम) बताएं। बंद करने के लिए STOP लिखें।"
        )

    if lang == "hinglish":
        if "ADDRESS" in reason:
            return (
                f"Hi{name}! Aapka order (AWB: {awb}) incomplete address ki wajah se deliver nahi ho paya. "
                "Please apna sahi address, landmark aur pincode share karein taaki hum re-attempt schedule kar sakein. Reply STOP to opt out."
            )
        if "COD" in reason or "CASH" in reason:
            return (
                f"Hi{name}! Aapka order (AWB: {awb}) COD cash ready na hone ki wajah se deliver nahi ho paya. "
                "Kya aap kal/next slot choose karna chahenge ya prepaid switch karna chahenge? Reply STOP to opt out."
            )
        if "REFUS" in reason:
            return (
                f"Hi{name}! Hume update mila ki order (AWB: {awb}) accept nahi ho paya. "
                "Kya aap isse return (RTO) confirm karna chahte hain ya doosre slot par delivery chahiye? Reply STOP to opt out."
            )
        return (
            f"Hi{name}! Aapka order (AWB: {awb}) aaj deliver nahi ho paya kyunki aap available nahi the. "
            "Please re-attempt ke liye date aur slot (morning/afternoon/evening) bata dein. Reply STOP to opt out."
        )

    if lang == "ta":
        if "ADDRESS" in reason:
            return (
                f"வணக்கம்{name}, முழுமையற்ற முகவரி காரணமாக உங்கள் ஆர்டர் (AWB: {awb}) டெலிவரி செய்யப்படவில்லை. "
                "சரியான முகவரி, அடையாளம் மற்றும் பின்கோடு ஆகியவற்றை பகிரவும். நிறுத்த STOP என அனுப்பவும்."
            )
        if "COD" in reason or "CASH" in reason:
            return (
                f"வணக்கம்{name}, COD பணம் தயாராக இல்லாததால் உங்கள் ஆர்டர் (AWB: {awb}) டெலிவரி செய்யப்படவில்லை. "
                "புதிய நேரத்தை தேர்வு செய்யலாமா அல்லது prepaid ஆக மாற்றலாமா? நிறுத்த STOP என அனுப்பவும்."
            )
        if "REFUS" in reason:
            return (
                f"வணக்கம்{name}, உங்கள் ஆர்டர் (AWB: {awb}) ஏற்கப்படவில்லை என தகவல் கிடைத்தது. "
                "இதை திரும்ப அனுப்ப (RTO) விரும்புகிறீர்களா அல்லது மறுமுறை டெலிவரி வேண்டுமா? நிறுத்த STOP என அனுப்பவும்."
            )
        return (
            f"வணக்கம்{name}, நீங்கள் இல்லாததால் உங்கள் ஆர்டர் (AWB: {awb}) டெலிவரி செய்யப்படவில்லை. "
            "மறு டெலிவரிக்கு விருப்பமான தேதி மற்றும் நேரம் (காலை/மதியம்/மாலை) தெரிவிக்கவும். நிறுத்த STOP என அனுப்பவும்."
        )

    # English default
    if "ADDRESS" in reason:
        return (
            f"Hi{name}, we couldn't deliver your order (AWB: {awb}) due to an incomplete address. "
            "Please share your corrected address, landmark, and 6-digit pincode so we can reschedule. Reply STOP to opt out."
        )
    if "COD" in reason or "CASH" in reason:
        return (
            f"Hi{name}, we couldn't deliver your order (AWB: {awb}) as COD payment wasn't ready. "
            "Would you like to schedule a new delivery slot or switch to prepaid? Reply STOP to opt out."
        )
    if "REFUS" in reason:
        return (
            f"Hi{name}, our rider noted that order (AWB: {awb}) was refused. "
            "Would you like to confirm Return to Origin (RTO) or reschedule delivery? Reply STOP to opt out."
        )
    return (
        f"Hi{name}, we missed you while attempting delivery for your order (AWB: {awb}). "
        "Please share your preferred date and slot (morning, afternoon, or evening) for a re-attempt. Reply STOP to opt out."
    )


def _format_confirmation(action: str, outcome: dict[str, Any], language: str) -> str:
    if action == "reattempt":
        d = outcome.get("date")
        s = outcome.get("slot")
        if language == "hi":
            return f"कृपया पुष्टि करें: क्या हम आपकी डिलीवरी {d} ({s}) के लिए पुनः शेड्यूल कर दें? (हाँ/नहीं)"
        if language == "hinglish":
            return f"Please confirm karein: kya hum aapki delivery {d} ({s}) ke liye reschedule kar dein? (Yes/No)"
        if language == "ta":
            return f"உறுதிப்படுத்தவும்: உங்கள் டெலிவரியை {d} ({s}) அன்று மீண்டும் திட்டமிடலாமா? (ஆம்/இல்லை)"
        return f"Please confirm: should I schedule a re-attempt for {d} ({s})? (Yes/No)"

    if action == "address":
        pin = outcome.get("pincode", "")
        lm = outcome.get("landmark", "")
        if language == "hi":
            return f"कृपया पुष्टि करें: क्या हम आपका पता (पिनकोड {pin}, लैंडमार्क: {lm}) अपडेट कर दें? (हाँ/नहीं)"
        if language == "hinglish":
            return f"Please confirm karein: kya hum aapka address (pincode {pin}, landmark: {lm}) update kar dein? (Yes/No)"
        if language == "ta":
            return f"உறுதிப்படுத்தவும்: உங்கள் முகவரியை (பின்கோடு {pin}, அடையாளம்: {lm}) புதுப்பிக்கலாமா? (ஆம்/இல்லை)"
        return f"Please confirm: should I update your delivery address (pincode {pin}, landmark: {lm})? (Yes/No)"

    if action == "payment_mode":
        if language == "hi":
            return "कृपया पुष्टि करें: क्या आप इस ऑर्डर को प्रीपेड (prepaid) में बदलना चाहते हैं? (हाँ/नहीं)"
        if language == "hinglish":
            return "Please confirm karein: kya hum is order ko prepaid switch kar dein? (Yes/No)"
        if language == "ta":
            return "உறுதிப்படுத்தவும்: இந்த ஆர்டரை prepaid ஆக மாற்றலாமா? (ஆம்/இல்லை)"
        return "Please confirm: should I switch this order's payment mode to prepaid? (Yes/No)"

    if action == "rto":
        if language == "hi":
            return "कृपया पुष्टि करें: क्या आप इस ऑर्डर को वापस (RTO) भेजना चाहते हैं? (हाँ/नहीं)"
        if language == "hinglish":
            return "Please confirm karein: kya aap is order ka return (RTO) confirm karna chahte hain? (Yes/No)"
        if language == "ta":
            return "உறுதிப்படுத்தவும்: இந்த ஆர்டரை திரும்ப அனுப்ப (RTO) உறுதிப்படுத்தலாமா? (ஆம்/இல்லை)"
        return "Please confirm: should I cancel this delivery and confirm Return to Origin (RTO)? (Yes/No)"

    return "Please confirm if you'd like me to proceed with this update. (Yes/No)"


def _format_committed(action: str, language: str) -> str:
    if action == "reattempt":
        if language == "hi":
            return "धन्यवाद! आपकी पुनः डिलीवरी सफलतापूर्वक शेड्यूल कर दी गई है।"
        if language == "hinglish":
            return "Thank you! Aapka re-attempt successfully schedule kar diya gaya hai."
        if language == "ta":
            return "நன்றி! உங்கள் மறு டெலிவரி வெற்றிகரமாக திட்டமிடப்பட்டுள்ளது."
        return "Thank you! Your delivery re-attempt has been scheduled."
    if action == "address":
        if language == "hi":
            return "धन्यवाद! आपका नया पता अपडेट कर दिया गया है।"
        if language == "hinglish":
            return "Thank you! Aapka updated address save kar diya gaya hai."
        if language == "ta":
            return "நன்றி! உங்கள் புதிய முகவரி புதுப்பிக்கப்பட்டுள்ளது."
        return "Thank you! Your updated delivery address has been saved."
    if action == "payment_mode":
        if language == "hi":
            return "धन्यवाद! आपका ऑर्डर प्रीपेड मोड में अपडेट कर दिया गया है।"
        if language == "hinglish":
            return "Thank you! Aapka order prepaid mode mein update ho gaya hai."
        if language == "ta":
            return "நன்றி! உங்கள் ஆர்டர் prepaid ஆக மாற்றப்பட்டுள்ளது."
        return "Thank you! Your payment mode has been updated to prepaid."
    if action == "rto":
        if language == "hi":
            return "आपका ऑर्डर वापसी (RTO) के लिए चिह्नित कर दिया गया है। धन्यवाद!"
        if language == "hinglish":
            return "Aapka order return (RTO) ke liye confirm kar diya gaya hai. Thank you!"
        if language == "ta":
            return "உங்கள் ஆர்டர் திரும்ப அனுப்ப (RTO) உறுதிப்படுத்தப்பட்டுள்ளது. நன்றி!"
        return "Understood. We have confirmed Return to Origin (RTO) for this order. Thank you!"
    return "Your request has been processed. Thank you!"


def _is_affirmative(text: str) -> bool:
    clean = re.sub(r"[.!?,]+", "", text.strip().lower())
    return clean in CONFIRM_YES or any(clean.startswith(w + " ") for w in ("yes", "haan", "han", "confirm", "ok"))


def _is_negative(text: str) -> bool:
    clean = re.sub(r"[.!?,]+", "", text.strip().lower())
    return clean in CONFIRM_NO or any(clean.startswith(w + " ") for w in ("no", "nahi", "nhi", "wrong"))


def _is_abusive(text: str) -> bool:
    low = text.lower()
    return any(m in low for m in ABUSE_MARKERS)


def _extract_slot(text: str) -> Optional[str]:
    low = text.lower()
    for slot, kws in SLOT_KEYWORDS.items():
        if any(k in low for k in kws):
            return slot
    return None


def _extract_date(text: str) -> Optional[str]:
    iso_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if iso_match:
        return iso_match.group(1)
    low = text.lower()
    now = datetime.now(IST)
    if "today" in low or "aaj" in low or "आज" in low or "இன்று" in low:
        return next_valid_reattempt_date(now, offset_days=0)
    if "tomorrow" in low or "kal" in low or "कल" in low or "நாளை" in low:
        return next_valid_reattempt_date(now, offset_days=1)
    if "day after" in low or "parso" in low:
        return next_valid_reattempt_date(now, offset_days=2)
    return None


def _heuristic_extract(masked_text: str, current_lang: str, state: str) -> dict[str, Any]:
    lang = detect_language(masked_text, default=current_lang)
    low = masked_text.lower()

    result: dict[str, Any] = {
        "intent": "unknown",
        "language": lang,
        "slot": None,
        "date": None,
        "address": None,
        "pincode": None,
        "landmark": None,
        "city": None,
        "switch_prepaid": False,
        "confirmed": False,
        "reply_text": "",
    }

    if _is_abusive(masked_text):
        result["intent"] = "abuse"
        return result

    if state == "CONFIRMING":
        if _is_affirmative(masked_text):
            result["intent"] = "confirm"
            result["confirmed"] = True
            return result
        if _is_negative(masked_text):
            result["intent"] = "deny"
            return result

    if any(p in low for p in REFUSAL_PHRASES):
        result["intent"] = "confirm_rto"
        return result

    if any(p in low for p in PREPAID_PHRASES):
        result["intent"] = "switch_to_prepaid"
        result["switch_prepaid"] = True
        return result

    pin_match = re.search(r"\b([1-9]\d{5})\b", masked_text)
    if pin_match:
        result["pincode"] = pin_match.group(1)

    lm_match = re.search(r"(?:near|landmark|opp\.?|opposite|beside)\s+([A-Za-z0-9 \-]{2,40})", masked_text, re.IGNORECASE)
    if lm_match:
        result["landmark"] = lm_match.group(1).strip(" .,")

    if result["pincode"] or "[ADDR_" in masked_text:
        result["intent"] = "address_update"
        result["address"] = masked_text.strip()
        return result

    slot = _extract_slot(masked_text)
    date = _extract_date(masked_text)
    if slot or date:
        result["intent"] = "reattempt"
        result["slot"] = slot
        result["date"] = date
        return result

    return result


def _call_llm_extractor(masked_text: str, conv: Conversation) -> Optional[dict[str, Any]]:
    settings = get_settings()
    if not settings.llm_api_key:
        return None

    system_prompt = (
        "You are Dellivery NDR Rescue AI. Mirror the customer's language (en, hi in Devanagari, "
        "hinglish, or ta in Tamil script). Never promise refunds, discounts, cashback, or waived fees. "
        "Return ONLY valid JSON with keys: "
        "{intent, language, slot, date, address, pincode, landmark, city, switch_prepaid, confirmed, reply_text}."
    )
    user_payload = json.dumps(
        {
            "state": conv.state,
            "reason_code": conv.reason_code,
            "current_language": conv.language,
            "extracted_outcome": conv.extracted_outcome,
            "customer_message_masked": masked_text,
        },
        ensure_ascii=False,
    )
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.llm_model}:generateContent?key={settings.llm_api_key}"
    )
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_payload}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(url, json=body)
            resp.raise_for_status()
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        return None
    return None


def _execute_tms_action(
    db: Session,
    conv: Conversation,
    tms: TMSClient,
    action: str,
    payload: dict[str, Any],
) -> tuple[bool, str]:
    try:
        if action == "reattempt":
            tms.schedule_reattempt(
                conv.awb,
                date=payload["date"],
                slot=payload["slot"],
                note=payload.get("note", "Customer confirmed via NDR Rescue"),
                conversation_id=conv.id,
                db=db,
                shipment_id=conv.shipment_id,
            )
            conv.status = "resolved"
        elif action == "address":
            tms.update_address(
                conv.awb,
                line1=payload["line1"],
                landmark=payload.get("landmark", ""),
                city=payload.get("city", ""),
                pincode=payload["pincode"],
                conversation_id=conv.id,
                db=db,
                shipment_id=conv.shipment_id,
            )
            conv.status = "resolved"
        elif action == "payment_mode":
            tms.switch_to_prepaid(
                conv.awb,
                conversation_id=conv.id,
                db=db,
                shipment_id=conv.shipment_id,
            )
            conv.status = "resolved"
        elif action == "rto":
            tms.confirm_rto(
                conv.awb,
                reason=payload.get("reason", "Customer requested RTO"),
                conversation_id=conv.id,
                db=db,
                shipment_id=conv.shipment_id,
            )
            conv.status = "rto"
        elif action == "opt_out":
            tms.opt_out(
                conv.awb,
                conversation_id=conv.id,
                db=db,
                shipment_id=conv.shipment_id,
            )
            conv.status = "opted_out"
        else:
            return False, f"Unknown action: {action}"

        shipment = db.query(Shipment).filter_by(id=conv.shipment_id).first()
        if shipment:
            shipment.status = conv.status
        return True, ""
    except TMSError as exc:
        return False, str(exc)


def process_customer_message(
    db: Session,
    conv: Conversation,
    customer_text: str,
    tms: TMSClient,
) -> list[dict[str, str]]:
    """
    Synchronous pipeline:
    safety (PII mask + STOP opt-out before LLM) -> FSM -> confirmation gate -> idempotent TMS write-back -> timeline log.
    """
    # 1. PII Masking before logs/LLM
    masked_text, updated_pii_map, found_types = mask_pii(customer_text, conv.pii_map)
    conv.pii_map = updated_pii_map

    if found_types:
        _log_event(db, conv, "pii_masked", {"types": found_types})

    _add_message(db, conv, "customer", customer_text, masked_text=masked_text)
    _log_event(db, conv, "message_received", {"text_masked": masked_text})

    # 2. Deterministic STOP / opt-out check BEFORE any LLM call
    if is_opt_out(customer_text):
        conv.state = "OPTED_OUT"
        conv.status = "opted_out"
        conv.resolved_at = utcnow()
        _log_event(db, conv, "opt_out", {"trigger": masked_text})
        _execute_tms_action(db, conv, tms, "opt_out", {})
        reply = (
            "आपकी सदस्यता समाप्त कर दी गई है। हम अब संदेश नहीं भेजेंगे।"
            if conv.language == "hi"
            else "நிறுத்தப்பட்டது. இனி செய்திகள் அனுப்பப்பட மாட்டாது."
            if conv.language == "ta"
            else "You have been opted out. We will not send any further messages about this order."
        )
        _add_message(db, conv, "agent", reply)
        _log_event(db, conv, "message_sent", {"text": reply, "role": "agent"})
        db.commit()
        return [{"text": reply}]

    # 3. Respect human takeover toggle
    if conv.human_takeover:
        db.commit()
        return []

    # 4. Extract structured intent (LLM if configured, deterministic fallback otherwise)
    extracted = _call_llm_extractor(masked_text, conv) or _heuristic_extract(
        masked_text, conv.language, conv.state
    )
    conv.language = extracted.get("language") or conv.language
    intent = str(extracted.get("intent") or "unknown").lower()

    outcome = dict(conv.extracted_outcome or {})

    # 5. Abuse de-escalation -> NEEDS_HUMAN
    if intent == "abuse":
        conv.state = "NEEDS_HUMAN"
        conv.status = "needs_human"
        shipment = db.query(Shipment).filter_by(id=conv.shipment_id).first()
        if shipment:
            shipment.status = "needs_human"
        reply = (
            "I'm sorry for the frustration. I'm connecting you with a human support specialist who can assist you shortly."
        )
        _add_message(db, conv, "agent", reply)
        _log_event(db, conv, "message_sent", {"text": reply, "escalated": True})
        db.commit()
        return [{"text": reply}]

    # 6. Handle CONFIRMING state (mandatory explicit confirmation gate)
    if conv.state == "CONFIRMING" and conv.pending_action:
        if extracted.get("confirmed") or _is_affirmative(masked_text):
            pending = conv.pending_action
            action = pending["action"]
            payload = dict(pending["payload"])
            # Restore PII placeholders ONLY at TMS boundary
            restored_payload = {
                k: (unmask_pii(v, conv.pii_map) if isinstance(v, str) else v)
                for k, v in payload.items()
            }
            ok, err = _execute_tms_action(db, conv, tms, action, restored_payload)
            if ok:
                conv.state = "CLOSED_REFUSED" if action == "rto" else "COMMITTED"
                conv.resolved_at = utcnow()
                conv.pending_action = None
                reply = _format_committed(action, conv.language)
            else:
                conv.state = "NEEDS_HUMAN"
                conv.status = "needs_human"
                reply = (
                    "Sorry, we hit a temporary issue updating your order. "
                    "Our operations team has been notified and will complete this shortly."
                )
            safe_reply, blocked = check_and_sanitize_reply(reply)
            _add_message(db, conv, "agent", safe_reply, meta={"promise_blocked": blocked, "tms_error": err or None})
            _log_event(db, conv, "message_sent", {"text": safe_reply, "action": action, "ok": ok})
            db.commit()
            return [{"text": safe_reply}]

        if _is_negative(masked_text):
            conv.pending_action = None
            conv.state = "COLLECTING"
            reply = "No problem! Please share the updated delivery slot, address, or preference you'd like instead."
            _add_message(db, conv, "agent", reply)
            _log_event(db, conv, "message_sent", {"text": reply})
            db.commit()
            return [{"text": reply}]

    # 7. Transition OPENING -> COLLECTING and gather structured fields
    if conv.state == "OPENING":
        conv.state = "COLLECTING"

    if intent == "confirm_rto":
        outcome["action"] = "rto"
        conv.extracted_outcome = outcome
        conv.pending_action = {"action": "rto", "payload": {"reason": "Customer requested RTO"}}
        conv.state = "CONFIRMING"
        reply = _format_confirmation("rto", outcome, conv.language)

    elif intent == "switch_to_prepaid" or extracted.get("switch_prepaid"):
        outcome["switch_prepaid"] = True
        conv.extracted_outcome = outcome
        conv.pending_action = {"action": "payment_mode", "payload": {"mode": "prepaid"}}
        conv.state = "CONFIRMING"
        reply = _format_confirmation("payment_mode", outcome, conv.language)

    elif intent == "address_update" or extracted.get("pincode") or extracted.get("address"):
        if extracted.get("address"):
            outcome["address"] = extracted["address"]
        if extracted.get("pincode"):
            outcome["pincode"] = extracted["pincode"]
        if extracted.get("landmark"):
            outcome["landmark"] = extracted["landmark"]
        if extracted.get("city"):
            outcome["city"] = extracted["city"]
        conv.extracted_outcome = outcome

        if outcome.get("pincode") and outcome.get("address"):
            # Optional pincode serviceability check (best-effort)
            serviceable = True
            try:
                pin_info = tms.check_pincode(outcome["pincode"])
                if isinstance(pin_info, dict) and pin_info.get("serviceable") is False:
                    serviceable = False
            except TMSError:
                pass

            if not serviceable:
                conv.state = "NEEDS_HUMAN"
                conv.status = "needs_human"
                reply = (
                    f"Sorry, pincode {outcome['pincode']} appears unserviceable right now. "
                    "I've escalated this to our ops team for help."
                )
            else:
                conv.pending_action = {
                    "action": "address",
                    "payload": {
                        "line1": outcome["address"],
                        "landmark": outcome.get("landmark") or "",
                        "city": outcome.get("city") or "",
                        "pincode": outcome["pincode"],
                    },
                }
                conv.state = "CONFIRMING"
                reply = _format_confirmation("address", outcome, conv.language)
        else:
            reply = "Got it! Please also share your 6-digit pincode and nearest landmark so I can verify serviceability."

    elif intent == "reattempt" or extracted.get("slot") or extracted.get("date"):
        if extracted.get("slot"):
            outcome["slot"] = extracted["slot"]
        if extracted.get("date"):
            outcome["date"] = extracted["date"]
        conv.extracted_outcome = outcome

        slot = outcome.get("slot")
        date = outcome.get("date") or next_valid_reattempt_date()
        if slot and not validate_reattempt_date(date):
            reply = (
                f"Sorry, {date} isn't available for delivery (re-attempts are available today to 3 days ahead, excluding Sunday). "
                "Please choose another date."
            )
            outcome.pop("date", None)
            conv.extracted_outcome = outcome
        elif slot:
            outcome["date"] = date
            conv.extracted_outcome = outcome
            conv.pending_action = {
                "action": "reattempt",
                "payload": {"date": date, "slot": slot, "note": "Customer confirmed via NDR Rescue"},
            }
            conv.state = "CONFIRMING"
            reply = _format_confirmation("reattempt", outcome, conv.language)
        else:
            reply = "Sure! Which slot works best for you: morning, afternoon, or evening?"
    else:
        reply = extracted.get("reply_text") or (
            "I can help you reschedule your delivery (morning/afternoon/evening), "
            "update your address with pincode, switch COD to prepaid, or confirm Return to Origin. What would you prefer?"
        )

    # 8. Deterministic promise blocker before returning/logging
    safe_reply, was_blocked = check_and_sanitize_reply(reply)
    if was_blocked:
        _log_event(db, conv, "safety_promise_blocked", {"original_len": len(reply)})

    _add_message(db, conv, "agent", safe_reply, meta={"promise_blocked": was_blocked})
    _log_event(db, conv, "message_sent", {"text": safe_reply, "state": conv.state})
    db.commit()
    return [{"text": safe_reply}]


def send_reminder(db: Session, conversation_id: str) -> Optional[dict[str, str]]:
    """Sends at most 1 follow-up reminder if no reply yet."""
    conv = db.query(Conversation).filter_by(id=conversation_id).first()
    if not conv or conv.reminder_sent or conv.human_takeover:
        return None
    if conv.status not in {"open"}:
        return None

    reminder_text = (
        f"अनुस्मारक: कृपया अपने ऑर्डर (AWB: {conv.awb}) के लिए डिलीवरी समय या पता बताएं ताकि हम सहायता कर सकें।"
        if conv.language == "hi"
        else f"நினைவூட்டல்: உங்கள் ஆர்டர் (AWB: {conv.awb}) மறு டெலிவரிக்கு விருப்பமான நேரத்தை தெரிவிக்கவும்."
        if conv.language == "ta"
        else f"Friendly reminder: please reply with your preferred delivery slot or updated address for order AWB {conv.awb}."
    )
    conv.reminder_sent = True
    _add_message(db, conv, "agent", reminder_text, meta={"reminder": True})
    _log_event(db, conv, "reminder_sent", {"text": reminder_text})
    db.commit()
    return {"text": reminder_text}
