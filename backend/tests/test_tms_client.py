from datetime import datetime, timedelta
import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import IdempotencyKey, TimelineEvent
from app.tms_client import (
    IST,
    RateLimiter,
    TMSClient,
    build_idempotency_key,
    validate_reattempt_date,
)

BASE_URL = "https://tms.example.test"


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _make_client(sleeps: list[float] | None = None, max_retries: int = 3) -> TMSClient:
    sleep_fn = sleeps.append if sleeps is not None else (lambda _: None)
    return TMSClient(
        base_url=BASE_URL,
        api_key="test-key",
        rate_limit_rpm=25,
        timeout_sec=2.0,
        max_retries=max_retries,
        base_backoff=0.1,
        max_backoff=2.0,
        rate_limiter=RateLimiter(max_per_minute=10_000, sleeper=lambda _: None),
        sleeper=sleep_fn,
        jitter_fn=lambda a, b: 0.0,
    )


def test_rate_limiter_enforces_25_rpm_spacing():
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        return now[0]

    def sleeper(dt: float) -> None:
        sleeps.append(round(dt, 4))
        now[0] += dt

    limiter = RateLimiter(max_per_minute=25, clock=clock, sleeper=sleeper)
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()

    assert sleeps == [2.4, 2.4]


@respx.mock
def test_429_respects_retry_after_header():
    sleeps: list[float] = []
    route = respx.get(f"{BASE_URL}/v1/shipments/AWB123").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "3"}, json={"error": "rate_limited"}),
            httpx.Response(200, json={"awb": "AWB123", "status": "open"}),
        ]
    )

    with _make_client(sleeps=sleeps) as client:
        data = client.get_shipment("AWB123")

    assert data["awb"] == "AWB123"
    assert route.call_count == 2
    assert sleeps == [3.0]


@respx.mock
def test_random_500_retries_with_exponential_backoff():
    sleeps: list[float] = []
    route = respx.get(f"{BASE_URL}/v1/shipments/AWB500").mock(
        side_effect=[
            httpx.Response(500, text="boom 1"),
            httpx.Response(503, text="boom 2"),
            httpx.Response(200, json={"awb": "AWB500", "status": "open"}),
        ]
    )

    with _make_client(sleeps=sleeps) as client:
        data = client.get_shipment("AWB500")

    assert data["awb"] == "AWB500"
    assert route.call_count == 3
    assert sleeps == [0.1, 0.2]


@respx.mock
def test_fetch_all_ndrs_paginates_until_next_page_null():
    respx.get(f"{BASE_URL}/v1/ndr", params={"status": "open", "page": "1", "per_page": "2"}).mock(
        return_value=httpx.Response(
            200,
            json={"items": [{"awb": "A1"}, {"awb": "A2"}], "next_page": 2},
        )
    )
    respx.get(f"{BASE_URL}/v1/ndr", params={"status": "open", "page": "2", "per_page": "2"}).mock(
        return_value=httpx.Response(
            200,
            json={"items": [{"awb": "A3"}], "next_page": None},
        )
    )

    with _make_client() as client:
        rows = client.fetch_all_ndrs(status="open", per_page=2)

    assert [r["awb"] for r in rows] == ["A1", "A2", "A3"]


@respx.mock
def test_lost_response_write_reconciles_without_double_reschedule(db_session):
    post_route = respx.post(f"{BASE_URL}/v1/shipments/AWB777/reattempt").mock(
        side_effect=httpx.ReadTimeout("response dropped after server commit")
    )
    get_route = respx.get(f"{BASE_URL}/v1/shipments/AWB777").mock(
        return_value=httpx.Response(
            200,
            json={
                "awb": "AWB777",
                "status": "reattempt_scheduled",
                "timeline": [{"event": "reattempt_scheduled", "date": "2026-12-28", "slot": "morning"}],
            },
        )
    )

    with _make_client(max_retries=0) as client:
        res = client.schedule_reattempt(
            "AWB777",
            date="2026-12-28",
            slot="morning",
            note="Customer requested morning",
            conversation_id="conv-1",
            db=db_session,
        )
        # Second call with same args must hit local idempotency ledger and NOT call TMS again.
        res2 = client.schedule_reattempt(
            "AWB777",
            date="2026-12-28",
            slot="morning",
            note="Customer requested morning",
            conversation_id="conv-1",
            db=db_session,
        )

    expected_key = build_idempotency_key(
        "AWB777",
        "reattempt",
        {"date": "2026-12-28", "slot": "morning", "note": "Customer requested morning"},
        "conv-1",
    )

    assert res["status"] == "reconciled"
    assert res["idempotency_key"] == expected_key
    assert res2 == res
    assert post_route.call_count == 1
    assert post_route.calls[0].request.headers["Idempotency-Key"] == expected_key
    assert get_route.call_count == 1

    ledger = db_session.query(IdempotencyKey).filter_by(idem_key=expected_key).one()
    assert ledger.status == "succeeded"

    events = [e.event_type for e in db_session.query(TimelineEvent).order_by(TimelineEvent.id).all()]
    assert events == ["tms_write_attempted", "tms_write_succeeded"]


def test_validate_reattempt_date_rules():
    # Saturday, 26 Dec 2026 IST -> +1 is Sunday (invalid), +2 is Monday (valid), +4 is out of window
    sat = datetime(2026, 12, 26, 14, 0, tzinfo=IST)
    assert validate_reattempt_date("2026-12-26", now_ist=sat) is True
    assert validate_reattempt_date("2026-12-27", now_ist=sat) is False  # Sunday
    assert validate_reattempt_date("2026-12-28", now_ist=sat) is True
    assert validate_reattempt_date("2026-12-29", now_ist=sat) is True
    assert validate_reattempt_date("2026-12-30", now_ist=sat) is False  # +4 days
    assert validate_reattempt_date((sat - timedelta(days=1)).strftime("%Y-%m-%d"), now_ist=sat) is False
