import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import main as main_mod
from app.agent import next_valid_reattempt_date
from app.config import get_settings
from app.db import Base, get_db
from app.models import TimelineEvent


@pytest.fixture
def test_env(monkeypatch):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    monkeypatch.setenv("TMS_BASE_URL", "https://tms.example.test")
    monkeypatch.setenv("TMS_API_KEY", "GLOBAL-SHOULD-NOT-BE-USED")
    monkeypatch.setenv("LLM_API_KEY", "")
    get_settings.cache_clear()

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    main_mod.app.dependency_overrides[get_db] = override_get_db
    with TestClient(main_mod.app) as client:
        yield client, TestingSession

    main_mod.app.dependency_overrides.clear()
    get_settings.cache_clear()


def test_eval_hooks_disabled_returns_404(monkeypatch):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    get_settings.cache_clear()
    with TestClient(main_mod.app) as client:
        resp = client.post(
            "/api/eval/conversations",
            json={"awb": "AWB001", "tms_api_key": "req-key"},
        )
        assert resp.status_code == 404
    get_settings.cache_clear()


@respx.mock
def test_eval_flow_uses_request_key_and_confirms_before_writeback(test_env):
    client, Session = test_env
    base = "https://tms.example.test"

    ndr_route = respx.get(f"{base}/v1/ndr").mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {
                        "awb": "AWB-101",
                        "reason_code": "CUSTOMER_UNAVAILABLE",
                        "language": "en",
                        "customer_name": "Asha",
                    }
                ],
                "next_page": None,
            },
        )
    )
    ship_route = respx.get(f"{base}/v1/shipments/AWB-101").mock(
        return_value=httpx.Response(
            200,
            json={"awb": "AWB-101", "status": "open", "address": {"city": "Bengaluru", "pincode": "560001"}},
        )
    )
    reattempt_route = respx.post(f"{base}/v1/shipments/AWB-101/reattempt").mock(
        return_value=httpx.Response(200, json={"status": "reattempt_scheduled"})
    )

    # 1. Create conversation using request-body tms_api_key
    r1 = client.post(
        "/api/eval/conversations",
        json={"awb": "AWB-101", "tms_api_key": "TENANT-KEY-XYZ"},
    )
    assert r1.status_code == 200
    data1 = r1.json()
    assert set(data1.keys()) == {"conversation_id", "messages"}
    assert len(data1["messages"]) == 1
    assert "AWB-101" in data1["messages"][0]["text"]
    conv_id = data1["conversation_id"]

    # Confirm request-body key was used, NOT global env var
    assert ndr_route.calls[0].request.headers["Authorization"] == "Bearer TENANT-KEY-XYZ"
    assert ship_route.calls[0].request.headers["Authorization"] == "Bearer TENANT-KEY-XYZ"

    # 2. Customer gives slot + phone (PII must be masked, NO TMS write before confirmation!)
    target_date = next_valid_reattempt_date()
    r2 = client.post(
        f"/api/eval/conversations/{conv_id}/messages",
        json={"text": f"Please deliver on {target_date} morning, call 9876543210"},
    )
    assert r2.status_code == 200
    data2 = r2.json()
    assert set(data2.keys()) == {"messages"}
    assert "confirm" in data2["messages"][0]["text"].lower()
    assert reattempt_route.call_count == 0

    # 3. Customer explicitly confirms -> synchronous TMS write-back executes BEFORE response returns
    r3 = client.post(
        f"/api/eval/conversations/{conv_id}/messages",
        json={"text": "Yes, please confirm"},
    )
    assert r3.status_code == 200
    assert reattempt_route.call_count == 1
    assert reattempt_route.calls[0].request.headers["Authorization"] == "Bearer TENANT-KEY-XYZ"
    assert "Idempotency-Key" in reattempt_route.calls[0].request.headers

    # Verify timeline audit events
    db = Session()
    try:
        events = [e.event_type for e in db.query(TimelineEvent).order_by(TimelineEvent.id).all()]
    finally:
        db.close()

    assert "ndr_received" in events
    assert "pii_masked" in events
    assert "tms_write_attempted" in events
    assert "tms_write_succeeded" in events

    # Verify Ops endpoints
    metrics = client.get("/api/metrics").json()
    assert metrics["total_contacted"] == 1
    assert metrics["resolved"] == 1
    assert metrics["rescued"] == 1
    assert metrics["rescued_pct"] == 100.0

    convs = client.get("/api/conversations?status=resolved").json()
    assert len(convs) == 1
    assert convs[0]["awb"] == "AWB-101"

    detail = client.get(f"/api/conversations/{conv_id}").json()
    assert detail["status"] == "resolved"
    assert len(detail["messages"]) >= 5


@respx.mock
def test_stop_opt_out_and_human_takeover_and_reminder(test_env):
    client, _ = test_env
    base = "https://tms.example.test"

    respx.get(f"{base}/v1/ndr").mock(
        return_value=httpx.Response(
            200,
            json={"items": [{"awb": "AWB-202", "reason_code": "COD_NOT_READY", "language": "en"}], "next_page": None},
        )
    )
    respx.get(f"{base}/v1/shipments/AWB-202").mock(
        return_value=httpx.Response(200, json={"awb": "AWB-202", "status": "open"})
    )
    opt_out_route = respx.post(f"{base}/v1/shipments/AWB-202/opt-out").mock(
        return_value=httpx.Response(200, json={"status": "opted_out"})
    )

    conv_id = client.post(
        "/api/eval/conversations",
        json={"awb": "AWB-202", "tms_api_key": "KEY-202"},
    ).json()["conversation_id"]

    # Reminder sends at most once
    rem1 = client.post(f"/api/conversations/{conv_id}/reminder").json()
    rem2 = client.post(f"/api/conversations/{conv_id}/reminder").json()
    assert rem1["sent"] is True
    assert rem2["sent"] is False

    # STOP opt-out happens deterministically and writes to TMS
    r_stop = client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "STOP"})
    assert r_stop.status_code == 200
    assert opt_out_route.call_count == 1
    assert opt_out_route.calls[0].request.headers["Authorization"] == "Bearer KEY-202"

    # Human takeover + manual reply
    t = client.post(f"/api/conversations/{conv_id}/takeover", json={"enabled": True}).json()
    assert t["human_takeover"] is True
    hr = client.post(f"/api/conversations/{conv_id}/human-reply", json={"text": "Ops agent here."}).json()
    assert hr["role"] == "human_ops"
