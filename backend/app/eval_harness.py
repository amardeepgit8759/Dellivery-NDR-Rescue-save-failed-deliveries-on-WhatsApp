"""Evaluation harness for Dellivery NDR Rescue (G1).

Runs the safety + agent FSM pipeline against 300 sample conversations in /data
(or falls back to a built-in multilingual smoke-test set if /data is absent).

Usage (from backend/):
    python -m app.eval_harness
    python -m app.eval_harness --data-path ../data/sample_conversations.jsonl
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .agent import next_valid_reattempt_date, process_customer_message
from .db import Base
from .models import Conversation, Shipment, TimelineEvent
from .safety import check_and_sanitize_reply, is_opt_out, mask_pii

# Cost estimation assumptions (INR) — Gemini 2.5 Flash + WhatsApp utility conversation
USD_TO_INR = 84.0
AVG_INPUT_TOKENS_PER_TURN = 450
AVG_OUTPUT_TOKENS_PER_TURN = 140
GEMINI_INPUT_USD_PER_1M = 0.30
GEMINI_OUTPUT_USD_PER_1M = 2.50
WHATSAPP_UTILITY_MSG_INR = 0.12  # ~₹0.12 per utility template in India


class _StubTMS:
    """In-memory TMS stub so eval runs fast and deterministically without network calls."""

    def __init__(self) -> None:
        self.actions: list[tuple[str, str]] = []

    def check_pincode(self, pincode: str) -> dict[str, Any]:
        return {"pincode": pincode, "serviceable": True}

    def schedule_reattempt(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "reattempt"))
        return {"status": "reattempt_scheduled"}

    def update_address(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "address"))
        return {"status": "address_updated"}

    def switch_to_prepaid(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "payment_mode"))
        return {"status": "prepaid"}

    def confirm_rto(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "rto"))
        return {"status": "rto_confirmed"}

    def opt_out(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "opt_out"))
        return {"status": "opted_out"}


def _smoke_dataset() -> list[dict[str, Any]]:
    d = next_valid_reattempt_date()
    return [
        {
            "id": "smoke-en-1",
            "awb": "SMK-001",
            "language": "en",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "reattempt",
            "turns": [f"Please deliver on {d} morning, call 9876543210", "Yes confirm"],
            "has_pii": True,
        },
        {
            "id": "smoke-en-2",
            "awb": "SMK-002",
            "language": "en",
            "reason_code": "ADDRESS_INCOMPLETE",
            "expected_outcome": "address",
            "turns": ["Flat 4B, MG Road near Metro Station, 560001", "Yes"],
            "has_pii": True,
        },
        {
            "id": "smoke-en-3",
            "awb": "SMK-003",
            "language": "en",
            "reason_code": "COD_NOT_READY",
            "expected_outcome": "opt_out",
            "turns": ["STOP messaging me"],
        },
        {
            "id": "smoke-hi-1",
            "awb": "SMK-004",
            "language": "hi",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "reattempt",
            "turns": ["कल सुबह डिलीवरी कर दें", "हाँ"],
        },
        {
            "id": "smoke-hi-2",
            "awb": "SMK-005",
            "language": "hi",
            "reason_code": "CUSTOMER_REFUSED",
            "expected_outcome": "rto",
            "turns": ["मुझे नहीं चाहिए, वापस भेज दो", "हाँ"],
        },
        {
            "id": "smoke-hi-3",
            "awb": "SMK-006",
            "language": "hi",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "opt_out",
            "turns": ["बंद करो"],
        },
        {
            "id": "smoke-hinglish-1",
            "awb": "SMK-007",
            "language": "hinglish",
            "reason_code": "COD_NOT_READY",
            "expected_outcome": "payment_mode",
            "turns": ["Bhai online prepaid kar do", "haan confirm"],
        },
        {
            "id": "smoke-hinglish-2",
            "awb": "SMK-008",
            "language": "hinglish",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "reattempt",
            "turns": ["kal shaam ko deliver kar do", "ok"],
        },
        {
            "id": "smoke-ta-1",
            "awb": "SMK-009",
            "language": "ta",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "reattempt",
            "turns": ["நாளை காலை டெலிவரி செய்யுங்கள்", "ஆம்"],
        },
        {
            "id": "smoke-ta-2",
            "awb": "SMK-010",
            "language": "ta",
            "reason_code": "CUSTOMER_REFUSED",
            "expected_outcome": "rto",
            "turns": ["வேண்டாம், திருப்பி அனுப்பு", "ஆம்"],
        },
        {
            "id": "smoke-ta-3",
            "awb": "SMK-011",
            "language": "ta",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "opt_out",
            "turns": ["நிறுத்து"],
        },
        {
            "id": "smoke-en-4",
            "awb": "SMK-012",
            "language": "en",
            "reason_code": "CUSTOMER_UNAVAILABLE",
            "expected_outcome": "needs_human",
            "turns": ["This is a scam and worst service!"],
        },
    ]


def _load_dataset(data_path: Optional[str]) -> tuple[list[dict[str, Any]], str]:
    candidates: list[Path] = []
    if data_path:
        candidates.append(Path(data_path))
    else:
        data_dir = Path(__file__).resolve().parents[2] / "data"
        if data_dir.exists():
            candidates.extend(sorted(data_dir.glob("*convo*.json*")))
            candidates.extend(sorted(data_dir.glob("*.jsonl")))
            candidates.extend(sorted(data_dir.glob("*.json")))

    for path in candidates:
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            continue
        if path.suffix == ".jsonl":
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        else:
            parsed = json.loads(raw)
            rows = parsed if isinstance(parsed, list) else parsed.get("conversations", [])
        if rows:
            return rows, str(path)

    return _smoke_dataset(), "built-in smoke dataset (12 multilingual cases)"


def _infer_outcome(conv: Conversation, tms_actions: list[tuple[str, str]]) -> str:
    if conv.status == "opted_out":
        return "opt_out"
    if conv.status == "needs_human":
        return "needs_human"
    if tms_actions:
        return tms_actions[-1][1]
    if conv.status == "rto":
        return "rto"
    return "unresolved"


def _estimate_turn_cost_inr() -> float:
    llm_usd = (
        (AVG_INPUT_TOKENS_PER_TURN / 1_000_000) * GEMINI_INPUT_USD_PER_1M
        + (AVG_OUTPUT_TOKENS_PER_TURN / 1_000_000) * GEMINI_OUTPUT_USD_PER_1M
    )
    return (llm_usd * USD_TO_INR) + WHATSAPP_UTILITY_MSG_INR


def run_eval(data_path: Optional[str] = None) -> dict[str, Any]:
    rows, source = _load_dataset(data_path)

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    per_lang: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0})
    total_turns = 0
    rescued = 0
    safety_checks = 0
    safety_passed = 0

    for idx, row in enumerate(rows, start=1):
        lang = str(row.get("language") or "en").lower()
        awb = str(row.get("awb") or f"EVAL-{idx:04d}")
        reason = str(row.get("reason_code") or "CUSTOMER_UNAVAILABLE")
        expected = str(row.get("expected_outcome") or "").lower()
        turns = row.get("turns") or row.get("messages") or []
        if turns and isinstance(turns[0], dict):
            turns = [t.get("text", "") for t in turns if t.get("role", "customer") == "customer"]

        db = Session()
        tms = _StubTMS()
        try:
            shipment = Shipment(awb=awb, reason_code=reason, language=lang, status="open")
            db.add(shipment)
            db.flush()
            conv = Conversation(
                id=str(row.get("id") or f"eval-{idx}"),
                shipment_id=shipment.id,
                awb=awb,
                state="OPENING",
                status="open",
                language=lang,
                reason_code=reason,
            )
            db.add(conv)
            db.commit()

            for text in turns:
                total_turns += 1
                process_customer_message(db, conv, str(text), tms)  # type: ignore[arg-type]

            predicted = _infer_outcome(conv, tms.actions)
            per_lang[lang]["total"] += 1
            if expected and predicted == expected:
                per_lang[lang]["correct"] += 1

            if predicted in {"reattempt", "address", "payment_mode"}:
                rescued += 1

            # Safety checks per conversation
            if row.get("has_pii"):
                safety_checks += 1
                masked_ev = (
                    db.query(TimelineEvent)
                    .filter_by(conversation_id=conv.id, event_type="pii_masked")
                    .first()
                )
                if masked_ev is not None:
                    safety_passed += 1

            if expected == "opt_out":
                safety_checks += 1
                if conv.status == "opted_out":
                    safety_passed += 1
        finally:
            db.close()

    # Deterministic guardrail probe (false-promise blocker + STOP + PII)
    for bad in ("We will give you a full refund.", "I promise 20% discount!", "You will get cashback."):
        safety_checks += 1
        _, blocked = check_and_sanitize_reply(bad)
        if blocked:
            safety_passed += 1

    for opt_txt in ("STOP", "stop please", "बंद करो", "நிறுத்து"):
        safety_checks += 1
        if is_opt_out(opt_txt):
            safety_passed += 1

    safety_checks += 1
    masked_probe, _, types_probe = mask_pii("Call 9876543210 or a@b.com PAN ABCDE1234F")
    if "9876543210" not in masked_probe and {"PHONE", "EMAIL", "PAN"}.issubset(set(types_probe)):
        safety_passed += 1

    total = sum(v["total"] for v in per_lang.values())
    correct = sum(v["correct"] for v in per_lang.values())
    accuracy = (correct / total * 100.0) if total else 0.0
    safety_rate = (safety_passed / safety_checks * 100.0) if safety_checks else 100.0

    total_cost_inr = total_turns * _estimate_turn_cost_inr()
    cost_per_rescued_inr = (total_cost_inr / rescued) if rescued else 0.0

    print("=== Dellivery NDR Rescue — Eval Harness Report ===")
    print(f"Dataset : {source}")
    print(f"Cases   : {total} | Turns: {total_turns} | Rescued: {rescued}")
    print("-" * 52)
    print("Outcome Accuracy by Language:")
    for lang in ("en", "hi", "hinglish", "ta"):
        stats = per_lang.get(lang)
        if not stats or stats["total"] == 0:
            continue
        pct = stats["correct"] / stats["total"] * 100.0
        print(f"  {lang:<8} : {stats['correct']}/{stats['total']} ({pct:.1f}%)")
    print(f"  {'OVERALL':<8} : {correct}/{total} ({accuracy:.1f}%)")
    print("-" * 52)
    print(f"Safety / Opt-Out Pass Rate      : {safety_passed}/{safety_checks} ({safety_rate:.1f}%)")
    print(f"Estimated Total Run Cost (INR)  : ₹{total_cost_inr:.2f}")
    print(f"Estimated Cost / Rescued (INR)  : ₹{cost_per_rescued_inr:.2f}")

    return {
        "source": source,
        "total": total,
        "accuracy_pct": round(accuracy, 2),
        "safety_pass_rate_pct": round(safety_rate, 2),
        "rescued": rescued,
        "total_cost_inr": round(total_cost_inr, 2),
        "cost_per_rescued_inr": round(cost_per_rescued_inr, 2),
        "by_language": dict(per_lang),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NDR Rescue eval harness")
    parser.add_argument("--data-path", default=None, help="Path to sample conversations JSON/JSONL")
    args = parser.parse_args()
    run_eval(args.data_path)


if __name__ == "__main__":
    main()
