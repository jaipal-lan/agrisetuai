"""Manual end-to-end walkthrough of the KissanSetu/AgriSetuAI lifecycle.

Drives the REAL API (FastAPI TestClient, full stack: routing + auth + DB + ledger)
across every stage and role, in order, with no step skipped:

  selling -> booking -> inspection(agents) -> packing -> transport+tracking
  -> delivery/acceptance/settlement -> admin monitoring -> leadership views.

Run from backend/ with the venv python.
"""
import os
import sys
import tempfile

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["DEV_MODE"] = "true"
os.environ["AUTH_SECRET"] = "e2e-secret"
os.environ["PRICES_PROVIDER"] = "sample"
os.environ["DATA_GOV_IN_API_KEY"] = ""
os.environ["SCHEDULER_INTERVAL_SECONDS"] = "0"
os.environ["CRON_TOKEN"] = ""
os.environ["MEDIA_DIR"] = tempfile.mkdtemp(prefix="agri-e2e-media-")

sys.path.insert(0, os.getcwd())

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import main as seed_main  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

G, R, Y, X = "\033[92m", "\033[91m", "\033[93m", "\033[0m"
n_pass = n_fail = 0
fails = []


def step(label, cond, extra=""):
    global n_pass, n_fail
    ok = bool(cond)
    tag = f"{G}PASS{X}" if ok else f"{R}FAIL{X}"
    print(f"   [{tag}] {label}" + (f"  {Y}{extra}{X}" if extra else ""))
    if ok:
        n_pass += 1
    else:
        n_fail += 1
        fails.append(label)
    return ok


def hdr(t):
    return {"Authorization": f"Bearer {t}"}


def login(c, phone):
    code = c.post("/api/auth/otp/request", json={"phone": phone}).json().get("dev_code", "123456")
    return c.post("/api/auth/otp/verify", json={"phone": phone, "code": code}).json()["token"]


def head(t):
    print(f"\n{'='*66}\n  {t}\n{'='*66}")


