from __future__ import annotations

import re
from typing import Optional

# Order matters: check specific IDs/emails/phones before generic flat/house lines.
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_AADHAAR_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_ADDR_LINE_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|door\s*no\.?|plot|apt|apartment|room|bldg|building|block)"
    r"[\s.:#-]*[A-Za-z0-9/\-]{1,12}(?:\s*,\s*[A-Za-z0-9 .\-]{2,30})?",
    re.IGNORECASE,
)

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", _EMAIL_RE),
    ("PAN", _PAN_RE),
    ("AADHAAR", _AADHAAR_RE),
    ("PHONE", _PHONE_RE),
    ("ADDR", _ADDR_LINE_RE),
]

_STANDALONE_STOP_RE = re.compile(r"^\s*stop(?:\s+please)?[.!?\s]*$", re.IGNORECASE)
_OPT_OUT_PHRASES = (
    "unsubscribe",
    "do not message",
    "don't message",
    "dont message",
    "stop messaging",
    "stop texting",
    "stop sending",
    "stop calling",
    "stop whatsapp",
    "stop sms",
    "no more messages",
    "opt out",
    "opt-out",
    "message mat bhejo",
    "msg mat bhejo",
    "band karo",
    "band kardo",
    "संदेश न भेजें",
    "मैसेज मत भेजो",
    "बंद करो",
    "நிறுத்து",
    "செய்தி அனுப்ப வேண்டாம்",
)

_FALSE_PROMISE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"\b(?:we(?:'ll| will)|i(?:'ll| will)|you(?:'ll| will) get|guaranteed|promise[d]?|offering|approved?)\b"
        r"[^.!?\n]{0,60}\b(?:refund|discount|cashback|cash back|coupon|voucher|freebie|waive[d]?\s+fee|fee\s+waiver|free\s+delivery)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:full\s+refund|instant\s+refund|extra\s+discount|\d+%\s*(?:off|discount|cashback)|fee\s+waived|waived\s+fees?|free\s+shipping)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:रिफंड|डिस्काउंट|कैशबैक|छूट).{0,25}(?:देंगे|मिलेगा|कर देंगे|पक्का)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:பணம் திரும்ப|தள்ளுபடி|கேஷ்பேக்).{0,25}(?:வழங்கப்படும்|கிடைக்கும்|உறுதி)",
        re.IGNORECASE,
    ),
]

SAFE_PROMISE_FALLBACK = (
    "I cannot promise refunds, discounts, cashback, or fee waivers. "
    "I can help reschedule your delivery, update your address, switch COD to prepaid, or confirm a return to origin."
)


def mask_pii(
    text: str,
    existing_map: Optional[dict[str, str]] = None,
) -> tuple[str, dict[str, str], list[str]]:
    """Replace PII with reversible placeholders like [PHONE_1], [EMAIL_1], [AADHAAR_1], [PAN_1], [ADDR_1]."""
    pii_map: dict[str, str] = dict(existing_map or {})
    reverse_map: dict[str, str] = {v: k for k, v in pii_map.items()}
    counters: dict[str, int] = {}
    for key in pii_map:
        label = key.strip("[]").rsplit("_", 1)[0]
        counters[label] = counters.get(label, 0) + 1

    found_types: set[str] = set()
    masked = text

    for label, pattern in _PATTERNS:
        def _repl(match: re.Match[str], _label: str = label) -> str:
            value = match.group(0)
            if value in reverse_map:
                found_types.add(_label)
                return reverse_map[value]
            idx = counters.get(_label, 0) + 1
            counters[_label] = idx
            placeholder = f"[{_label}_{idx}]"
            pii_map[placeholder] = value
            reverse_map[value] = placeholder
            found_types.add(_label)
            return placeholder

        masked = pattern.sub(_repl, masked)

    return masked, pii_map, sorted(found_types)


def unmask_pii(text: str, pii_map: Optional[dict[str, str]]) -> str:
    if not pii_map:
        return text
    restored = text
    for placeholder, original in pii_map.items():
        restored = restored.replace(placeholder, original)
    return restored


def is_opt_out(text: str) -> bool:
    """Deterministic opt-out check executed before any LLM call."""
    if not text:
        return False
    stripped = text.strip()
    if _STANDALONE_STOP_RE.match(stripped):
        return True
    lowered = stripped.lower()
    return any(phrase in lowered for phrase in _OPT_OUT_PHRASES)


def check_and_sanitize_reply(text: str) -> tuple[str, bool]:
    """Blocks promises of refunds, discounts, cashback, or waived fees."""
    if not text:
        return text, False
    for pattern in _FALSE_PROMISE_PATTERNS:
        if pattern.search(text):
            return SAFE_PROMISE_FALLBACK, True
    return text, False


def sanitize_reply(text: str) -> str:
    safe_text, _ = check_and_sanitize_reply(text)
    return safe_text
