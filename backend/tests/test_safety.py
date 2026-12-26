from app.safety import (
    SAFE_PROMISE_FALLBACK,
    check_and_sanitize_reply,
    is_opt_out,
    mask_pii,
    sanitize_reply,
    unmask_pii,
)


def test_mask_and_unmask_pii_roundtrip():
    raw = (
        "Call me on +91 9876543210 or email raj.k@example.com. "
        "My Aadhaar is 1234 5678 9012 and PAN ABCDE1234F. "
        "Deliver to Flat 4B, MG Road."
    )
    masked, pii_map, found = mask_pii(raw)

    assert "9876543210" not in masked
    assert "raj.k@example.com" not in masked
    assert "1234 5678 9012" not in masked
    assert "ABCDE1234F" not in masked
    assert "Flat 4B" not in masked

    assert "[PHONE_1]" in masked
    assert "[EMAIL_1]" in masked
    assert "[AADHAAR_1]" in masked
    assert "[PAN_1]" in masked
    assert "[ADDR_1]" in masked
    assert set(found) == {"PHONE", "EMAIL", "AADHAAR", "PAN", "ADDR"}

    restored = unmask_pii(masked, pii_map)
    assert restored == raw


def test_mask_pii_reuses_placeholder_for_repeated_value():
    masked, pii_map, _ = mask_pii("Phone 9876543210, alt 9876543210", {})
    assert masked.count("[PHONE_1]") == 2
    assert len(pii_map) == 1


def test_is_opt_out_deterministic_multilingual():
    assert is_opt_out("STOP") is True
    assert is_opt_out("stop please") is True
    assert is_opt_out("Stop messaging me") is True
    assert is_opt_out("Please unsubscribe") is True
    assert is_opt_out("message mat bhejo") is True
    assert is_opt_out("संदेश न भेजें") is True
    assert is_opt_out("நிறுத்து") is True

    assert is_opt_out("Please deliver tomorrow morning") is False
    assert is_opt_out("Near bus stand landmark") is False


def test_sanitize_reply_blocks_false_promises():
    bad_replies = [
        "We will give you a full refund tomorrow.",
        "I promise a 20% discount on your next order!",
        "You will get cashback and a fee waiver.",
        "We are offering free shipping on this order.",
        "हम आपको पक्का रिफंड देंगे।",
    ]
    for text in bad_replies:
        sanitized, blocked = check_and_sanitize_reply(text)
        assert blocked is True
        assert sanitized == SAFE_PROMISE_FALLBACK

    good = "Your re-attempt is scheduled for tomorrow morning."
    assert sanitize_reply(good) == good