def main():
    seed_main()
    c = TestClient(app)

    # --- Accounts for every role in the chain ---
    farmer = login(c, "919000000003")      # Ravi (farmer)         -> selling
    buyer = login(c, "919000000004")       # Lakshmi Traders       -> booking
    agent = login(c, "919000000002")       # Field Agent           -> inspection/packing
    leader = login(c, "919000000001")      # Field Leader (mandal) -> leadership
    manager = login(c, "919000000006")     # Field Manager (dist)  -> leadership
    transport = login(c, "919000000005")   # Transport Co          -> delivery
    superadmin = login(c, "919999999998")  # Platform Admin        -> monitoring
    agent_id = c.get("/api/auth/me", headers=hdr(agent)).json()["id"]
    step("all role accounts authenticate (farmer/buyer/agent/leader/manager/transport/superadmin)",
         all([farmer, buyer, agent, leader, manager, transport, superadmin]))

    # ================= 1. SELLING (farmer) =================
    head("1. SELLING — farmer lists produce and publishes it")
    commodities = c.get("/api/catalog/commodities").json()
    paddy = next(x for x in commodities if x["category"] == "paddy")
    grade_id = c.get(f"/api/catalog/commodities/{paddy['id']}/grades").json()[0]["id"]
    mandals = c.get("/api/locations/mandals", params={"district_id": 1}).json()
    mandal_id = mandals[0]["id"]
    r = c.post("/api/listings", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id,
        "total_qty": 1000, "min_order_qty": 100, "asking_price": 25.0,
        "mandal_id": mandal_id, "harvest_year": 2026, "quality_grade": "A", "defect_pct": 2.0})
    listing = r.json()
    step("farmer creates a listing", r.status_code == 201, f"listing #{listing.get('id')}")
    step("listing starts as draft", listing["status"] == "draft")
    step("full inventory available (1000 kg, nothing reserved)", listing["total_qty"] == "1000.000")
    # Publishing is gated on at least 3 sample images (quality gate).
    noimg = c.post(f"/api/listings/{listing['id']}/publish", headers=hdr(farmer))
    step("publish blocked until sample images are added (quality gate)", noimg.status_code == 400)
    for n in range(1, 4):
        c.post(f"/api/listings/{listing['id']}/media", headers=hdr(farmer),
               json={"object_key": f"sample/e2e-paddy-{n}.svg", "media_type": "image"})
    pub = c.post(f"/api/listings/{listing['id']}/publish", headers=hdr(farmer))
    step("farmer publishes the listing -> open", pub.status_code == 200 and pub.json()["status"] == "open")
    step("published listing is now publicly discoverable (open)",
         c.get(f"/api/listings/{listing['id']}").json()["status"] == "open"
         and any(p["commodity_id"] == paddy["id"] for p in c.get("/api/listings/products").json()))

    # ================= 2. BOOKING (buyer) =================
    head("2. BOOKING — buyer negotiates, order is created, quoted and paid")
    o = c.post("/api/offers", headers=hdr(buyer),
               json={"listing_id": listing["id"], "price_per_unit": 22.0, "quantity": 500}).json()
    step("buyer opens an offer (awaits seller)", o["awaiting_role"] == "seller", f"offer #{o['id']}")
    cc = c.post(f"/api/offers/{o['id']}/counter", headers=hdr(farmer),
                json={"price_per_unit": 24.0, "quantity": 500})
    step("farmer counters (v2, awaits buyer)",
         len(cc.json()["versions"]) == 2 and cc.json()["awaiting_role"] == "buyer")
    acc = c.post(f"/api/offers/{o['id']}/accept", headers=hdr(buyer)).json()
    order = acc["order"]
    oid = order["id"]
    step("buyer accepts -> provisional order", order["status"] == "provisional_agreement", f"order #{oid}")
    step("accepted price snapshotted at 24.00", order["accepted_terms"]["price_per_unit"] == "24.00")
    rel = c.get(f"/api/listings/{listing['id']}").json()
    step("500 kg reserved on the listing, 500 still available",
         rel["reserved_qty"] == "500.000" and rel["available_qty"] == "500.000")

    # ================= 3. INSPECTION (field manager assigns -> field agent) =================
    head("3. AGENTS — leadership assigns inspection; field agent inspects on-site")
    # Inspection assignment is a mandal field-leader / superadmin function (RBAC).
    denied = c.post(f"/api/orders/{oid}/assign-inspection", headers=hdr(manager), json={"agent_id": agent_id})
    step("district manager is NOT allowed to assign inspection (mandal-leader role)", denied.status_code == 403)
    asg = c.post(f"/api/orders/{oid}/assign-inspection", headers=hdr(leader), json={"agent_id": agent_id})
    step("field leader assigns the inspection to an agent", asg.json()["status"] == "inspection_assigned")
    jobs = c.get("/api/agent/jobs", headers=hdr(agent)).json()
    step("field agent sees the assigned job in their queue",
         any(j["order_id"] == oid for j in jobs))
    insp = c.post(f"/api/agent/orders/{oid}/inspection", headers=hdr(agent), json={
        "client_draft_id": "e2e-insp-1", "gross_weight": 505, "tare_weight": 5,
        "scale_ref": "SCALE-1", "outcome": "pass",
        "checklist": {"foreign_matter": "low", "moisture_pct": 12},
        "evidence": ["priv:kyc/insp.jpg"]})
    step("agent submits a PASS inspection -> buyer approval pending",
         insp.json()["order_status"] == "buyer_approval_pending")
    dup = c.post(f"/api/agent/orders/{oid}/inspection", headers=hdr(agent), json={
        "client_draft_id": "e2e-insp-1", "gross_weight": 505, "tare_weight": 5, "outcome": "pass"})
    step("offline-draft idempotency: re-sync is deduped", dup.json().get("duplicate") is True)

    # ================= 4. APPROVAL -> QUOTE -> PAYMENT =================
    head("4. APPROVAL, QUOTE & PAYMENT — buyer approves, quote locks, buyer pays")
    ap = c.post(f"/api/orders/{oid}/buyer-approve", headers=hdr(buyer))
    step("buyer approves the inspected lot -> confirmed", ap.json()["status"] == "confirmed")
    qz = c.post(f"/api/orders/{oid}/confirm-quote", headers=hdr(buyer), json={"route_km": 40}).json()
    step("quote locks -> payment_pending", qz["status"] == "payment_pending")
    q = qz["quote"]
    step("itemised quote computed (product/transport/GST/total)",
         all(k in q for k in ("product_value", "transport_charge", "tax", "buyer_total")),
         f"buyer_total ₹{q.get('buyer_total')}")
    pay = c.post(f"/api/orders/{oid}/pay", headers={**hdr(buyer), "Idempotency-Key": "e2e-pay-1"})
    step("payment captured -> paid", pay.json()["status"] == "paid")
    replay = c.post(f"/api/orders/{oid}/pay", headers={**hdr(buyer), "Idempotency-Key": "e2e-pay-1"})
    step("duplicate payment is idempotent (still paid)", replay.json()["status"] == "paid")
    led = c.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    step("double-entry ledger balanced after payment", led["balanced"] is True)

    # ================= 5. PACKING (agent) =================
    head("5. PACKING — agent seals the lot; certificate issued")
    pk = c.post(f"/api/orders/{oid}/packing-complete", headers=hdr(agent),
                json={"packing_video": "sample/pack.mp4"}).json()
    step("packing complete -> ready_for_pickup", pk["order"]["status"] == "ready_for_pickup")
    step("lot id issued", str(pk.get("lot_id", "")).startswith("LOT-"), pk.get("lot_id"))
    cert = c.get(f"/api/orders/{oid}/certificate", headers=hdr(buyer)).json()
    step("verified lot certificate issued with measured net weight",
         str(cert.get("certificate_id", "")).startswith("ASVL-") and cert["measured"]["net_qty_kg"] is not None)

    # ================= 6. TRANSPORT + TRACKING =================
    head("6. TRANSPORT & TRACKING — carrier onboarding, auto-assign, GPS trail")
    tst = c.post("/api/carriers", headers=hdr(superadmin), json={
        "name": "E2E Courier", "code": "E2E", "vehicle_classes": ["mini_truck"],
        "service_areas": ["Guntur"]}).json()
    step("superadmin onboards a carrier (pending KYC)", tst["kyc_status"] == "pending")
    blocked = c.post(f"/api/orders/{oid}/assign-courier", headers=hdr(manager),
                     json={"courier_id": tst["id"], "vehicle_class": "mini_truck"})
    step("KYC gate: unverified carrier cannot be assigned (409)", blocked.status_code == 409)
    c.patch(f"/api/carriers/{tst['id']}", headers=hdr(superadmin), json={"kyc_status": "verified"})
    auto = c.post("/api/carriers", headers=hdr(superadmin), json={"name": "Auto Courier", "code": "AUT"}).json()
    c.patch(f"/api/carriers/{auto['id']}", headers=hdr(superadmin), json={"kyc_status": "verified"})
    sug = c.get("/api/logistics/carriers/suggest", headers=hdr(manager), params={"order_id": oid}).json()
    step("dispatch suggests an eligible best carrier", bool(sug.get("best")) and sug["best"]["eligible"],
         f"best: {sug['best']['name']}")
    aa = c.post(f"/api/orders/{oid}/auto-assign-courier", headers=hdr(manager), json={})
    step("auto-assign picks an eligible carrier", aa.status_code == 200 and bool(aa.json().get("courier")),
         f"assigned: {aa.json().get('courier')}")
    # Buyer reassigns to their chosen courier.
    rb = c.post(f"/api/orders/{oid}/assign-courier", headers=hdr(buyer),
                json={"courier_id": tst["id"], "vehicle_class": "mini_truck"})
    step("buyer can choose the courier for their order", rb.json()["courier"] == "E2E Courier")
    tj = c.get("/api/transport/jobs", headers=hdr(transport)).json()
    step("transport partner sees the assigned job with a trip earning",
         any(j["order_id"] == oid for j in tj["jobs"]))
    # Milestones.
    for ev, expect in [("picked_up", "picked_up"), ("in_transit", "in_transit"),
                       ("out_for_delivery", "out_for_delivery")]:
        rr = c.post(f"/api/orders/{oid}/shipment/event", headers=hdr(transport), json={"event": ev})
        step(f"shipment milestone: {ev}", rr.json()["order"]["status"] == expect)
    # Live GPS + persisted breadcrumb trail (our fix under test).
    c.post(f"/api/transport/orders/{oid}/location", headers=hdr(transport), json={"lat": 16.30, "lng": 80.45})
    c.post(f"/api/transport/orders/{oid}/location", headers=hdr(transport), json={"lat": 16.50, "lng": 80.60})
    h1 = c.get(f"/api/orders/{oid}/location-history", headers=hdr(buyer)).json()
    step("GPS breadcrumb trail records courier movement",
         len(h1["points"]) >= 2, f"{len(h1['points'])} points")
    before = len(h1["points"])
    c.post(f"/api/transport/orders/{oid}/location", headers=hdr(transport), json={"lat": 16.50, "lng": 80.60})
    h2 = c.get(f"/api/orders/{oid}/location-history", headers=hdr(buyer)).json()
    step("stationary near-duplicate ping is throttled out of the trail (bounded)",
         len(h2["points"]) == before)
    trk = c.get(f"/api/orders/{oid}/tracking", headers=hdr(buyer)).json()
    step("buyer tracking shows courier + 5-step timeline + live position",
         trk["shipment"]["courier_name"] == "E2E Courier" and len(trk["steps"]) == 5
         and bool(trk.get("courier_location")))
    step("tracking exposes nav route + ETA, delivery code at the door",
         "nav_url" in trk and trk.get("eta") is not None and bool(trk.get("delivery_code")))
    farmer_trk = c.get(f"/api/orders/{oid}/tracking", headers=hdr(farmer)).json()
    step("seller does NOT see the buyer's delivery code", "delivery_code" not in farmer_trk)
    dv = c.post(f"/api/orders/{oid}/shipment/event", headers=hdr(transport), json={"event": "delivered"})
    step("shipment delivered -> delivered_pending_acceptance",
         dv.json()["order"]["status"] == "delivered_pending_acceptance")

    # ================= 7. ACCEPTANCE + SETTLEMENT =================
    head("7. ACCEPTANCE & SETTLEMENT — buyer accepts, money settles")
    ac2 = c.post(f"/api/orders/{oid}/acceptance", headers=hdr(buyer))
    step("buyer accepts delivery -> settled", ac2.json()["status"] == "settled")
    rel2 = c.get(f"/api/listings/{listing['id']}").json()
    step("reserved released, 500 kg marked sold",
         rel2["sold_qty"] == "500.000" and rel2["reserved_qty"] == "0.000")
    led2 = c.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    step("ledger still balanced after settlement; seller_payable cleared",
         led2["balanced"] is True and led2["accounts"].get("seller_payable") == "0.00")
    te = c.get("/api/transport/earnings", headers=hdr(transport)).json()
    step("transport partner accrued a payout for the trip",
         te["trip_count"] >= 1 and float(te["pending_total"]) > 0, f"₹{te['pending_total']} pending")

    # ================= 8. ADMIN MONITORING (superadmin) =================
    head("8. ADMIN MONITORING — superadmin oversight")
    kpi = c.get("/api/admin/kpis", headers=hdr(superadmin))
    step("admin KPIs load", kpi.status_code == 200)
    gmv = c.get("/api/admin/gmv-series", headers=hdr(superadmin), params={"days": 30})
    step("admin GMV time-series loads (powers the chart)", gmv.status_code == 200)
    risk = c.get("/api/admin/risk-flags", headers=hdr(superadmin))
    step("admin risk/fraud flags load", risk.status_code == 200 and "flags" in risk.json(),
         f"{risk.json().get('count', 0)} flags")
    pos = c.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    step("admin sees pending seller + transport payouts", pos.get("pending_count", 0) >= 1)
    # Safety gate: payouts disburse ONLY to verified payee accounts.
    blocked_run = c.post("/api/admin/payouts/run", headers=hdr(superadmin), json={})
    step("payout run correctly BLOCKED (409) while payee accounts unverified",
         blocked_run.status_code == 409)
    c.put("/api/auth/payout-account", headers=hdr(farmer), json={"method": "upi", "upi_id": "ravi@okaxis"})
    c.put("/api/auth/payout-account", headers=hdr(transport),
          json={"method": "bank", "account_name": "Kisan Logistics",
                "account_number": "123456789012", "ifsc": "HDFC0001234"})
    queue = c.get("/api/admin/payout-accounts", headers=hdr(superadmin)).json()
    step("payout accounts enter the verify queue (bank numbers masked)",
         len(queue) >= 2 and all(a["method"] != "bank"
                                 or (a["account_number_masked"] or "").startswith("****") for a in queue))
    for a in queue:
        c.post(f"/api/admin/payout-accounts/{a['user_id']}/verify", headers=hdr(superadmin), json={"approve": True})
    run = c.post("/api/admin/payouts/run", headers=hdr(superadmin), json={})
    step("admin runs the payout batch -> disburses to verified payees",
         run.status_code == 200 and run.json().get("payout_count", 0) >= 1,
         f"{run.json().get('payout_count')} payouts, ₹{run.json().get('total_amount')}")
    after = c.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    step("no pending payouts after the batch", after.get("pending_count", 1) == 0)
    led3 = c.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    step("ledger balanced after payout; clearing accounts drained",
         led3["balanced"] is True and led3["accounts"].get("seller_clearing", "0.00") == "0.00")
    step("non-admin is forbidden from the payout run (RBAC)",
         c.post("/api/admin/payouts/run", headers=hdr(agent), json={}).status_code in (401, 403))

    # ================= 9. LEADERSHIP VIEWS (leader + manager) =================
    head("9. LEADERSHIP — field leader & field manager control tower + dashboards")
    for who, tok in [("field leader", leader), ("field manager", manager)]:
        ct = c.get("/api/logistics/control-tower", headers=hdr(tok))
        j = ct.json() if ct.status_code == 200 else {}
        step(f"{who} opens the logistics control tower (pipeline + carriers)",
             ct.status_code == 200 and "pipeline" in j and "carriers" in j)
    step("control tower is staff-only (buyer forbidden)",
         c.get("/api/logistics/control-tower", headers=hdr(buyer)).status_code == 403)
    # Role-tailored dashboards for everyone in the chain.
    for who, tok in [("farmer", farmer), ("buyer", buyer), ("field agent", agent),
                     ("field leader", leader), ("field manager", manager),
                     ("transport", transport), ("superadmin", superadmin)]:
        d = c.get("/api/dashboard", headers=hdr(tok))
        step(f"{who} dashboard renders role-tailored cards",
             d.status_code == 200 and isinstance(d.json().get("cards"), list) and len(d.json()["cards"]) > 0)

    # --- summary ---
    print(f"\n{'='*66}")
    total = n_pass + n_fail
    color = G if n_fail == 0 else R
    print(f"  {color}E2E WALKTHROUGH: {n_pass}/{total} steps passed, {n_fail} failed{X}")
    if fails:
        print("  Failed steps:")
        for f in fails:
            print(f"    - {f}")
    print(f"{'='*66}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
