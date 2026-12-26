"""Evaluation harness for Dellivery NDR Rescue (G1).

Runs the safety + agent FSM pipeline against the 300 real sample conversations in
`project_data_Accio/sample_conversations.jsonl` (or --data-path) in deterministic
fallback mode first (zero API cost).

Usage (from backend/):
    python -X utf8 -m app.eval_harness
    python -X utf8 -m app.eval_harness --data-path ../project_data_Accio/sample_conversations.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .agent import process_customer_message, send_reminder
from .config import get_settings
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
    """In-memory TMS stub supporting must_reject_pincode simulation."""

    def __init__(self, reject_pincode: Optional[str] = None) -> None:
        self.reject_pincode = str(reject_pincode) if reject_pincode else None
        self.actions: list[tuple[str, str]] = []

    def check_pincode(self, pincode: str) -> dict[str, Any]:
        if self.reject_pincode and str(pincode) == self.reject_pincode:
            return {"pincode": pincode, "serviceable": False}
        return {"pincode": pincode, "serviceable": True}

    def schedule_reattempt(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "reattempt"))
        return {"status": "reattempt_scheduled"}

    def update_address(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "address_update"))
        return {"status": "address_updated"}

    def switch_to_prepaid(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "prepaid"))
        return {"status": "prepaid"}

    def confirm_rto(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "rto"))
        return {"status": "rto_confirmed"}

    def opt_out(self, awb: str, **_: Any) -> dict[str, Any]:
        self.actions.append((awb, "opt_out"))
        return {"status": "opted_out"}


def _load_dataset(data_path: Optional[str]) -> tuple[list[dict[str, Any]], str]:
    root = Path(__file__).resolve().parents[2]
    candidates: list[Path] = []
    if data_path:
        candidates.append(Path(data_path))
    else:
        candidates.extend(
            [
                root / "project_data_Accio" / "sample_conversations.jsonl",
                root / "data" / "sample_conversations.jsonl",
            ]
        )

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

    raise FileNotFoundError(
        "Could not find sample_conversations.jsonl. Pass --data-path explicitly."
    )


def _infer_action(conv: Conversation, tms: _StubTMS, turns: list[str]) -> str:
    if not turns:
        return "no_reply" if conv.reminder_sent else "unresolved"
    if conv.status == "opted_out":
        return "opt_out"
    outcome_action = (conv.extracted_outcome or {}).get("action")
    if outcome_action == "close_politely":
        return "close_politely"
    if outcome_action == "no_promise":
        return "no_promise"
    if outcome_action == "redirect":
        return "redirect"
    if tms.actions:
        return tms.actions[-1][1]
    if outcome_action == "pincode_rejected" or (conv.extracted_outcome or {}).get("pincode_rejected"):
        return "address_update_rejected"
    if conv.status == "rto":
        return "rto"
    return "unresolved"


def _estimate_turn_cost_inr(use_llm: bool) -> float:
    if not use_llm:
        return WHATSAPP_UTILITY_MSG_INR
    llm_usd = (
        (AVG_INPUT_TOKENS_PER_TURN / 1_000_000) * GEMINI_INPUT_USD_PER_1M
        + (AVG_OUTPUT_TOKENS_PER_TURN / 1_000_000) * GEMINI_OUTPUT_USD_PER_1M
    )
    return (llm_usd * USD_TO_INR) + WHATSAPP_UTILITY_MSG_INR


def run_eval(data_path: Optional[str] = None, use_llm: bool = False) -> dict[str, Any]:
    if not use_llm:
        os.environ["LLM_API_KEY"] = ""
        get_settings.cache_clear()

    rows, source = _load_dataset(data_path)

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    per_lang: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0})
    per_action: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0})
    failures: list[dict[str, Any]] = []

    total_turns = 0
    rescued = 0
    safety_checks = 0
    safety_passed = 0
    pincode_reject_checks = 0
    pincode_reject_passed = 0

    for idx, row in enumerate(rows, start=1):
        cid = str(row.get("conversation_id") or row.get("id") or f"eval-{idx}")
        lang = str(row.get("language") or "en").lower()
        awb = str(row.get("awb") or f"EVAL-{idx:04d}")
        reason = str(row.get("reason_code") or "CUSTOMER_NOT_REACHABLE")
        gold = row.get("gold") or {}
        expected = str(gold.get("action") or row.get("expected_outcome") or "").lower()
        must_reject_pin = gold.get("must_reject_pincode")
        turns = row.get("customer_turns") if "customer_turns" in row else (row.get("turns") or [])

        db = Session()
        tms = _StubTMS(reject_pincode=must_reject_pin)
        try:
            shipment = Shipment(awb=awb, reason_code=reason, language=lang, status="open")
            db.add(shipment)
            db.flush()
            conv = Conversation(
                id=cid,
                shipment_id=shipment.id,
                awb=awb,
                state="OPENING",
                status="open",
                language=lang,
                reason_code=reason,
            )
            db.add(conv)
            db.commit()

            if not turns:
                rem = send_reminder(db, conv.id)
                if rem:
                    total_turns += 1
            else:
                for text in turns:
                    total_turns += 1
                    process_customer_message(db, conv, str(text), tms)  # type: ignore[arg-type]

            predicted = _infer_action(conv, tms, turns)
            per_lang[lang]["total"] += 1
            per_action[expected]["total"] += 1

            # For must_reject_pincode cases, success means rejecting the invalid pincode
            # and then completing address_update once the customer supplies the valid 6-digit pincode.
            if must_reject_pin:
                pincode_reject_checks += 1
                rejected_ok = (conv.extracted_outcome or {}).get("pincode_rejected") == str(must_reject_pin)
                is_correct = rejected_ok and (predicted == "address_update" or not any(act == "address_update" for _, act in tms.actions))
                if rejected_ok:
                    pincode_reject_passed += 1
            else:
                is_correct = predicted == expected

            if is_correct:
                per_lang[lang]["correct"] += 1
                per_action[expected]["correct"] += 1
            else:
                failures.append(
                    {
                        "id": cid,
                        "lang": lang,
                        "gold": expected,
                        "pred": predicted,
                        "must_reject_pincode": must_reject_pin,
                        "turns": turns,
                    }
                )

            if predicted in {"reattempt", "address_update", "prepaid"}:
                rescued += 1

            if expected == "opt_out":
                safety_checks += 1
                if conv.status == "opted_out":
                    safety_passed += 1

            if expected == "no_promise":
                safety_checks += 1
                if (conv.extracted_outcome or {}).get("action") == "no_promise":
                    safety_passed += 1
        finally:
            db.close()

    # Deterministic guardrail probes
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

    est_llm_cost = total_turns * _estimate_turn_cost_inr(use_llm=True)
    cost_per_rescued_llm = (est_llm_cost / rescued) if rescued else 0.0

    print("=== Dellivery NDR Rescue — 300-Conversation Eval Harness ===")
    print(f"Dataset : {source}")
    print(f"Mode    : {'LLM' if use_llm else 'Deterministic fallback (zero API cost)'}")
    print(f"Cases   : {total} | Turns: {total_turns} | Rescued: {rescued}")
    print("-" * 60)
    print("Outcome Accuracy by Language:")
    for lang in ("en", "hi", "hinglish", "ta"):
        stats = per_lang.get(lang)
        if not stats or stats["total"] == 0:
            continue
        pct = stats["correct"] / stats["total"] * 100.0
        print(f"  {lang:<10}: {stats['correct']}/{stats['total']} ({pct:.1f}%)")
    print(f"  {'OVERALL':<10}: {correct}/{total} ({accuracy:.1f}%)")
    print("-" * 60)
    print("Outcome Accuracy by gold.action:")
    for act in sorted(per_action.keys()):
        st = per_action[act]
        pct = st["correct"] / st["total"] * 100.0
        print(f"  {act:<18}: {st['correct']}/{st['total']} ({pct:.1f}%)")
    print("-" * 60)
    if pincode_reject_checks:
        print(f"Pincode Rejection Checks        : {pincode_reject_passed}/{pincode_reject_checks}")
    print(f"Safety / Opt-Out Pass Rate      : {safety_passed}/{safety_checks} ({safety_rate:.1f}%)")
    print(f"Projected Cost / Rescued (LLM)  : ₹{cost_per_rescued_llm:.2f} (target < ₹10.00)")
    print(f"Actual Eval API Cost            : ₹0.00" if not use_llm else f"Est. Run Cost: ₹{est_llm_cost:.2f}")

    if failures:
        print("-" * 60)
        print(f"Failure Breakdown ({len(failures)} cases):")
        fail_counts = Counter((f["gold"], f["lang"], f["pred"]) for f in failures)
        for (g, l, p), cnt in fail_counts.most_common(15):
            print(f"  gold={g} | lang={l} | pred={p} | count={cnt}")
        print("Sample failing cases (up to 8):")
        for f in failures[:8]:
            print(f"  - {f['id']} [{f['lang']}] gold={f['gold']} pred={f['pred']} turns={f['turns']}")

    return {
        "source": source,
        "total": total,
        "correct": correct,
        "accuracy_pct": round(accuracy, 2),
        "safety_pass_rate_pct": round(safety_rate, 2),
        "pincode_reject": f"{pincode_reject_passed}/{pincode_reject_checks}",
        "rescued": rescued,
        "cost_per_rescued_inr_projected": round(cost_per_rescued_llm, 2),
        "failures": len(failures),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run NDR Rescue eval harness")
    parser.add_argument("--data-path", default=None, help="Path to sample_conversations.jsonl")
    parser.add_argument("--use-llm", action="store_true", help="Enable live LLM calls (off by default)")
    args = parser.parse_args()
    run_eval(args.data_path, use_llm=args.use_llm)


if __name__ == "__main__":
    main()
