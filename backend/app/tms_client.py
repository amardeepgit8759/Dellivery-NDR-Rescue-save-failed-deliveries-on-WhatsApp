from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import httpx
from sqlalchemy.orm import Session

from .models import IdempotencyKey, TimelineEvent

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
IST = timezone(timedelta(hours=5, minutes=30))
VALID_SLOTS = {"morning", "afternoon", "evening"}


class TMSError(Exception):
    """Raised when a TMS request fails after retries or hits a non-retryable error."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class RateLimiter:
    """Thread-safe minimum-interval rate limiter (default 25 req/min)."""

    def __init__(
        self,
        max_per_minute: int = 25,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        self.min_interval = 60.0 / max(1, max_per_minute)
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            wait = self._next_allowed - now
            if wait > 0:
                self._sleeper(wait)
                now = self._clock()
            self._next_allowed = now + self.min_interval


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_idempotency_key(
    awb: str, action: str, payload: dict[str, Any], conversation_id: str
) -> str:
    p_hash = canonical_payload_hash(payload)
    raw = f"{awb}:{action}:{p_hash}:{conversation_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_reattempt_date(date_str: str, now_ist: Optional[datetime] = None) -> bool:
    """TMS rule: today to 3 days ahead (IST), not Sunday."""
    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return False
    today = (now_ist or datetime.now(IST)).astimezone(IST).date()
    if target < today or target > today + timedelta(days=3):
        return False
    return target.weekday() != 6  # Sunday == 6


class TMSClient:
    """Resilient, rate-limited, idempotent client for the Dellivery TMS Sandbox API."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        rate_limit_rpm: int = 25,
        timeout_sec: float = 10.0,
        max_retries: int = 4,
        base_backoff: float = 0.5,
        max_backoff: float = 15.0,
        http_client: Optional[httpx.Client] = None,
        rate_limiter: Optional[RateLimiter] = None,
        sleeper: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[float, float], float] = random.uniform,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self._sleeper = sleeper
        self._jitter_fn = jitter_fn
        self._limiter = rate_limiter or RateLimiter(max_per_minute=rate_limit_rpm, sleeper=sleeper)
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=timeout_sec)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "TMSClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _headers(self, idempotency_key: Optional[str] = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _compute_backoff(self, attempt: int, retry_after: Optional[str] = None) -> float:
        if retry_after:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                pass
        exp = min(self.max_backoff, self.base_backoff * (2 ** attempt))
        jitter = self._jitter_fn(0.0, exp * 0.25)
        return exp + jitter

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        last_err: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            self._limiter.acquire()
            try:
                resp = self._client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._headers(idempotency_key),
                    timeout=self.timeout_sec,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = exc
                if attempt >= self.max_retries:
                    raise TMSError(f"TMS transport/timeout error after {attempt + 1} attempts: {exc}") from exc
                self._sleeper(self._compute_backoff(attempt))
                continue

            if resp.status_code in RETRYABLE_STATUS_CODES:
                last_err = TMSError(f"TMS HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
                if attempt >= self.max_retries:
                    raise last_err
                retry_after = resp.headers.get("Retry-After") if resp.status_code == 429 else None
                self._sleeper(self._compute_backoff(attempt, retry_after=retry_after))
                continue

            if resp.status_code >= 400:
                raise TMSError(f"TMS HTTP {resp.status_code}: {resp.text[:300]}", resp.status_code)

            if not resp.content:
                return {}
            return resp.json()

        raise TMSError(f"TMS request failed: {last_err}")

    # -------- Read APIs --------

    def list_ndrs(
        self,
        status: Optional[str] = "open",
        page: int = 1,
        per_page: int = 50,
        awb: Optional[str] = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if status:
            params["status"] = status
        if awb:
            params["awb"] = awb
        return self._request("GET", "/v1/ndr", params=params)

    def fetch_all_ndrs(
        self,
        status: Optional[str] = "open",
        per_page: int = 50,
        max_pages: int = 100,
    ) -> list[dict[str, Any]]:
        """Follows next_page until null or empty page."""
        items: list[dict[str, Any]] = []
        page: Optional[int] = 1
        seen_pages = 0

        while page is not None and seen_pages < max_pages:
            data = self.list_ndrs(status=status, page=page, per_page=per_page)
            page_items = (
                data.get("items")
                or data.get("data")
                or data.get("ndrs")
                or data.get("results")
                or []
            )
            items.extend(page_items)
            next_page = data.get("next_page")
            if next_page in (None, "", 0, False) or next_page == page:
                break
            page = int(next_page)
            seen_pages += 1

        return items

    def get_shipment(self, awb: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/shipments/{awb}")

    def check_pincode(self, pincode: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/pincodes/{pincode}")

    # -------- Idempotent Write APIs --------

    def _state_matches_action(self, shipment: dict[str, Any], action: str, payload: dict[str, Any]) -> bool:
        """Best-effort check to verify whether a lost-response write already landed on TMS."""
        timeline = shipment.get("timeline") or []
        status = str(shipment.get("status") or "").lower()

        if action == "reattempt":
            want_date = payload.get("date")
            want_slot = payload.get("slot")
            if "reattempt" in status:
                return True
            for ev in timeline:
                ev_str = json.dumps(ev, ensure_ascii=False).lower()
                if "reattempt" in ev_str and (not want_date or str(want_date) in ev_str):
                    if not want_slot or str(want_slot).lower() in ev_str:
                        return True
        elif action == "address":
            want_pin = str(payload.get("pincode") or "")
            addr = shipment.get("address") or {}
            if want_pin and str(addr.get("pincode") or "") == want_pin:
                if str(addr.get("line1") or "").strip().lower() == str(payload.get("line1") or "").strip().lower():
                    return True
            for ev in timeline:
                ev_str = json.dumps(ev, ensure_ascii=False).lower()
                if "address" in ev_str and want_pin and want_pin in ev_str:
                    return True
        elif action == "payment_mode":
            if str(shipment.get("payment_mode") or "").lower() == str(payload.get("mode") or "prepaid").lower():
                return True
        elif action == "rto":
            if "rto" in status:
                return True
        elif action == "opt_out":
            if "opt" in status or bool(shipment.get("opted_out")):
                return True
        return False

    def _log_event(
        self,
        db: Optional[Session],
        awb: str,
        conversation_id: str,
        event_type: str,
        payload: dict[str, Any],
        shipment_id: Optional[int] = None,
    ) -> None:
        if db is None:
            return
        db.add(
            TimelineEvent(
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                awb=awb,
                event_type=event_type,
                payload=payload,
            )
        )
        db.commit()

    def _idempotent_write(
        self,
        *,
        awb: str,
        action: str,
        path: str,
        payload: dict[str, Any],
        conversation_id: str,
        db: Optional[Session] = None,
        shipment_id: Optional[int] = None,
    ) -> dict[str, Any]:
        p_hash = canonical_payload_hash(payload)
        idem_key = build_idempotency_key(awb, action, payload, conversation_id)

        record: Optional[IdempotencyKey] = None
        if db is not None:
            record = db.query(IdempotencyKey).filter_by(idem_key=idem_key).first()
            if record and record.status == "succeeded":
                return record.response_body or {"status": "already_succeeded", "idempotency_key": idem_key}
            if record is None:
                record = IdempotencyKey(
                    idem_key=idem_key,
                    awb=awb,
                    conversation_id=conversation_id,
                    action=action,
                    payload_hash=p_hash,
                    payload=payload,
                    status="pending",
                )
                db.add(record)
                db.commit()

        self._log_event(
            db,
            awb,
            conversation_id,
            "tms_write_attempted",
            {"action": action, "idempotency_key": idem_key, "payload": payload},
            shipment_id=shipment_id,
        )

        # Two-phase send: if the first POST times out (lost response), check TMS state before retrying.
        max_write_attempts = 2
        last_exc: Optional[Exception] = None
        for write_try in range(max_write_attempts):
            try:
                result = self._request(
                    "POST",
                    path,
                    json_body=payload,
                    idempotency_key=idem_key,
                )
                if db is not None and record is not None:
                    record.status = "succeeded"
                    record.response_body = result if isinstance(result, dict) else {"result": result}
                    db.commit()
                self._log_event(
                    db,
                    awb,
                    conversation_id,
                    "tms_write_succeeded",
                    {"action": action, "idempotency_key": idem_key, "response": result},
                    shipment_id=shipment_id,
                )
                return result if isinstance(result, dict) else {"result": result}
            except TMSError as exc:
                last_exc = exc
                # Reconcile against TMS state before deciding to retry or give up.
                try:
                    shipment = self.get_shipment(awb)
                    if self._state_matches_action(shipment, action, payload):
                        reconciled = {
                            "status": "reconciled",
                            "idempotency_key": idem_key,
                            "action": action,
                            "shipment": shipment,
                        }
                        if db is not None and record is not None:
                            record.status = "succeeded"
                            record.response_body = reconciled
                            db.commit()
                        self._log_event(
                            db,
                            awb,
                            conversation_id,
                            "tms_write_succeeded",
                            {"action": action, "idempotency_key": idem_key, "reconciled": True},
                            shipment_id=shipment_id,
                        )
                        return reconciled
                except TMSError:
                    pass

                if write_try == max_write_attempts - 1:
                    break

        if db is not None and record is not None:
            record.status = "failed"
            db.commit()
        self._log_event(
            db,
            awb,
            conversation_id,
            "tms_write_failed",
            {"action": action, "idempotency_key": idem_key, "error": str(last_exc)},
            shipment_id=shipment_id,
        )
        raise TMSError(f"TMS write failed for {action} on {awb}: {last_exc}")

    def schedule_reattempt(
        self,
        awb: str,
        date: str,
        slot: str,
        note: str = "",
        *,
        conversation_id: str,
        db: Optional[Session] = None,
        shipment_id: Optional[int] = None,
    ) -> dict[str, Any]:
        slot_norm = slot.strip().lower()
        if slot_norm not in VALID_SLOTS:
            raise ValueError(f"Invalid slot '{slot}'. Expected one of {sorted(VALID_SLOTS)}.")
        payload = {"date": date, "slot": slot_norm, "note": note}
        return self._idempotent_write(
            awb=awb,
            action="reattempt",
            path=f"/v1/shipments/{awb}/reattempt",
            payload=payload,
            conversation_id=conversation_id,
            db=db,
            shipment_id=shipment_id,
        )

    def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        *,
        conversation_id: str,
        db: Optional[Session] = None,
        shipment_id: Optional[int] = None,
    ) -> dict[str, Any]:
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        return self._idempotent_write(
            awb=awb,
            action="address",
            path=f"/v1/shipments/{awb}/address",
            payload=payload,
            conversation_id=conversation_id,
            db=db,
            shipment_id=shipment_id,
        )

    def switch_to_prepaid(
        self,
        awb: str,
        *,
        conversation_id: str,
        db: Optional[Session] = None,
        shipment_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._idempotent_write(
            awb=awb,
            action="payment_mode",
            path=f"/v1/shipments/{awb}/payment-mode",
            payload={"mode": "prepaid"},
            conversation_id=conversation_id,
            db=db,
            shipment_id=shipment_id,
        )

    def confirm_rto(
        self,
        awb: str,
        reason: str,
        *,
        conversation_id: str,
        db: Optional[Session] = None,
        shipment_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._idempotent_write(
            awb=awb,
            action="rto",
            path=f"/v1/shipments/{awb}/rto",
            payload={"reason": reason},
            conversation_id=conversation_id,
            db=db,
            shipment_id=shipment_id,
        )

    def opt_out(
        self,
        awb: str,
        *,
        conversation_id: str,
        db: Optional[Session] = None,
        shipment_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._idempotent_write(
            awb=awb,
            action="opt_out",
            path=f"/v1/shipments/{awb}/opt-out",
            payload={},
            conversation_id=conversation_id,
            db=db,
            shipment_id=shipment_id,
        )
