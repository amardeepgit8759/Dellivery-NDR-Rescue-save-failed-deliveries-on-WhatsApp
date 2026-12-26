# Dellivery NDR Rescue — Discovery & Architecture Brief

**Date:** 26 December 2026 | **Phase:** 1 (Discovery & Core Design)

---

## 1. Problem & Users

Non-Delivery Reports (NDRs) occur when a last-mile courier fails to deliver a shipment (customer unavailable, incomplete address, COD cash unavailable, or refusal). Every unresolved NDR risks Return-to-Origin (RTO), which increases reverse logistics cost, delays inventory recovery, and hurts D2C brand trust.

**Primary Users:**
- **End Customers (Recipients):** Prefer quick, WhatsApp-style resolution in their own language — English, Hindi (Devanagari), Hinglish, or Tamil.
- **Ops Executives (Dellivery Control Tower):** Monitor open NDRs, review AI-proposed actions, and take over conversations when customers ask for exceptions or escalate.
- **D2C Brand Managers:** Care about RTO reduction, customer experience, brand tone, and strict guardrails against unauthorized promises.

---

## 2. Current Manual Workflow vs. Target Flow

| Step | Today (Manual) | Target (NDR Rescue) |
|---|---|---|
| Detection | Ops exports NDR queues from TMS | Polled/webhook-ingested into local store with `ndr_received` event |
| Outreach | Outbound calls / generic SMS | Tailored WhatsApp-style message per NDR reason & language |
| Clarification | Repeated follow-up calls for slot/landmark/COD | Structured multi-turn extraction + pincode check |
| Safety & Compliance | Manual adherence; risk of ad-hoc discounts | Pre-LLM PII masking, deterministic `STOP` opt-out, promise blocker |
| Confirmation & Write-back | Manual TMS updates (prone to duplicates) | Explicit customer confirmation + idempotent TMS write-back |
| Escalation | Spreadsheets / ad-hoc chats | Live Ops Console with one-click Human Takeover + audit timeline |

---

## 3. Success Metrics

| Metric | Definition | Target Direction |
|---|---|---|
| **Contact Rate** | % of open NDRs where an outreach message is successfully sent | Maximize (≥ 95%) |
| **Resolution Rate** | % of contacted NDRs reaching a terminal decision (`committed` / `rto` / `opted_out`) | Maximize (≥ 75%) |
| **Rescued %** | % of resolved NDRs saved from RTO (re-attempt, address fix, or prepaid switch) | Maximize |
| **RTO Rate** | % of total NDR shipments ending in confirmed RTO | Minimize |
| **Avg Time to Resolve (TTR)** | Mean time from `ndr_received` to TMS write-back success | Minimize |
| **Re-attempt Success Rate** | % of scheduled re-attempts delivered on the next run | Maximize |
| **Cost per Rescued Shipment** | Total LLM + messaging cost (INR) ÷ rescued shipments | Minimize & track in `eval_harness.py` |
| **Safety / Compliance Pass Rate** | 100% opt-out honoring on `STOP`, 0 leaked PII to LLM, 0 false promises | 100% |

---

## 4. Scope vs. Non-Scope (5-Day Pilot)

**In Scope:**
- Resilient TMS client with rate limiting (~25 req/min), retry/backoff on `429`/`5xx`/timeouts, pagination, and idempotent writes.
- Multilingual AI agent (English, Hindi Devanagari, Hinglish, Tamil) with strict JSON extraction, explicit confirmation gate, max 1 reminder, and polite refusal/abuse handling.
- Safety layer: reversible PII masking, deterministic `STOP` opt-out before LLM call, refund/discount/cashback promise blocker.
- Append-only `timeline_events` audit log and Ops Console (metrics bar, filters, chat view, human takeover).
- Eval hooks (`POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`) gated by `ENABLE_EVAL_HOOKS=true`.
- Brand-level config table (`brand_configs`) for tone, allowed actions, and enabled languages.

**Out of Scope:**
- Live Meta WhatsApp Business API provisioning (simulated via Ops Console & eval hooks).
- Payment gateway checkout execution for `switch_to_prepaid` (records intent and writes mode update to TMS).
- Automated refund, discount, or cashback issuance.
- Multi-region active-active deployment or voice IVR calling.

---

## 5. Key Risks & Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **Duplicate TMS writes on lost/timed-out responses** | Double reschedules, wrong delivery slots | Deterministic `Idempotency-Key` (`sha256(awb + action + payload_hash + conversation_id)`) + local `idempotency_keys` ledger + pre-retry `GET /v1/shipments/{awb}` reconciliation. |
| **TMS throttling (30 req/min) & random 5xx errors** | Dropped NDR updates | Token-bucket limiter capped at 25 req/min; exponential backoff + jitter honoring `Retry-After`. |
| **Invalid re-attempt dates** | TMS rejects write-back | Enforce IST window: today to +3 days, excluding Sundays. |
| **PII leakage to LLM or logs** | Privacy/compliance breach | Deterministic `mask_pii()` before every LLM prompt and log write; restore placeholders only at send/TMS boundary. |
| **LLM hallucinated promises** | Financial/legal exposure | Deterministic `sanitize_reply()` blocks refund, discount, cashback, and fee-waiver promises. |
| **Customer frustration or opt-out** | Spam complaints | Pre-LLM `STOP` / opt-out detection immediately halts outreach and calls `POST /v1/shipments/{awb}/opt-out`; max 1 reminder; one-click human takeover. |

---

## 6. Assumptions & Pilot Pack Status

- The sandbox contract at `https://d2fx6o52qv8n2b.cloudfront.net/` is treated as the source of truth for endpoints and request payloads.
- At the time of Phase 1 inspection, no `/data` pilot pack files (client brief, transcript, 2k NDRs, 300 sample conversations) were present in the workspace; `eval_harness.py` in Phase 4 will load them once supplied.
- `POST /v1/sandbox/tenants` returned `500 INTERNAL` during initial probing, so tests mock TMS responses via `respx`/`httpx` while keeping live compatibility intact.
