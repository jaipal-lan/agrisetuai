# AgriSetuAI — build roadmap & status

Maps the PRD's phased plan (section 20) to what exists in this repo.

## Done — Phase 1 core + slices of 2/3/4 (backend)

The auditable managed-marketplace spine, with a passing end-to-end smoke test
(`backend/smoke_test.py`, 49 checks):

- **Auth & RBAC** — phone OTP (dev-mode master code), signed stateless tokens,
  11 roles (`app/core/rbac.py`), role-gated endpoints.
- **Reference data** — states/districts/mandals (AP + Telangana), commodity /
  variety / grade-spec catalog, Telugu labels. Seeded by `app/seed.py`.
- **Listings** — farmer create/publish/pause/withdraw, inventory
  (total/reserved/sold/available), organic-claim evidence gate, public search
  with PII-safe serialization.
- **Negotiation** — offer → counter → accept with **immutable offer versions**;
  only the non-proposer can accept/counter; expiry; accept creates a provisional
  order and reserves stock (no overselling).
- **Order state machine** — all PRD section-5 states, validated transitions,
  append-only `OrderStatusEvent` history.
- **Inspection** — mandal-manager assigns an agent; agent submits checklist +
  weighing + evidence + decision (pass/hold/fail); offline-draft idempotency;
  a pass auto-advances to buyer approval.
- **Pricing engine** — versioned rules, admin draft → **simulate** → publish;
  server-computed itemised quote; a confirmed order snapshots its rule version
  so republishing never reprices it.
- **Payments (mock) + ledger** — idempotent capture posts a balanced
  **double-entry ledger**; the ledger (not `Order.status`) is the money source of
  truth; `/admin/ledger/accounts` proves it balances.
- **Packing / shipment / delivery / settlement** — lot + QR package, shipment
  milestones, buyer acceptance → seller payout ledger posting + `Payout` record.
- **Audit log** — sensitive actions recorded append-only.

## Next (not yet built)

Ordered by dependency and PRD risk-gating.

### Phase A — frontend surfaces
- [x] Next.js PWA: Telugu/English toggle, OTP login, buyer browse + offer,
      farmer listing management, RFQ requests, order timeline, admin pricing/KPIs.
- [x] Field-agent PWA view (`web/pages/agent.js`): assigned-job list, inspection
      capture, and an **offline draft queue** (localStorage) that flushes on
      reconnect. The backend dedupes on `client_draft_id`, so re-sync never
      duplicates an inspection. Job list is cached for offline viewing.

### Phase B — harden the core
- [x] Real migrations (Alembic) instead of `create_all`. Baseline revision
      `0be45af65a74` creates all 30 tables; app runs `alembic upgrade head` on
      startup behind `AUTO_MIGRATE`. `psycopg` driver installed for PostgreSQL;
      `render_as_batch` on for SQLite ALTERs. Mandal lat/long geo columns added
      (`73d2bb5c72e5`) as plain decimals — no PostGIS dependency; add PostGIS
      spatial indexes only if proximity queries at scale need them.
- [x] RFQ-initiated negotiation (seller offers into a buyer RFQ). Buyer posts an
      RFQ; sellers browse open RFQs and offer in; accept marks the RFQ matched and
      creates a listing-less order that still prices/packs (commodity + mandal are
      snapshotted into accepted_terms).
- [x] Partial-quantity acceptance (inspection `pass_with_adjustment` proposes a
      new quantity; buyer confirms the accepted qty, reserved stock is adjusted,
      original is preserved) + partial refund. Proportional refund splits the
      original quote legs and absorbs sub-paisa rounding into the largest leg so
      the ledger stays balanced to the paisa.
- [x] Dispute workflow + support tickets; refund ledger paths.
- [x] Media uploads (object storage, signed URLs, type/size + malware scan).
      Cloudinary object storage (permanent CDN URLs) with signed authenticated
      URLs for private KYC/ID docs (+ local `/media/secure` signed-token route);
      type allowlist, per-type size caps, always-on magic-byte sniff, and an
      optional clamd (CLAMAV_HOST) malware scan on every upload.
- [x] Rate limiting on OTP; session revocation (token_version). Rule-based fraud/risk
      flags for staff (`services/fraud.py`, `GET /admin/risk-flags`, admin "Risk & fraud"
      panel): self-dealing, unverified high-value listings, price outliers, dispute abuse.

### Phase C — payments for real
- [ ] Marketplace-capable provider (split settlement, seller payouts, webhooks).
      **Launch gate:** legal + provider review before holding any customer funds.
      (Razorpay scaffolding — signed intents, payout records — is in place; what
      remains is the legal/escrow clearance to hold real funds, not code.)
- [x] Signed webhook verification + reconciliation jobs + exception queue.
      Webhook confirmations are HMAC-SHA256 signature-verified and fail-closed in
      production (`payments.verify_webhook`, `POST /payments/webhook`). Payment &
      settlement reconciliation (`app/services/reconcile.py`) cross-checks
      Payments and Payouts against the ledger — the financial source of truth —
      and records anything that doesn't tie out (unbalanced txn, paid order with
      no payment, payment/payout without ledger, orphan payment/payout, negative
      clearing) into a staff-reviewed exception queue (`recon_exceptions`,
      migration `a1c3e5b7d9f2`). Read-only over money, so it is safe against the
      current mock and is the net to have before a real provider is switched on.
      Runs nightly (scheduler) + on demand (`POST /admin/payments/reconcile`);
      `GET /admin/payments/exceptions` + resolve, surfaced in the admin
      "Payment reconciliation" panel. Each run is idempotent (dedupe + auto-clear
      + reopen-on-recurrence). Smoke +10.

### Phase D — logistics & ops
- [x] Configurable distance source + serviceability (`app/services/distance.py`,
      `/logistics/*`). Default `haversine` provider computes `route_km` from mandal
      centroids × `road_distance_factor`; confirm-quote resolves distance
      server-side (origin = produce mandal, destination = buyer mandal) unless an
      explicit override is passed. The quote records `route_km_source`. A real
      maps/routing provider (OSRM / Google / Mapbox) is wired behind
      `route_km_between`, gated on `distance_provider` + its credential: it returns
      actual road distance and fails back to haversine → default on any error, so
      pricing/order code is untouched. Successful lookups are cached per mandal pair.
- [x] Carrier auto-assignment (`services/dispatch.py`: eligibility + rating/load
      ranking; `POST /orders/{id}/auto-assign-courier`, `/logistics/carriers/suggest`),
      plus manual assign and milestone tracking (shipment events, no false GPS promises).
- [x] Logistics control tower (`/logistics/control-tower` + `/control-tower` page:
      pipeline, awaiting-courier w/ suggestions, in-transit GPS freshness, exceptions,
      carrier load). Mandal/role dashboards + charts shipped; agent performance in admin.

### Phase E — AI advisory (controlled, parallel)
- [x] Crop triage returning **likelihoods with uncertainty**, not diagnosis.
      `app/services/crop_triage.py` + `GET /media/triage`: dependency-free
      exact-duplicate detection (reused-photo signal) runs always; a **Claude
      multimodal vision model** maps the photo to conservative likelihoods +
      uncertainty + a caution note, gated on `vision_provider="claude"` +
      `vision_api_key` (model `vision_model`, default `claude-haiku-5-5`). The
      prompt is constrained to indicative signals only — never a definitive
      diagnosis, never pesticide/dose advice — and the call fails open (no
      likelihoods on any error, triage never breaks). Enable by setting the two
      env vars in config; no UI yet (endpoint ready for a sell-flow surface).
- [x] Reviewed knowledge base (crop/region/season/source-date) + agronomist
      escalation. **No model-invented pesticide doses** — label-sourced only.
- [x] Weather/calendar, market prices, scheme cards (with source + last-checked).

### Launch gates (PRD section 18 — require professional review)
Food-business licensing (FSSAI), packaged-goods labelling, pesticide advisory,
organic claims, APMC/e-NAM market-access rules, payment/escrow structure,
consumer-protection terms, privacy/data-protection. None of these are code tasks.

## Gap closures (2026-11-25)

Five product/compliance gaps found in a flow review, now closed (smoke 545):
- **Stuck reservations** — scheduler sweeps auto-cancel unpaid orders (releasing
  reserved stock), and expire stale listings/RFQs/offers
  (`order_payment_timeout_hours`, `listing_stale_days`, `rfq_stale_days`).
- **DPDP Act** — self-service `GET /auth/me/export` (data portability) and
  `POST /auth/me/delete` (erasure: anonymise PII, revoke sessions, keep financial
  rows). Profile UI + te/en/hi.
- **Reverse logistics** — a defect on a dry staple opens a `ReturnRequest`; the
  refund is blocked until the goods are received/waived (perishables are
  refund-only). `app/services/returns.py`, `app/api/returns.py`, transport UI.
- **GST** — invoice carries HSN/SAC + CGST/SGST/IGST split by place of supply;
  **gated** TCS (§52) + TDS (§194-O) withholding at settlement (off by default —
  confirm with a CA before enabling; see the Tax-Compliance-Blueprint).
- **Trust** — review moderation (hide excludes from aggregates) + seller
  reliability metric + buyer refund visibility on the order page.

Still a deliberate non-goal: a multi-item cart — each inspected lot is its own
order, so a cart would fight the inspection/settlement model. Web-push for the PWA
is now wired (gated on VAPID keys: service worker + /push/* + per-user opt-in),
alongside the existing off-app channels (gated WhatsApp, gated SMTP email).

## Known simplifications in the current build
- Payment provider is a mock with the same idempotent, ledger-backed shape as a
  real one, to keep the swap isolated.
- Transport distance (`route_km`) defaults to a haversine estimate (mandal
  centroids × `road_distance_factor`) for the pilot. A real maps/routing provider
  (OSRM / Google / Mapbox) is wired behind `route_km_between`, gated on
  `distance_provider` + its credential, and fails open to haversine — so turning
  it on is config, not code.
- Row locks (`with_for_update`) are no-ops on SQLite; real on Postgres.
