"""End-to-end regression for the AgriSetuAI marketplace core.

Runs against a throwaway SQLite DB using FastAPI's TestClient. No server needed.

    cd backend
    python smoke_test.py            # fresh temp DB
"""
import json
import os
import sys
import tempfile

# Point the app at a throwaway DB *before* importing it, and force dev mode.
_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.name}"
os.environ["DEV_MODE"] = "true"
os.environ["AUTH_SECRET"] = "smoke-test-secret"
# Keep the test hermetic: ignore any local backend/.env secrets (a configured
# live price feed, scheduler, etc.) so the feed tests see the known sample state.
os.environ["PRICES_PROVIDER"] = "sample"
os.environ["DATA_GOV_IN_API_KEY"] = ""
os.environ["PRICES_FEED_STATES"] = ""
os.environ["PRICES_FEED_COMMODITIES"] = ""
os.environ["SCHEDULER_INTERVAL_SECONDS"] = "0"
# The cron endpoint is gated on CRON_TOKEN; force it empty so the "disabled
# without a token" case is deterministic even when the shell exports a real one.
os.environ["CRON_TOKEN"] = ""
# Keep uploaded registration evidence out of the real media dir.
os.environ["MEDIA_DIR"] = tempfile.mkdtemp(prefix="agri-smoke-media-")

sys.path.insert(0, os.path.dirname(__file__))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.seed import main as seed_main  # noqa: E402

PASS = "\033[92mPASS\033[0m"
FAIL = "\033[91mFAIL\033[0m"
_checks = {"pass": 0, "fail": 0}


def check(label, cond):
    tag = PASS if cond else FAIL
    print(f"  [{tag}] {label}")
    _checks["pass" if cond else "fail"] += 1
    return cond


DEMO_PW = "demo1234"


def login(client, phone, role=None, name=None):
    """Return an auth token for `phone`. With `role`, first self-registers a new
    public account (verify phone -> register -> password login); without it,
    logs an existing account in with its demo password."""
    r = client.post("/api/auth/otp/request", json={"phone": phone})
    code = r.json().get("dev_code", "123456")
    if role:
        vp = client.post("/api/auth/otp/verify-phone",
                         json={"phone": phone, "code": code}).json()
        first, _, last = (name or "Test User").partition(" ")
        data = {"phone_token": vp["phone_token"], "password": DEMO_PW, "role": role,
                "first_name": first, "last_name": last}
        files = None
        if role == "buyer_business":
            data["biz_legal_name"] = name or "Demo Business"
            files = [("evidence", ("pan.pdf", b"%PDF-1.4 demo evidence", "application/pdf"))]
        reg = client.post("/api/auth/register", data=data, files=files)
        assert reg.status_code == 201, f"register failed: {reg.status_code} {reg.text}"
    r = client.post("/api/auth/login", json={"phone": phone, "password": DEMO_PW})
    return r.json()["token"]


def hdr(token):
    return {"Authorization": f"Bearer {token}"}


def run():
    seed_main()
    client = TestClient(app)

    print("\n== Health & auth ==")
    check("health ok", client.get("/api/health").json()["ok"])

    farmer = login(client, "919000000003")   # seeded farmer
    buyer = login(client, "919000000004")     # seeded business buyer
    agent = login(client, "919000000002")     # seeded field agent
    manager = login(client, "919000000001")   # seeded field leader (mandal)
    superadmin = login(client, "919999999998")
    transport = login(client, "919000000005")
    check("farmer token issued", bool(farmer))
    check("buyer token issued", bool(buyer))

    # --- Registration + password auth ---
    # Full public sign-up: verify phone -> register (household buyer) -> login.
    ph = "919000000071"
    code = client.post("/api/auth/otp/request", json={"phone": ph}).json().get("dev_code", "123456")
    vp = client.post("/api/auth/otp/verify-phone", json={"phone": ph, "code": code}).json()
    check("verify-phone returns a phone_token for a new number",
          bool(vp.get("phone_token")) and vp.get("exists") is False)
    reg = client.post("/api/auth/register", data={
        "phone_token": vp["phone_token"], "password": "s3cret!", "role": "buyer_household",
        "first_name": "Sita", "last_name": "Devi", "email": "sita@example.com",
    })
    check("register creates a household buyer (no token returned)",
          reg.status_code == 201 and reg.json().get("created") is True and "token" not in reg.json())
    check("short password is rejected",
          client.post("/api/auth/register", data={
              "phone_token": client.post("/api/auth/otp/verify-phone",
                  json={"phone": "919000000072",
                        "code": client.post("/api/auth/otp/request", json={"phone": "919000000072"}).json()["dev_code"]}
                  ).json()["phone_token"],
              "password": "123", "role": "farmer", "first_name": "Short"}).status_code == 400)
    login_ok = client.post("/api/auth/login", json={"phone": ph, "password": "s3cret!"})
    check("new account logs in with phone + password", login_ok.status_code == 200 and "token" in login_ok.json())
    new_tok = login_ok.json()["token"]
    me_new = client.get("/api/auth/me", headers=hdr(new_tok)).json()
    check("me exposes structured name + email", me_new.get("first_name") == "Sita" and me_new.get("email") == "sita@example.com")
    check("wrong password is rejected",
          client.post("/api/auth/login", json={"phone": ph, "password": "nope"}).status_code == 401)
    # OTP verify no longer creates accounts.
    code2 = client.post("/api/auth/otp/request", json={"phone": "919000000079"}).json()["dev_code"]
    check("otp login for an unknown phone 404s (no silent create)",
          client.post("/api/auth/otp/verify", json={"phone": "919000000079", "code": code2}).status_code == 404)
    # OTP login still works for an existing (seeded, no self-signup) account.
    code3 = client.post("/api/auth/otp/request", json={"phone": "919999999998"}).json()["dev_code"]
    check("otp login still works for an existing account",
          "token" in client.post("/api/auth/otp/verify", json={"phone": "919999999998", "code": code3}).json())
    # Duplicate registration is blocked.
    code4 = client.post("/api/auth/otp/request", json={"phone": ph}).json()["dev_code"]
    dup_tok = client.post("/api/auth/otp/verify-phone", json={"phone": ph, "code": code4}).json()
    check("verify-phone flags an existing account", dup_tok.get("exists") is True)
    check("register is blocked for an existing phone",
          client.post("/api/auth/register", data={
              "phone_token": dup_tok["phone_token"], "password": "s3cret!",
              "role": "buyer_household", "first_name": "Dup"}).status_code == 409)
    # Business buyer must attach evidence.
    bz = "919000000073"
    bcode = client.post("/api/auth/otp/request", json={"phone": bz}).json()["dev_code"]
    btok = client.post("/api/auth/otp/verify-phone", json={"phone": bz, "code": bcode}).json()["phone_token"]
    check("business register without evidence is rejected",
          client.post("/api/auth/register", data={
              "phone_token": btok, "password": "s3cret!", "role": "buyer_business",
              "first_name": "Raju", "biz_legal_name": "Raju Traders"}).status_code == 400)
    bcode2 = client.post("/api/auth/otp/request", json={"phone": bz}).json()["dev_code"]
    btok2 = client.post("/api/auth/otp/verify-phone", json={"phone": bz, "code": bcode2}).json()["phone_token"]
    bz_reg = client.post("/api/auth/register",
        data={"phone_token": btok2, "password": "s3cret!", "role": "buyer_business",
              "first_name": "Raju", "biz_legal_name": "Raju Traders", "biz_gst": "36ABCDE1234F1Z5"},
        files=[("evidence", ("regdoc.pdf", b"%PDF-1.4 reg", "application/pdf"))])
    check("business register with evidence succeeds", bz_reg.status_code == 201)
    bz_tok = client.post("/api/auth/login", json={"phone": bz, "password": "s3cret!"}).json()["token"]
    bz_me = client.get("/api/auth/me", headers=hdr(bz_tok)).json()
    check("business account carries its organisation + GST",
          bz_me.get("organisation", {}).get("legal_name") == "Raju Traders"
          and bz_me["organisation"].get("gst") == "36ABCDE1234F1Z5")
    # Registration evidence is PRIVATE: exposed to the owner only as a signed link,
    # refused by the public media route, and shown to staff in the KYC queue.
    ev = (bz_me.get("organisation", {}).get("evidence") or [])
    check("owner sees their registration evidence as a signed link",
          len(ev) == 1 and "/media/secure/" in (ev[0].get("url") or ""))
    ekey = ev[0]["object_key"]
    if ekey.startswith("priv/"):
        check("registration evidence refused by the public media route",
              client.get(f"/api/media/file/{ekey}").status_code == 403)
    bz_kyc = [x for x in client.get("/api/admin/kyc", headers=hdr(superadmin)).json()
              if x["user_id"] == bz_me["id"]]
    check("business buyer appears in KYC queue with signed evidence for staff",
          len(bz_kyc) == 1 and bz_kyc[0].get("business")
          and len(bz_kyc[0]["business"]["evidence"]) == 1
          and "/media/secure/" in (bz_kyc[0]["business"]["evidence"][0].get("url") or ""))
    # Media upload: always-on magic-byte sniff rejects a spoofed Content-Type,
    # and a genuine file (matching magic bytes) is accepted + stored.
    spoof = client.post("/api/media/upload", headers=hdr(bz_tok),
                        files=[("file", ("evil.png", b"<script>not a png</script>", "image/png"))])
    check("upload with mismatched magic bytes is rejected", spoof.status_code == 400)
    good_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40  # valid PNG signature is enough for the sniff
    up = client.post("/api/media/upload", headers=hdr(bz_tok),
                     files=[("file", ("real.png", good_png, "image/png"))])
    check("genuine image upload succeeds and returns an object_key",
          up.status_code == 200 and up.json().get("object_key"))
    okey = up.json()["object_key"]
    # Crop triage: vision model not configured (heuristic-only), but duplicate
    # detection works off the stored checksum. Re-upload identical bytes -> dupe.
    client.post("/api/media/upload", headers=hdr(bz_tok),
                files=[("file", ("real2.png", good_png, "image/png"))])
    tri = client.get("/api/media/triage", headers=hdr(bz_tok), params={"object_key": okey}).json()
    check("crop triage reports vision model not configured",
          tri.get("configured") is False and "disclaimer" in tri)
    check("crop triage flags a reused (duplicate) image",
          tri["checks"]["duplicate"] is True and tri["checks"]["duplicate_count"] >= 1)
    check("crop triage is owner/staff-only",
          client.get("/api/media/triage", headers=hdr(farmer),
                     params={"object_key": okey}).status_code == 403)
    # Vision model path (gated on vision_provider=claude): stub the provider call so
    # no real API is hit, and confirm triage maps likelihoods when configured + fails open.
    from app.core.config import settings as _settings
    from app.services import crop_triage as _ct
    _ov = (_settings.vision_provider, _settings.vision_api_key, _ct._vision_likelihoods)
    _settings.vision_provider, _settings.vision_api_key = "claude", "test-key"
    _ct._vision_likelihoods = lambda media: {
        "signals": [{"label": "leaf spotting", "probability": 0.6, "uncertainty": 0.4}],
        "note": "Indicative; confirm with an agronomist."}
    try:
        tri_v = client.get("/api/media/triage", headers=hdr(bz_tok), params={"object_key": okey}).json()
        check("crop triage reports the vision model configured", tri_v.get("configured") is True)
        check("crop triage maps vision likelihoods + note",
              isinstance(tri_v.get("likelihoods"), list)
              and tri_v["likelihoods"][0]["label"] == "leaf spotting"
              and 0 <= tri_v["likelihoods"][0]["probability"] <= 1 and bool(tri_v.get("vision_note")))
        _ct._vision_likelihoods = lambda media: None  # provider error / unparseable reply
        tri_f = client.get("/api/media/triage", headers=hdr(bz_tok), params={"object_key": okey}).json()
        check("crop triage fails open when the vision model errors",
              tri_f.get("configured") is True and tri_f.get("likelihoods") is None)
    finally:
        _settings.vision_provider, _settings.vision_api_key, _ct._vision_likelihoods = _ov
    parsed = _ct._parse_vision_json(
        'noise ```json {"likelihoods":[{"label":"wet grain","probability":1.5,'
        '"uncertainty":-0.2}],"note":"check moisture"} ``` tail')
    check("vision JSON parser extracts + clamps out-of-range values",
          parsed["signals"][0]["label"] == "wet grain"
          and parsed["signals"][0]["probability"] == 1.0
          and parsed["signals"][0]["uncertainty"] == 0.0 and parsed["note"] == "check moisture")
    # Password reset via OTP.
    rcode = client.post("/api/auth/otp/request", json={"phone": ph}).json()["dev_code"]
    rtok = client.post("/api/auth/otp/verify-phone", json={"phone": ph, "code": rcode}).json()["phone_token"]
    check("password reset succeeds",
          client.post("/api/auth/password/reset", json={"phone_token": rtok, "new_password": "newpass9"}).status_code == 200)
    check("login works with the new password after reset",
          client.post("/api/auth/login", json={"phone": ph, "password": "newpass9"}).status_code == 200)
    check("old password no longer works after reset",
          client.post("/api/auth/login", json={"phone": ph, "password": "s3cret!"}).status_code == 401)
    # GPS -> nearest mandal (powers "use my location" at sign-up/checkout).
    near = client.get("/api/locations/nearest", params={"lat": 16.24, "lng": 80.64})
    check("nearest-mandal resolves a GPS point to a mandal",
          near.status_code == 200 and near.json().get("mandal_id"))
    nj = near.json()
    check("nearest flags in-service-area for a nearby point",
          nj.get("within_service_area") is True and "service_radius_km" in nj)
    # A far-away point (Delhi-ish) is outside the AP/TG footprint.
    far = client.get("/api/locations/nearest", params={"lat": 28.61, "lng": 77.21}).json()
    check("nearest flags out-of-service-area for a far point",
          far.get("within_service_area") is False)

    print("\n== Catalog & listing ==")
    commodities = client.get("/api/catalog/commodities").json()
    paddy = next(c for c in commodities if c["category"] == "paddy")
    check("product MOQ exposed (paddy 25kg)", paddy.get("min_order_qty") == "25.000")
    grades = client.get(f"/api/catalog/commodities/{paddy['id']}/grades").json()
    grade_id = grades[0]["id"]

    mandals = client.get("/api/locations/mandals", params={"district_id": 1}).json()
    mandal_id = mandals[0]["id"] if mandals else None

    r = client.post("/api/listings", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id,
        "total_qty": 1000, "min_order_qty": 100, "asking_price": 25.0,
        "mandal_id": mandal_id, "harvest_year": 2026,
        "quality_grade": "A", "defect_pct": 2.5, "defect_notes": "Minor broken grains",
    })
    check("farmer creates listing", r.status_code == 201)
    listing = r.json()
    check("listing starts as draft", listing["status"] == "draft")
    check("listing records quality grade + defects",
          listing["quality_grade"] == "A" and listing["defect_pct"] == "2.50"
          and listing["defect_notes"] == "Minor broken grains")
    # Per-listing selling unit + farm geo pin.
    pl = client.post("/api/listings", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id, "total_qty": 100,
        "min_order_qty": 2, "asking_price": 30, "mandal_id": mandal_id, "harvest_year": 2026,
        "unit": "piece", "latitude": 16.24, "longitude": 80.64})
    check("listing honours a per-listing unit + geo pin",
          pl.status_code == 201 and pl.json()["unit"] == "piece" and pl.json()["latitude"] == 16.24)
    # New farmer-declared fields buyers rely on: variety, availability date,
    # negotiable flag, and a pickup/handover note.
    pvars = client.get(f"/api/catalog/commodities/{paddy['id']}/varieties").json()
    var_id = pvars[0]["id"] if pvars else None
    fl = client.post("/api/listings", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id, "total_qty": 500,
        "min_order_qty": 10, "asking_price": 28, "mandal_id": mandal_id, "harvest_year": 2026,
        "variety_id": var_id, "available_from": "2026-12-01", "negotiable": False,
        "pickup_terms": "Farm-gate pickup, mornings"})
    flj = fl.json()
    check("listing honours variety / availability / negotiable / pickup",
          fl.status_code == 201 and flj["negotiable"] is False
          and flj["available_from"] == "2026-12-01"
          and flj["pickup_terms"] == "Farm-gate pickup, mornings"
          and (var_id is None or flj["variety_id"] == var_id))
    # Server-side guards mirror the form validation (invalid input -> 422).
    check("min order above total is rejected",
          client.post("/api/listings", headers=hdr(farmer), json={
              "commodity_id": paddy["id"], "total_qty": 10, "min_order_qty": 50,
              "asking_price": 5, "mandal_id": mandal_id}).status_code == 422)
    check("defects over 100% is rejected",
          client.post("/api/listings", headers=hdr(farmer), json={
              "commodity_id": paddy["id"], "total_qty": 10, "min_order_qty": 1,
              "asking_price": 5, "defect_pct": 150, "mandal_id": mandal_id}).status_code == 422)
    check("negative quantity is rejected (422)",
          client.post("/api/listings", headers=hdr(farmer), json={
              "commodity_id": paddy["id"], "total_qty": -5, "min_order_qty": 1,
              "asking_price": 10, "mandal_id": mandal_id}).status_code == 422)
    check("zero asking price is rejected (422)",
          client.post("/api/listings", headers=hdr(farmer), json={
              "commodity_id": paddy["id"], "total_qty": 10, "min_order_qty": 1,
              "asking_price": 0, "mandal_id": mandal_id}).status_code == 422)
    # Location defaults to the farmer's own mandal when the form omits it, so the
    # listing still appears under "near you" and shows a place.
    dl = client.post("/api/listings", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "total_qty": 20, "min_order_qty": 1, "asking_price": 9})
    check("listing location defaults to the farmer's mandal",
          dl.status_code == 201 and dl.json()["mandal_id"] is not None)
    from app.services.pricing_engine import billable_kg_for as _bkg
    check("transport billable-kg converts quintal to 100kg",
          str(_bkg("quintal", 2)) == "200.000" and str(_bkg("kg", 5)) == "5.000")
    # Seller "Other": add a product that isn't in the catalog yet.
    nc = client.post("/api/catalog/commodities", headers=hdr(farmer),
                     json={"name": "Dragon Fruit"})
    check("farmer can add a new product", nc.status_code == 201 and nc.json()["name"] == "Dragon Fruit")
    check("new product appears in the catalog",
          any(c["name"] == "Dragon Fruit" for c in client.get("/api/catalog/commodities").json()))
    check("adding the same product reuses it (no duplicate)",
          client.post("/api/catalog/commodities", headers=hdr(farmer),
                      json={"name": "dragon fruit"}).json()["id"] == nc.json()["id"])

    # --- Catalog management: staff add + removal request/approve workflow ---
    ag = client.post("/api/catalog/commodities", headers=hdr(agent),
                     json={"name": "Jackfruit", "category": "fruit"})
    check("field agent can add a product", ag.status_code == 201 and ag.json()["name"] == "Jackfruit")
    jid = ag.json()["id"]
    check("buyer cannot add a product",
          client.post("/api/catalog/commodities", headers=hdr(buyer), json={"name": "Zucchini"}).status_code == 403)
    rq = client.post(f"/api/catalog/commodities/{jid}/request-deletion", headers=hdr(manager),
                     json={"reason": "duplicate entry"})
    check("field leader can request product removal", rq.status_code == 200 and rq.json()["pending_deletion"] is True)
    check("farmer cannot request product removal",
          client.post(f"/api/catalog/commodities/{jid}/request-deletion", headers=hdr(farmer),
                      json={"reason": "x"}).status_code == 403)
    check("duplicate removal request is blocked",
          client.post(f"/api/catalog/commodities/{jid}/request-deletion", headers=hdr(manager),
                      json={"reason": "again"}).status_code == 409)
    check("non-superadmin cannot approve removal",
          client.post(f"/api/catalog/commodities/{jid}/deletion-decision", headers=hdr(manager),
                      json={"approve": True}).status_code == 403)
    mgmt = client.get("/api/catalog/commodities/manage", headers=hdr(manager)).json()
    mrow = next(c for c in mgmt if c["id"] == jid)
    check("manage list flags the pending removal + requester",
          mrow["pending_deletion"] and mrow.get("deletion_requested_by_name"))
    check("pending product is still in the active catalog",
          any(c["id"] == jid for c in client.get("/api/catalog/commodities").json()))
    ap = client.post(f"/api/catalog/commodities/{jid}/deletion-decision", headers=hdr(superadmin),
                     json={"approve": True})
    check("superadmin approves removal", ap.status_code == 200 and ap.json()["active"] is False)
    check("removed product disappears from the active catalog",
          not any(c["id"] == jid for c in client.get("/api/catalog/commodities").json()))
    check("approving with no pending request 400s",
          client.post(f"/api/catalog/commodities/{jid}/deletion-decision", headers=hdr(superadmin),
                      json={"approve": True}).status_code == 400)
    check("superadmin can restore a removed product",
          client.post(f"/api/catalog/commodities/{jid}/restore", headers=hdr(superadmin)).json()["active"] is True)
    check("restored product reappears in the catalog",
          any(c["id"] == jid for c in client.get("/api/catalog/commodities").json()))
    client.post(f"/api/catalog/commodities/{jid}/request-deletion", headers=hdr(manager),
                json={"reason": "reconsider"})
    rej = client.post(f"/api/catalog/commodities/{jid}/deletion-decision", headers=hdr(superadmin),
                      json={"approve": False})
    check("superadmin can reject a removal (product stays active)",
          rej.status_code == 200 and rej.json()["active"] is True and rej.json()["pending_deletion"] is False)
    # A sample video attaches as video media (separate from the 3 image requirement).
    client.post(f"/api/listings/{listing['id']}/media", headers=hdr(farmer),
                json={"object_key": "sample/paddy-clip.mp4", "media_type": "video"})
    check("listing exposes a sample video",
          client.get(f"/api/listings/{listing['id']}").json()["video"] == "sample/paddy-clip.mp4")

    # Publishing requires at least 3 sample images.
    r = client.post(f"/api/listings/{listing['id']}/publish", headers=hdr(farmer))
    check("publish blocked without 3 images", r.status_code == 400)
    for n in range(1, 4):
        client.post(f"/api/listings/{listing['id']}/media", headers=hdr(farmer),
                    json={"object_key": f"sample/paddy-test-{n}.svg", "media_type": "image"})
    r = client.post(f"/api/listings/{listing['id']}/publish", headers=hdr(farmer))
    check("listing published after images", r.json()["status"] == "open")

    # Remove one photo (seller can delete/replace individual media).
    lj = client.get(f"/api/listings/{listing['id']}").json()
    mid = lj["media"][0]["id"]
    check("listing media exposes an id", isinstance(mid, int))
    dr = client.delete(f"/api/listings/{listing['id']}/media/{mid}", headers=hdr(farmer))
    check("seller removes one listing photo",
          dr.status_code == 200 and len(dr.json()["media"]) == len(lj["media"]) - 1)
    check("a non-owner cannot delete someone's listing media",
          client.delete(f"/api/listings/{listing['id']}/media/{lj['media'][1]['id']}",
                        headers=hdr(buyer)).status_code in (403, 404))
    # Re-add so the listing still has its 3 images for later steps.
    client.post(f"/api/listings/{listing['id']}/media", headers=hdr(farmer),
                json={"object_key": "sample/paddy-test-readd.svg", "media_type": "image"})

    # Agent verifies the listing at the farm gate, leaving a comment.
    r = client.post(f"/api/listings/{listing['id']}/verify", headers=hdr(agent),
                    json={"note": "Weight sampled; grade consistent."})
    vj = r.json()
    check("agent verifies listing", vj["agent_verified"] is True)
    check("agent comment stored on listing", vj["verification_note"] == "Weight sampled; grade consistent.")
    check("listing exposes grade spec", vj.get("grade") is not None)

    found = client.get("/api/listings", params={"commodity_id": paddy["id"]}).json()
    check("listing appears in search", any(x["id"] == listing["id"] for x in found))
    check("seller phone NOT leaked in search", "phone" not in found[0]["seller"])
    mine = next(x for x in found if x["id"] == listing["id"])
    check("listing shows place (mandal)", mine["place"]["mandal"] is not None)
    check("listing shows image count", mine["image_count"] >= 3)

    # Product view: same product from multiple farmers/places, out-of-stock flagged.
    prod = client.get(f"/api/listings/products/{paddy['id']}").json()
    check("product view lists offerings", prod["offering_count"] >= 1)
    check("product view aggregates places", isinstance(prod["places"], list))
    grid = client.get("/api/listings/products").json()
    check("product grid returns commodities", any(p["commodity_id"] == paddy["id"] for p in grid))

    # MOQ guard: an offer below the minimum order quantity is rejected.
    r = client.post("/api/offers", headers=hdr(buyer), json={
        "listing_id": listing["id"], "price_per_unit": 22.0, "quantity": 10,
    })
    check("offer below MOQ rejected", r.status_code == 400)

    print("\n== Negotiation (offer -> counter -> accept) ==")
    r = client.post("/api/offers", headers=hdr(buyer), json={
        "listing_id": listing["id"], "price_per_unit": 22.0, "quantity": 500,
    })
    check("buyer opens offer", r.status_code == 201)
    offer = r.json()
    check("offer has version 1", offer["versions"][0]["version_no"] == 1)
    check("offer carries product context", bool(offer["product"]) and offer["product"]["commodity"] == "Paddy")
    check("new offer awaits the seller", offer["awaiting_role"] == "seller" and offer["expired"] is False)
    check("offer exposes a latest-terms summary + countdown",
          offer["latest"]["version_no"] == 1 and offer["expires_in_seconds"] > 0)

    # Buyer cannot accept own proposal.
    r = client.post(f"/api/offers/{offer['id']}/accept", headers=hdr(buyer))
    check("buyer cannot accept own proposal", r.status_code == 409)

    # Seller counters at 24.
    r = client.post(f"/api/offers/{offer['id']}/counter", headers=hdr(farmer), json={
        "price_per_unit": 24.0, "quantity": 500,
    })
    check("seller counters (v2)", len(r.json()["versions"]) == 2)
    check("after counter it awaits the buyer", r.json()["awaiting_role"] == "buyer")

    # Seller cannot counter again (awaiting buyer).
    r = client.post(f"/api/offers/{offer['id']}/counter", headers=hdr(farmer), json={
        "price_per_unit": 23.5, "quantity": 500,
    })
    check("seller cannot counter twice in a row", r.status_code == 409)

    # Immutability: v1 price unchanged after counter.
    hist = client.get(f"/api/offers/{offer['id']}/history", headers=hdr(buyer)).json()
    check("offer v1 immutable (still 22.00)", hist[0]["price_per_unit"] == "22.00")

    # Buyer accepts v2 -> provisional order + reserved stock.
    r = client.post(f"/api/offers/{offer['id']}/accept", headers=hdr(buyer))
    check("buyer accepts counter", r.status_code == 200)
    order = r.json()["order"]
    order_id = order["id"]
    check("order provisional", order["status"] == "provisional_agreement")
    check("accepted terms snapshot price 24.00", order["accepted_terms"]["price_per_unit"] == "24.00")

    relisting = client.get(f"/api/listings/{listing['id']}").json()
    check("500 kg reserved on listing", relisting["reserved_qty"] == "500.000")
    check("available now 500 kg", relisting["available_qty"] == "500.000")

    # Offer-expiry: a zero-TTL offer lapses and cannot be acted on.
    r = client.post("/api/offers", headers=hdr(buyer), json={
        "listing_id": listing["id"], "price_per_unit": 22.0, "quantity": 100, "ttl_hours": 0,
    })
    check("zero-TTL offer reports expired on creation", r.json()["expired"] is True)
    exp_id = r.json()["id"]
    lst_offers = client.get("/api/offers", headers=hdr(buyer)).json()
    exp_o = next(o for o in lst_offers if o["id"] == exp_id)
    check("expired offer auto-flips to expired status", exp_o["status"] == "expired")
    r = client.post(f"/api/offers/{exp_id}/accept", headers=hdr(farmer))
    check("cannot accept an expired offer", r.status_code == 409)

    print("\n== Inspection ==")
    r = client.post(f"/api/orders/{order_id}/assign-inspection", headers=hdr(manager),
                    json={"agent_id": 3})
    check("manager assigns inspection", r.json()["status"] == "inspection_assigned")

    # Assignment must target a real field agent — a mis-assignment would strand it.
    buyer_uid = client.get("/api/auth/me", headers=hdr(buyer)).json().get("id")
    r = client.post(f"/api/orders/{order_id}/assign-inspection", headers=hdr(manager),
                    json={"agent_id": buyer_uid or 999999})
    check("assign-inspection rejects a non-agent assignee", r.status_code == 400)
    r = client.post(f"/api/orders/{order_id}/assign-inspection", headers=hdr(manager),
                    json={"agent_id": 999999})
    check("assign-inspection rejects an unknown assignee", r.status_code == 400)

    jobs = client.get("/api/agent/jobs", headers=hdr(agent)).json()
    check("agent sees assigned job", any(j["order_id"] == order_id for j in jobs))

    # Idempotent offline draft.
    insp_body = {
        "client_draft_id": "draft-abc-1", "gross_weight": 505, "tare_weight": 5,
        "scale_ref": "SCALE-1", "outcome": "pass",
        "checklist": {"foreign_matter": "low"},
        "evidence": ["priv:kyc/x.jpg"],
    }
    # Inspection sanity checks: tare over gross, and out-of-range percentages,
    # are rejected before they can advance the order.
    rbad = client.post(f"/api/agent/orders/{order_id}/inspection", headers=hdr(agent),
                       json={"gross_weight": 100, "tare_weight": 120, "outcome": "pass"})
    check("inspection rejects tare above gross (422)", rbad.status_code == 422)
    rbad = client.post(f"/api/agent/orders/{order_id}/inspection", headers=hdr(agent),
                       json={"gross_weight": 100, "outcome": "pass", "checklist": {"moisture_pct": 150}})
    check("inspection rejects a percentage over 100 (422)", rbad.status_code == 422)
    r = client.post(f"/api/agent/orders/{order_id}/inspection", headers=hdr(agent), json=insp_body)
    check("agent submits pass", r.json()["order_status"] == "buyer_approval_pending")
    r2 = client.post(f"/api/agent/orders/{order_id}/inspection", headers=hdr(agent), json=insp_body)
    check("duplicate draft deduped", r2.json().get("duplicate") is True)
    # Offline photo-evidence sync path: the agent uploads an inspection photo and
    # gets an object_key to attach as evidence (what the field app flushes on sync).
    import base64 as _b64
    _png = _b64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
    up = client.post("/api/media/upload", headers=hdr(agent),
                     files={"file": ("inspection.png", _png, "image/png")})
    check("agent uploads an inspection photo", up.status_code == 200 and bool(up.json().get("object_key")))

    print("\n== Approval, quote, payment ==")
    r = client.post(f"/api/orders/{order_id}/buyer-approve", headers=hdr(buyer))
    check("buyer approves -> confirmed", r.json()["status"] == "confirmed")

    r = client.post(f"/api/orders/{order_id}/confirm-quote", headers=hdr(buyer),
                    json={"route_km": 40})
    oj = r.json()
    check("quote locked -> payment_pending", oj["status"] == "payment_pending")
    q = oj["quote"]
    # product = 24 * 500 = 12000; transport = max(300, 500*0.8 + 40*12 + 150)=max(300,1030)=1030
    check("product value 12000.00", q["product_value"] == "12000.00")
    check("transport 1030.00", q["transport_charge"] == "1030.00")
    # Approved tariff: buyer pays logistics + a 3% service fee; GST 18% on platform
    # services (produce transport exempt); platform takes a 0.7% seller commission.
    # Volume ladder is live (sample tiers): 500 kg hits the 12% tier, so product
    # 12000 is discounted to a net 10560 and every downstream amount follows.
    check("volume ladder applies the 12% tier at 500 kg",
          q["volume_discount_pct"] == "12" and q["volume_discount"] == "1440.00"
          and q["net_product_value"] == "10560.00")
    # Fees compute on the NET (discounted) product value.
    check("buyer service fee 3% of net = 316.80", q["service_fee"] == "316.80")
    check("seller commission 0.7% of net = 73.92", q["seller_commission"] == "73.92")
    # GST 18% on inspection 300 + packing 500 + service fee 316.80 = 1116.80 -> 201.02
    check("GST 18% on services = 201.02", q["tax"] == "201.02")
    # buyer_total = 10560 (net) + 500 + 300 + 1030 + 201.02 (GST) + 316.80 (service fee) = 12907.82
    check("buyer total 12907.82", q["buyer_total"] == "12907.82")
    # seller receives 10560 net - 73.92 commission = 10486.08
    check("seller payable 10486.08", q["seller_payable"] == "10486.08")
    check("explicit route_km recorded as override", q.get("route_km_source") == "override")

    print("\n== Logistics / distance routing ==")
    two = client.get("/api/locations/mandals", params={"district_id": 1}).json()
    check("district has two mandals with coords", len(two) >= 2)
    a_id, b_id = two[0]["id"], two[1]["id"]
    d = client.get("/api/logistics/distance", headers=hdr(buyer),
                   params={"from_mandal_id": a_id, "to_mandal_id": b_id}).json()
    check("haversine distance computed between mandals", d["source"] == "haversine")
    check("computed distance is positive", float(d["route_km"]) > 1)
    # Real routing provider (gated): used when configured (source=provider), and
    # falls back to haversine on any provider failure. Stubbed — no network.
    from app.core.config import settings as _st
    from app.services import distance as _dist
    _orig_http, _orig_prov = _dist._http_route_km, _st.distance_provider
    try:
        _dist._route_cache.clear()
        _st.distance_provider = "osrm"
        _dist._http_route_km = lambda *a, **k: 73.0
        rp = client.get("/api/logistics/distance", headers=hdr(buyer),
                        params={"from_mandal_id": a_id, "to_mandal_id": b_id}).json()
        check("routing provider is used when configured",
              rp["source"] == "osrm" and float(rp["route_km"]) == 73.0)
        _dist._route_cache.clear()
        _dist._http_route_km = lambda *a, **k: None
        rf = client.get("/api/logistics/distance", headers=hdr(buyer),
                        params={"from_mandal_id": a_id, "to_mandal_id": b_id}).json()
        check("routing falls back to haversine when the provider fails",
              rf["source"] == "haversine")
    finally:
        _dist._http_route_km, _st.distance_provider = _orig_http, _orig_prov
        _dist._route_cache.clear()
    # Pick a serviceable mandal (the district also carries loaded-but-inactive ones).
    svc_id = next((m["id"] for m in two if m.get("serviceable")), a_id)
    svc = client.get("/api/logistics/serviceability", headers=hdr(buyer),
                     params={"mandal_id": svc_id}).json()
    check("mandal serviceable with coordinates", svc["serviceable"] and svc["has_coordinates"])

    r = client.post(f"/api/orders/{order_id}/pay",
                    headers={**hdr(buyer), "Idempotency-Key": "pay-1"})
    check("payment captured -> paid", r.json()["status"] == "paid")
    # Idempotent replay.
    r = client.post(f"/api/orders/{order_id}/pay",
                    headers={**hdr(buyer), "Idempotency-Key": "pay-1"})
    check("duplicate payment idempotent (still paid)", r.json()["status"] == "paid")

    print("\n== Ledger integrity ==")
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger balanced after payment", acct["balanced"] is True)
    # Seller proceeds net of the volume discount and the 0.7% commission (10560 - 73.92).
    check("seller_payable credited 10486.08", acct["accounts"].get("seller_payable") == "10486.08")
    # Platform earns the 0.7% commission (73.92) + the 3% service fee (316.80) = 390.72.
    check("platform_revenue = commission + service fee = 390.72",
          acct["accounts"].get("platform_revenue") == "390.72")

    print("\n== Packing, shipment, delivery, settlement ==")
    r = client.post(f"/api/orders/{order_id}/packing-complete", headers=hdr(agent),
                    json={"packing_video": "sample/packing-clip.mp4"})
    check("packing complete -> ready_for_pickup", r.json()["order"]["status"] == "ready_for_pickup")
    check("lot id issued", r.json()["lot_id"].startswith("LOT-"))
    check("packing video attached to the order",
          r.json()["order"]["packing_video"] == "sample/packing-clip.mp4")
    check("buyer sees the packing video on the order",
          client.get(f"/api/orders/{order_id}", headers=hdr(buyer)).json()["packing_video"]
          == "sample/packing-clip.mp4")

    # Verified Lot Certificate: observed/measured separated, lab-testing disclaimer.
    cert = client.get(f"/api/orders/{order_id}/certificate", headers=hdr(buyer)).json()
    check("certificate issued for order", cert["certificate_id"].startswith("ASVL-"))
    check("certificate records measured net weight", cert["measured"]["net_qty_kg"] is not None)
    check("certificate discloses what was not tested", "laboratory" in cert["not_tested_note"].lower())

    # Transport couriers: onboard, KYC-gate, assign to the shipment.
    r = client.post("/api/carriers", headers=hdr(superadmin), json={
        "name": "Test Courier", "code": "TST", "vehicle_classes": ["mini_truck"],
        "service_areas": ["Guntur"],
    })
    carrier_id = r.json()["id"]
    check("carrier onboarded (pending KYC)", r.json()["kyc_status"] == "pending")
    r = client.post(f"/api/orders/{order_id}/assign-courier", headers=hdr(manager),
                    json={"courier_id": carrier_id, "vehicle_class": "mini_truck"})
    check("unverified carrier cannot be assigned", r.status_code == 409)
    client.patch(f"/api/carriers/{carrier_id}", headers=hdr(superadmin), json={"kyc_status": "verified"})
    # Auto-assignment + logistics control tower. A broadly-serviceable (no declared
    # areas) verified carrier guarantees auto-assign always has an eligible pick,
    # independent of the seeded order's destination.
    ac = client.post("/api/carriers", headers=hdr(superadmin),
                     json={"name": "Auto Courier", "code": "AUTO"}).json()
    client.patch(f"/api/carriers/{ac['id']}", headers=hdr(superadmin), json={"kyc_status": "verified"})
    sug = client.get("/api/logistics/carriers/suggest", headers=hdr(manager),
                     params={"order_id": order_id}).json()
    check("carrier suggestion returns an eligible best pick",
          bool(sug.get("best")) and sug["best"]["eligible"])
    check("suggestions include the broadly-serviceable carrier as eligible",
          any(s["carrier_id"] == ac["id"] and s["eligible"] for s in sug["suggestions"]))
    aa = client.post(f"/api/orders/{order_id}/auto-assign-courier", headers=hdr(manager), json={})
    check("auto-assign picks an eligible carrier", aa.status_code == 200 and bool(aa.json().get("courier")))
    ct = client.get("/api/logistics/control-tower", headers=hdr(manager))
    check("control tower returns pipeline + carrier load",
          ct.status_code == 200 and "pipeline" in ct.json()
          and any(c["carrier_id"] == ac["id"] for c in ct.json()["carriers"]))
    check("control tower is staff-only (buyer forbidden)",
          client.get("/api/logistics/control-tower", headers=hdr(buyer)).status_code == 403)
    # Buyer-paid logistics: the buyer picks the courier for their own order.
    r = client.post(f"/api/orders/{order_id}/assign-courier", headers=hdr(buyer),
                    json={"courier_id": carrier_id, "vehicle_class": "mini_truck"})
    check("buyer chooses the courier", r.json()["courier"] == "Test Courier")
    # Transport partner sees the job with the buyer-paid charge as earning.
    tj = client.get("/api/transport/jobs", headers=hdr(transport)).json()
    check("transport partner sees assigned job", any(j["order_id"] == order_id for j in tj["jobs"]))
    check("transport job shows trip earning", float(next(j for j in tj["jobs"] if j["order_id"] == order_id)["transport_charge"]) > 0)

    for ev, expect in [("picked_up", "picked_up"), ("in_transit", "in_transit"),
                       ("out_for_delivery", "out_for_delivery")]:
        r = client.post(f"/api/orders/{order_id}/shipment/event", headers=hdr(transport),
                        json={"event": ev})
        check(f"shipment {ev}", r.json()["order"]["status"] == expect)

    # Mid-flight tracking: a 5-step timeline, pickup place, ETA, and the buyer's
    # delivery code (shown to the courier at handoff) — not visible to the seller.
    trk = client.get(f"/api/orders/{order_id}/tracking", headers=hdr(buyer)).json()
    check("tracking shows assigned courier", trk["shipment"]["courier_name"] == "Test Courier")
    check("tracking builds a 5-step timeline", len(trk["steps"]) == 5)
    check("earlier milestones marked done", trk["steps"][0]["done"] and trk["steps"][1]["done"])
    check("a current step is highlighted", any(s["current"] for s in trk["steps"]))
    check("tracking knows the pickup place", trk["from_place"] is not None)
    check("tracking exposes navigation (route + maps link)",
          "nav_url" in trk and "from_coord" in trk and "to_place" in trk)
    check("tracking estimates an ETA", trk["eta"] is not None)
    check("buyer sees the delivery code out-for-delivery", bool(trk.get("delivery_code")))
    trk_s = client.get(f"/api/orders/{order_id}/tracking", headers=hdr(farmer)).json()
    check("seller does not see the delivery code", "delivery_code" not in trk_s)

    # Live courier tracking: the courier app shares GPS; the buyer watches it live.
    r = client.post(f"/api/transport/orders/{order_id}/location", headers=hdr(transport),
                    json={"lat": 16.3, "lng": 80.45})
    check("courier posts live location", r.json().get("ok") is True)
    check("bad coordinates rejected",
          client.post(f"/api/transport/orders/{order_id}/location", headers=hdr(transport),
                      json={"lat": 999, "lng": 0}).status_code == 400)
    check("buyer cannot post courier location",
          client.post(f"/api/transport/orders/{order_id}/location", headers=hdr(buyer),
                      json={"lat": 16.3, "lng": 80.4}).status_code == 403)
    trk_live = client.get(f"/api/orders/{order_id}/tracking", headers=hdr(buyer)).json()
    check("tracking shows the live courier position",
          bool(trk_live.get("courier_location")) and trk_live["courier_location"]["lat"] == 16.3)
    check("tracking computes courier distance to destination",
          trk_live["courier_location"].get("distance_km") is not None)
    check("tracking gives a live ETA in minutes",
          trk_live["courier_location"].get("eta_minutes") is not None)
    # Persisted GPS trail: real movement adds a breadcrumb; a near-duplicate ping
    # is throttled out. Visible to the order's buyer (a party to the order).
    client.post(f"/api/transport/orders/{order_id}/location", headers=hdr(transport),
                json={"lat": 16.5, "lng": 80.6})   # moved far -> new trail point
    hist1 = client.get(f"/api/orders/{order_id}/location-history", headers=hdr(buyer)).json()
    check("location history records the courier trail", len(hist1["points"]) >= 2)
    n_before = len(hist1["points"])
    client.post(f"/api/transport/orders/{order_id}/location", headers=hdr(transport),
                json={"lat": 16.5, "lng": 80.6})   # near-duplicate -> throttled
    hist2 = client.get(f"/api/orders/{order_id}/location-history", headers=hdr(buyer)).json()
    check("near-duplicate pings are throttled out of the trail", len(hist2["points"]) == n_before)
    check("trail is oldest-first with timestamps",
          bool(hist2["points"][0].get("at")) and hist2["points"][-1]["lat"] == 16.5)
    # The transport partner can open the order + its tracking (shared delivery
    # pool) — they are neither buyer, seller, nor office staff.
    check("transport partner can view the order detail",
          client.get(f"/api/orders/{order_id}", headers=hdr(transport)).status_code == 200)
    trk_t = client.get(f"/api/orders/{order_id}/tracking", headers=hdr(transport))
    check("transport partner can view live tracking", trk_t.status_code == 200)
    # Drive the courier onto the delivery address -> buyer gets a 'nearby' ping.
    to_coord = trk_live.get("to_coord")
    if to_coord:
        rn = client.post(f"/api/transport/orders/{order_id}/location", headers=hdr(transport),
                         json={"lat": to_coord["lat"], "lng": to_coord["lng"]}).json()
        check("courier-nearby distance computed at the door",
              rn.get("distance_km") is not None and rn["distance_km"] <= 2)
        bnotes = client.get("/api/auth/notifications", headers=hdr(buyer)).json()
        check("buyer pinged that the courier is nearby",
              any("nearby" in (str(n.get("title", "")) + str(n.get("body", ""))).lower() for n in bnotes))

    r = client.post(f"/api/orders/{order_id}/shipment/event", headers=hdr(transport),
                    json={"event": "delivered"})
    check("shipment delivered", r.json()["order"]["status"] == "delivered_pending_acceptance")
    trk = client.get(f"/api/orders/{order_id}/tracking", headers=hdr(buyer)).json()
    check("all milestones done after delivery", all(s["done"] for s in trk["steps"]))
    check("delivered tracking reports proof + actual time",
          trk.get("proof") is not None and trk["eta_basis"] == "delivered")

    r = client.post(f"/api/orders/{order_id}/acceptance", headers=hdr(buyer))
    check("buyer accepts delivery -> settled", r.json()["status"] == "settled")

    relisting = client.get(f"/api/listings/{listing['id']}").json()
    check("reserved released, 500 kg sold", relisting["sold_qty"] == "500.000"
          and relisting["reserved_qty"] == "0.000")

    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger still balanced after settlement", acct["balanced"] is True)
    check("seller_payable cleared to 0", acct["accounts"].get("seller_payable") == "0.00")

    print("\n== Transport earnings + payout (delivery partner) ==")
    te = client.get("/api/transport/earnings", headers=hdr(transport)).json()
    check("settlement accrued a transport payout",
          te["trip_count"] >= 1 and float(te["pending_total"]) > 0)
    check("transport earnings lists the settled trip",
          any(t["public_id"] for t in te["trips"]))
    check("transport earnings CSV served",
          client.get("/api/transport/earnings.csv", headers=hdr(transport)).status_code == 200)

    print("\n== Ratings & reviews + earnings ==")
    r = client.post("/api/reviews", headers=hdr(buyer), json={
        "order_id": order_id, "subject_type": "farmer", "rating": 5, "comment": "Great quality, clean grain."})
    check("buyer reviews farmer", r.status_code == 201 and r.json()["rating"] == 5)
    r = client.post("/api/reviews", headers=hdr(buyer), json={
        "order_id": order_id, "subject_type": "courier", "rating": 4, "comment": "On time."})
    check("buyer reviews courier", r.status_code == 201)
    # Non-buyer cannot review.
    r = client.post("/api/reviews", headers=hdr(agent), json={
        "order_id": order_id, "subject_type": "farmer", "rating": 1})
    check("non-buyer cannot review", r.status_code == 403)
    # Seller rating appears on their listings.
    lst = client.get(f"/api/listings/{listing['id']}").json()
    check("seller rating shows on listing", lst["seller_rating"] == 5.0 and lst["seller_rating_count"] >= 1)
    # Buyer-trust: rating surfaces where a buyer browses/decides, not just on the raw listing.
    pcards = client.get("/api/listings/products").json()
    pcard = next((p for p in pcards if p["commodity_id"] == paddy["id"]), None)
    check("product card carries seller rating", pcard is not None
          and pcard.get("seller_rating") is not None and pcard["seller_rating_count"] >= 1)
    # Buyers can rank + filter the marketplace grid by seller rating.
    rated_sorted = client.get("/api/listings/products", params={"sort": "rating"}).json()
    rvals = [p["seller_rating"] for p in rated_sorted if p["seller_rating"] is not None]
    check("rating sort returns highest-rated first", rvals == sorted(rvals, reverse=True))
    check("rating sort puts unrated products last",
          all(p["seller_rating"] is not None for p in rated_sorted[:len(rvals)]))
    hi = client.get("/api/listings/products", params={"min_rating": 4}).json()
    check("min_rating filter keeps only 4-star-plus products",
          all((p["seller_rating"] or 0) >= 4 for p in hi) and any(p["commodity_id"] == paddy["id"] for p in hi))
    prod2 = client.get(f"/api/listings/products/{paddy['id']}").json()
    check("product detail exposes aggregate seller rating",
          prod2.get("seller_rating") is not None and prod2["seller_rating_count"] >= 1)
    check("product detail offerings carry per-seller rating",
          any(o.get("seller_rating") == 5.0 for o in prod2["offerings"]))
    # Review depth: actual comments surface at the decision point, sellers sortable by rating.
    check("product detail offering carries latest review comment",
          any((o.get("top_review") or {}).get("comment") for o in prod2["offerings"]))
    rev = client.get("/api/reviews", params={
        "subject_type": "farmer", "subject_id": lst["seller"]["id"]}).json()
    check("public reviews list returns written comments",
          any(r.get("comment") for r in rev["reviews"]))
    disc = client.get("/api/listings/discovery").json()
    check("discovery featured cards expose rating field",
          all("seller_rating" in p for p in disc["featured"]))
    check("discovery fresh cards expose rating field",
          all("seller_rating" in f for f in disc["fresh"]))
    # Farmer earnings statement.
    earn = client.get("/api/auth/me/earnings", headers=hdr(farmer)).json()
    check("earnings statement totals present", float(earn["totals"]["net"]) > 0)
    check("earnings lists settled order", any(o["order_public_id"] == oj["public_id"] for o in earn["orders"]))

    print("\n== Alerting (notifications) ==")
    notes = client.get("/api/auth/notifications", headers=hdr(farmer)).json()
    titles = " ".join(n["title"] for n in notes)
    check("seller alerted on new offer", "New offer received" in titles)
    check("seller alerted on payment", "Payment received" in titles)
    check("seller alerted on settlement", "paid" in titles.lower())
    unread = sum(1 for n in notes if not n["read_at"])
    check("farmer has unread alerts", unread > 0)
    client.post("/api/auth/notifications/read", headers=hdr(farmer))
    notes2 = client.get("/api/auth/notifications", headers=hdr(farmer)).json()
    check("mark-read clears unread", all(n["read_at"] for n in notes2))

    print("\n== Onboarding + payment/SMS sandbox ==")
    # A new farmer onboards: completes profile + submits KYC.
    newf = login(client, "919000000031", role="farmer", name="New Farmer")
    r = client.patch("/api/auth/me", headers=hdr(newf), json={
        "village": "Peddapuram", "mandal_id": mandal_id, "submit_kyc": True})
    check("onboarding sets profile complete", r.json().get("onboarding_complete") is True)
    mej = client.get("/api/auth/me", headers=hdr(newf)).json()
    check("onboarding saved village + KYC pending",
          mej["farmer"]["village"] == "Peddapuram" and mej["farmer"]["verification_status"] == "pending")

    # Government photo-ID proof for identity verification (add -> list -> remove).
    ip = client.post("/api/auth/me/id-proof", headers=hdr(newf),
                     json={"object_key": "sample/aadhaar-front.jpg", "doc_type": "aadhaar"})
    check("id-proof upload recorded", ip.status_code == 200 and len(ip.json()["id_documents"]) == 1)
    check("id-proof exposes a viewable url + type",
          ip.json()["id_documents"][0]["doc_type"] == "aadhaar"
          and ip.json()["id_documents"][0]["url"])
    rp = client.request("DELETE", "/api/auth/me/id-proof", headers=hdr(newf),
                        json={"object_key": "sample/aadhaar-front.jpg"})
    check("id-proof removal clears the document",
          rp.status_code == 200 and len(rp.json()["id_documents"]) == 0)

    # PRIVATE KYC media: an ID doc must not be reachable at a public URL — only
    # through a signed, expiring /media/secure link bound to that exact file.
    pm = client.post("/api/media/upload", headers=hdr(newf),
                     files={"file": ("id.png", b"\x89PNG\r\n\x1a\n" + b"0" * 48, "image/png")},
                     data={"private": "true"})
    check("private upload accepted", pm.status_code == 200)
    pkey = pm.json()["object_key"]
    if pkey.startswith("priv/"):  # local-disk pilot path (Cloudinary returns an https url)
        check("private file refused by the public media route",
              client.get(f"/api/media/file/{pkey}").status_code == 403)
        ipp = client.post("/api/auth/me/id-proof", headers=hdr(newf),
                          json={"object_key": pkey, "doc_type": "pan"})
        doc = next(d for d in ipp.json()["id_documents"] if d["object_key"] == pkey)
        check("ID doc exposes a signed /media/secure link", "/media/secure/" in (doc["url"] or ""))
        from urllib.parse import parse_qs, urlparse
        tok = parse_qs(urlparse(doc["url"]).query).get("token", [""])[0]
        check("signed link serves the private file",
              client.get(f"/api/media/secure/{pkey}", params={"token": tok}).status_code == 200)
        check("secure route rejects a bad token",
              client.get(f"/api/media/secure/{pkey}", params={"token": "nope"}).status_code == 403)
        check("secure route rejects a missing token",
              client.get(f"/api/media/secure/{pkey}").status_code == 403)
        # Clean up so it doesn't affect later id_documents assertions.
        client.request("DELETE", "/api/auth/me/id-proof", headers=hdr(newf),
                       json={"object_key": pkey})

    # Profile photo can be cleared by sending an empty avatar key.
    client.patch("/api/auth/me", headers=hdr(newf), json={"avatar_object_key": "sample/x.jpg"})
    cleared = client.patch("/api/auth/me", headers=hdr(newf), json={"avatar_object_key": ""}).json()
    check("avatar can be removed", cleared.get("avatar_url") is None)

    # SMS OTP via 2Factor.in: delivers our code through 2Factor's pre-approved OTP
    # template (no DLT on our side). Stub httpx so no real SMS is sent.
    from app.services import sms as _sms
    from app.core.config import settings as _st
    _save = (_st.sms_provider, _st.sms_api_key, _st.twofactor_template_name, _sms.httpx.get)
    try:
        _st.sms_provider, _st.sms_api_key, _st.twofactor_template_name = "2factor", "KEYXYZ", ""
        cap = {}

        class _R:
            status_code = 200; text = '{"Status":"Success"}'
            def json(self):  # noqa: D401
                return {"Status": "Success", "Details": "sid"}
        _sms.httpx.get = lambda url, **kw: (cap.__setitem__("url", url), _R())[1]
        ok = _sms.send_otp("+919876543210", "4321")
        check("2factor OTP send returns ok", ok is True)
        check("2factor OTP builds the correct URL (10-digit, code in path)",
              cap.get("url") == "https://2factor.in/API/V1/KEYXYZ/SMS/9876543210/4321")

        class _E:
            status_code = 200; text = '{"Status":"Error"}'
            def json(self):
                return {"Status": "Error", "Details": "Invalid Key"}
        _sms.httpx.get = lambda url, **kw: _E()
        check("2factor failure fails safe (returns False, no raise)",
              _sms.send_otp("919876543210", "1") is False)
    finally:
        _st.sms_provider, _st.sms_api_key, _st.twofactor_template_name, _sms.httpx.get = _save

    # Payment intent for an order.
    pi = client.get(f"/api/payments/intent/{order_id}", headers=hdr(buyer)).json()
    check("payment intent created", pi["reference"].startswith("intent_"))
    # Signed webhook: bad signature rejected; valid signature reaches the handler.
    from app.services import payments as _pay
    bad = client.post("/api/payments/webhook", content=b'{"type":"payment.succeeded"}',
                      headers={"x-webhook-signature": "deadbeef"})
    check("webhook rejects bad signature", bad.status_code == 401)
    body = b'{"type":"payment.succeeded","data":{"order_public_id":"NOPE","reference":"x"}}'
    good = client.post("/api/payments/webhook", content=body,
                       headers={"x-webhook-signature": _pay.sign(body)})
    check("valid-signature webhook runs (unknown order -> 404)", good.status_code == 404)
    # Razorpay-shaped webhook: X-Razorpay-Signature + {event, payload.payment.entity}.
    rz = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "order_id": "order_test", "notes": {"order_public_id": "NOPE"}}}}}).encode()
    rzr = client.post("/api/payments/webhook", content=rz,
                      headers={"x-razorpay-signature": _pay.sign(rz)})
    check("razorpay-shaped webhook is parsed + verified (unknown order -> 404)",
          rzr.status_code == 404)
    check("razorpay webhook with a bad signature is rejected",
          client.post("/api/payments/webhook", content=rz,
                      headers={"x-razorpay-signature": "nope"}).status_code == 401)

    print("\n== Security hardening (fail-closed money paths + headers) ==")
    from app.core.config import Settings
    import app.services.payments as _paymod
    # Mock in-app pay must be disabled in production, even if PAYMENT_PROVIDER is
    # left at the default "mock" — so a buyer can never self-capture for free.
    check("mock payments disabled in prod by default",
          Settings(dev_mode=False, auth_secret="x").mock_payments_allowed is False)
    check("mock payments allowed in dev",
          Settings(dev_mode=True).mock_payments_allowed is True)
    check("mock payments opt-in works for a deliberate staging demo",
          Settings(dev_mode=False, auth_secret="x",
                   allow_mock_payments=True).mock_payments_allowed is True)
    # The public default webhook secret must be treated as insecure.
    check("default webhook secret flagged insecure",
          Settings(payment_webhook_secret="dev-sandbox-webhook-secret").webhook_secret_secure is False)
    check("a real webhook secret is accepted as secure",
          Settings(payment_webhook_secret="a-strong-random-secret").webhook_secret_secure is True)
    # verify_webhook must fail closed in prod while the secret is still the default,
    # even when the signature matches that default (an attacker knows it).
    _orig_settings = _paymod.settings
    try:
        _paymod.settings = Settings(dev_mode=False, auth_secret="x",
                                    payment_webhook_secret="dev-sandbox-webhook-secret")
        _b = b'{"type":"payment.succeeded","data":{"order_public_id":"NOPE"}}'
        check("webhook fails closed in prod with the default secret",
              _paymod.verify_webhook(_b, _paymod.sign(_b)) is False)
        _paymod.settings = Settings(dev_mode=False, auth_secret="x",
                                    payment_webhook_secret="a-strong-random-secret")
        check("webhook verifies in prod once a real secret is set",
              _paymod.verify_webhook(_b, _paymod.sign(_b)) is True)
    finally:
        _paymod.settings = _orig_settings
    # Purpose-scoped tokens (phone / media / invoice links) must never act as an
    # auth bearer token — they are rejected with 401, not mistaken for a session.
    from app.core import security as _sec
    _ph_tok = _sec.issue_phone_token("919000000001")
    check("a phone-ownership token cannot authenticate (401)",
          client.get("/api/auth/me", headers=hdr(_ph_tok)).status_code == 401)
    _iv_tok = _sec.issue_invoice_token("KS/LAN/TEST/1")
    check("an invoice-link token cannot authenticate (401)",
          client.get("/api/auth/me", headers=hdr(_iv_tok)).status_code == 401)
    # Baseline security response headers on every response.
    _h = client.get("/api/health")
    check("security header: X-Content-Type-Options nosniff",
          _h.headers.get("x-content-type-options") == "nosniff")
    check("security header: X-Frame-Options DENY",
          _h.headers.get("x-frame-options") == "DENY")
    check("security header: Referrer-Policy no-referrer",
          _h.headers.get("referrer-policy") == "no-referrer")

    print("\n== Reorder + admin KYC queue ==")
    r = client.post(f"/api/orders/{order_id}/reorder", headers=hdr(buyer))
    check("buyer reorders -> new offer", r.json().get("reorderable") is True and r.json().get("offer_id"))
    myoffers = client.get("/api/offers", headers=hdr(buyer)).json()
    check("reorder offer appears in buyer's offers", any(o["id"] == r.json()["offer_id"] for o in myoffers))

    # Re-submit an ID proof so the reviewer queue can surface it for review.
    client.post("/api/auth/me/id-proof", headers=hdr(newf),
                json={"object_key": "sample/aadhaar-front.jpg", "doc_type": "aadhaar"})
    q = client.get("/api/admin/kyc", headers=hdr(superadmin)).json()
    check("new farmer appears in KYC queue", any(x["phone"] == "919000000031" for x in q))
    target = next(x for x in q if x["phone"] == "919000000031")
    check("KYC queue surfaces the submitted ID documents for review",
          isinstance(target.get("id_documents"), list)
          and len(target["id_documents"]) == 1
          and target["id_documents"][0].get("url")
          and target["id_documents"][0].get("doc_type") == "aadhaar")
    d = client.post(f"/api/admin/kyc/{target['user_id']}/decision", headers=hdr(superadmin),
                    json={"approve": True})
    check("admin approves KYC", d.json()["verification_status"] == "verified")
    q2 = client.get("/api/admin/kyc", headers=hdr(superadmin)).json()
    check("approved user leaves pending queue", not any(x["user_id"] == target["user_id"] for x in q2))

    print("\n== Pricing admin (draft/simulate/publish) ==")
    r = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin), json={
        "handling_class": "dry_grain", "rate_per_kg": 1.0, "rate_per_km": 10,
        "min_transport_charge": 350, "service_fee_pct": 3, "inspection_fee": 300,
        "packing_fee": 500, "reason": "raise grain rate",
    })
    check("draft created", r.status_code == 201)
    draft_id = r.json()["id"]
    sim = client.post(f"/api/admin/pricing-rules/{draft_id}/simulate", headers=hdr(superadmin),
                      json={"product_value": 10000, "billable_kg": 500, "route_km": 40}).json()
    # transport = max(350, 500*1 + 40*10 + 0) = max(350, 900) = 900
    check("simulate transport 900.00", sim["transport_charge"] == "900.00")
    r = client.post(f"/api/admin/pricing-rules/{draft_id}/publish", headers=hdr(superadmin))
    check("rule published", r.json()["status"] == "published")

    # Volume-discount ladder: superadmin configures tiers; a bulk order earns the
    # discount, a small one does not, and the invalid tier is rejected.
    vt = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin), json={
        "rate_per_kg": 0.8, "rate_per_km": 12, "min_transport_charge": 300, "fixed_pickup_fee": 150,
        "seller_commission_pct": 0.7, "service_fee_pct": 3, "inspection_fee": 300, "packing_fee": 500,
        "tax_pct": 18, "volume_tiers": [{"min_kg": 100, "discount_pct": 5}, {"min_kg": 2000, "discount_pct": 20}],
        "reason": "add volume ladder"})
    check("draft accepts a superadmin-set volume ladder",
          vt.status_code == 201 and len(vt.json()["volume_tiers"]) == 2)
    vt_id = vt.json()["id"]
    big = client.post(f"/api/admin/pricing-rules/{vt_id}/simulate", headers=hdr(superadmin),
                      json={"product_value": 46000, "billable_kg": 2000, "route_km": 60}).json()
    check("bulk order earns the top tier (20%) off the product",
          big["volume_discount_pct"] == "20" and big["volume_discount"] == "9200.00"
          and big["net_product_value"] == "36800.00")
    expect = (float(big["net_product_value"]) + float(big["packing_fee"]) + float(big["inspection_fee"])
              + float(big["transport_charge"]) + float(big["service_fee"]) + float(big["tax"]))
    check("buyer total reflects the discounted (net) product price",
          abs(float(big["buyer_total"]) - expect) < 0.01)
    small = client.post(f"/api/admin/pricing-rules/{vt_id}/simulate", headers=hdr(superadmin),
                        json={"product_value": 990, "billable_kg": 10, "route_km": 60}).json()
    check("a small order gets no volume discount",
          small["volume_discount_pct"] == "0" and small["net_product_value"] == "990.00")
    bad = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin),
                      json={"volume_tiers": [{"min_kg": 100, "discount_pct": 150}]})
    check("pricing draft rejects a tier discount over 100% (422)", bad.status_code == 422)

    # Pricing drafts with impossible values are rejected before they can price orders.
    r = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin),
                    json={"rate_per_kg": -1})
    check("pricing draft rejects a negative rate (422)", r.status_code == 422)
    r = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin),
                    json={"seller_commission_pct": 150})
    check("pricing draft rejects commission over 100% (422)", r.status_code == 422)
    r = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin),
                    json={"min_transport_charge": 300, "max_transport_charge": 100})
    check("pricing draft rejects a cap below the floor (422)", r.status_code == 422)

    print("\n== Guardrails ==")
    # Non-superadmin cannot create pricing rules.
    r = client.post("/api/admin/pricing-rules/draft", headers=hdr(buyer), json={"rate_per_kg": 1})
    check("buyer blocked from pricing admin", r.status_code == 403)
    # Confirmed/settled order keeps its snapshotted rule version (not repriced).
    oj = client.get(f"/api/orders/{order_id}", headers=hdr(buyer)).json()
    check("settled order kept rule version 1", oj["quote"]["rule_version"] == 1)

    print("\n== RFQ-initiated negotiation (buyer posts, seller offers in) ==")
    r = client.post("/api/rfqs", headers=hdr(buyer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id,
        "requested_qty": 200, "target_price": 23, "destination_mandal_id": mandal_id,
    })
    check("buyer creates RFQ", r.status_code == 201)
    # Single login: a farmer shops too — they can post a buyer RFQ with the same account.
    rf = client.post("/api/rfqs", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id,
        "requested_qty": 50, "target_price": 24, "destination_mandal_id": mandal_id,
    })
    check("farmer can post a buyer RFQ (one login, sells + buys)", rf.status_code == 201)
    rfq = r.json()
    check("RFQ starts open", rfq["status"] == "open")

    # Seller browses open RFQs and offers in.
    open_rfqs = client.get("/api/rfqs", params={"commodity_id": paddy["id"]}).json()
    check("RFQ appears in seller search", any(x["id"] == rfq["id"] for x in open_rfqs))

    # A buyer cannot offer into an RFQ (seller-only endpoint).
    r = client.post(f"/api/rfqs/{rfq['id']}/offers", headers=hdr(buyer),
                    json={"price_per_unit": 24, "quantity": 200})
    check("buyer blocked from offering into RFQ", r.status_code == 403)

    r = client.post(f"/api/rfqs/{rfq['id']}/offers", headers=hdr(farmer),
                    json={"price_per_unit": 24, "quantity": 200})
    check("seller offers into RFQ", r.status_code == 201)
    rfq_offer = r.json()
    check("RFQ offer proposed by seller", rfq_offer["versions"][0]["proposer_role"] == "seller")

    # Seller cannot accept their own proposal; buyer accepts.
    r = client.post(f"/api/offers/{rfq_offer['id']}/accept", headers=hdr(farmer))
    check("seller cannot accept own RFQ offer", r.status_code == 409)
    r = client.post(f"/api/offers/{rfq_offer['id']}/accept", headers=hdr(buyer))
    check("buyer accepts RFQ offer", r.status_code == 200)
    rfq_order = r.json()["order"]
    rfq_order_id = rfq_order["id"]
    check("RFQ order has commodity snapshot", rfq_order["accepted_terms"]["commodity_id"] == paddy["id"])

    rfq_now = client.get(f"/api/rfqs/{rfq['id']}").json()
    check("RFQ marked matched after accept", rfq_now["status"] == "matched")

    # --- Enhanced RFQ: price range, source areas, comment thread, escalation ---
    er = client.post("/api/rfqs", headers=hdr(buyer), json={
        "commodity_id": paddy["id"], "requested_qty": 100,
        "price_min": 20, "price_max": 26, "source_mandal_ids": [mandal_id],
        "needed_by": "2027-01-15", "note": "Need clean, dry paddy."})
    check("RFQ accepts a price range + source areas + needed-by date",
          er.status_code == 201 and er.json()["price_min"] == "20.00"
          and er.json()["price_max"] == "26.00" and er.json()["source_mandal_ids"] == [mandal_id]
          and er.json()["needed_by"] == "2027-01-15")
    erid = er.json()["id"]
    thread = client.get(f"/api/rfqs/{erid}/comments", headers=hdr(buyer)).json()
    check("request thread has a system entry + the buyer's note",
          any(c["is_system"] for c in thread) and any(c["body"] == "Need clean, dry paddy." for c in thread))
    check("farmer can comment on a request",
          client.post(f"/api/rfqs/{erid}/comments", headers=hdr(farmer),
                      json={"body": "I can supply 100 kg."}).status_code == 201)
    client.post(f"/api/rfqs/{erid}/offers", headers=hdr(farmer),
                json={"price_per_unit": 24, "quantity": 100})
    thread2 = client.get(f"/api/rfqs/{erid}/comments", headers=hdr(farmer)).json()
    check("an offer is recorded on the request thread",
          any(c["is_system"] and "offered" in c["body"] for c in thread2))
    other = login(client, "919000000091", role="buyer_business", name="Other Biz")
    check("a non-participant buyer cannot read another's request thread",
          client.get(f"/api/rfqs/{erid}/comments", headers=hdr(other)).status_code == 403)
    # Escalation: backdate an untouched request, then run the scheduler job.
    esc = client.post("/api/rfqs", headers=hdr(buyer), json={
        "commodity_id": paddy["id"], "requested_qty": 30, "source_mandal_ids": [mandal_id]}).json()
    from datetime import datetime as _dt
    from datetime import timedelta as _td
    from datetime import timezone as _tz

    from app.core.database import SessionLocal
    from app.models.marketplace import RFQ as _RFQ
    from app.services.scheduler import escalate_stale_rfqs
    _db = SessionLocal()
    try:
        _db.get(_RFQ, esc["id"]).created_at = _dt.now(_tz.utc) - _td(hours=48)
        _db.commit()
        n_esc = escalate_stale_rfqs(_db)
    finally:
        _db.close()
    check("a stale request escalates to agents", n_esc >= 1)
    check("the escalated request is flagged",
          client.get(f"/api/rfqs/{esc['id']}").json()["escalated"] is True)

    # --- Barcode bag tracking: generate, scan through stages, validate, track ---
    bags = client.post(f"/api/orders/{rfq_order_id}/bags", headers=hdr(agent),
                       json={"count": 3, "weights": [50, 50, 100]})
    check("agent generates bags for an order", bags.status_code == 201 and len(bags.json()) == 3)
    blist = bags.json()
    bc0 = blist[0]["bag_code"]
    check("bag code is AGRI-{order}-BAG-NN", bc0 == f"AGRI-{rfq_order_id}-BAG-01")
    check("bag generation is idempotent",
          len(client.post(f"/api/orders/{rfq_order_id}/bags", headers=hdr(agent),
                          json={"count": 9}).json()) == 3)
    check("out-of-sequence scan is blocked (deliver before pickup)",
          client.post("/api/bags/scan", headers=hdr(transport),
                      json={"bag_code": bc0, "stage": "delivery"}).status_code == 409)
    check("invalid barcode rejected",
          client.post("/api/bags/scan", headers=hdr(agent),
                      json={"bag_code": "AGRI-999999-BAG-99", "stage": "pickup"}).status_code == 404)
    check("wrong role for a stage is blocked (transporter can't do pickup)",
          client.post("/api/bags/scan", headers=hdr(transport),
                      json={"bag_code": bc0, "stage": "pickup"}).status_code == 403)
    sp = client.post("/api/bags/scan", headers=hdr(agent),
                     json={"bag_code": bc0, "stage": "pickup", "lat": 16.2, "lng": 80.6})
    check("agent scans pickup -> picked_up", sp.status_code == 200 and sp.json()["bag"]["status"] == "picked_up")
    check("duplicate scan is blocked",
          client.post("/api/bags/scan", headers=hdr(agent),
                      json={"bag_code": bc0, "stage": "pickup"}).status_code == 409)
    check("leader scans collection -> at_collection",
          client.post("/api/bags/scan", headers=hdr(manager),
                      json={"bag_code": bc0, "stage": "collection"}).json()["bag"]["status"] == "at_collection")
    check("transporter scans loading -> in_transit",
          client.post("/api/bags/scan", headers=hdr(transport),
                      json={"bag_code": bc0, "stage": "loading"}).json()["bag"]["status"] == "in_transit")
    check("transporter scans delivery -> delivered",
          client.post("/api/bags/scan", headers=hdr(transport),
                      json={"bag_code": bc0, "stage": "delivery"}).json()["bag"]["status"] == "delivered")
    det = client.get(f"/api/bags/{bc0}", headers=hdr(agent)).json()
    check("bag detail shows the full scan history", len(det["scans"]) >= 4)
    pub = client.get(f"/api/track/{bc0}")
    check("public track works without auth and hides farmer PII",
          pub.status_code == 200 and len(pub.json()["ladder"]) == 5
          and "farmer_name" not in pub.json() and pub.json()["status"] == "delivered")
    check("superadmin can audit bags",
          any(b["bag_code"] == bc0 for b in client.get("/api/bags", headers=hdr(superadmin)).json()))
    check("bag stats expose a delivered count",
          client.get("/api/bags/stats", headers=hdr(superadmin)).json()["delivered"] >= 1)
    corr = client.post(f"/api/bags/{blist[1]['bag_code']}/correct", headers=hdr(superadmin),
                       json={"to_status": "delivered", "reason": "scan failed at gate"})
    check("superadmin can manually correct a bag status",
          corr.status_code == 200 and corr.json()["status"] == "delivered")
    check("non-superadmin cannot correct a bag",
          client.post(f"/api/bags/{blist[2]['bag_code']}/correct", headers=hdr(manager),
                      json={"to_status": "delivered", "reason": "x"}).status_code == 403)
    cs = client.get("/api/bags/collection-summary", headers=hdr(manager)).json()
    check("collection summary flags a mismatch (expected vs arrived)",
          isinstance(cs, list) and any(r["mismatch"] for r in cs))
    # Profile: address + farm fields + masked KYC.
    pm = client.patch("/api/auth/me", headers=hdr(farmer), json={
        "district": "Guntur", "pincode": "522201", "farm_size": 5, "crops_grown": ["Paddy"],
        "soil_type": "Black", "irrigation_type": "Canal", "experience_years": 10,
        "aadhaar": "999988887777"})
    check("patch_me saves address + farm fields", pm.status_code == 200)
    me2 = client.get("/api/auth/me", headers=hdr(farmer)).json()
    check("me exposes farm fields + masked aadhaar + district",
          me2["farmer"]["farm_size"] == "5.00" and (me2.get("aadhaar_masked") or "").endswith("7777")
          and me2["district"] == "Guntur")

    # The RFQ-based order (no listing) still runs the full lifecycle & prices.
    client.post(f"/api/orders/{rfq_order_id}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
    client.post(f"/api/agent/orders/{rfq_order_id}/inspection", headers=hdr(agent),
                json={"gross_weight": 200, "tare_weight": 0, "outcome": "pass"})
    client.post(f"/api/orders/{rfq_order_id}/buyer-approve", headers=hdr(buyer))
    # Checkout with a saved delivery address: the server resolves the destination
    # mandal from it and persists the street line for the courier. No route_km ->
    # the server computes distance from mandal coordinates.
    chk_addr = client.post("/api/auth/addresses", headers=hdr(buyer),
                           json={"label": "Shop", "mandal_id": mandal_id,
                                 "address_line": "12-3-45 Market Rd"}).json()
    r = client.post(f"/api/orders/{rfq_order_id}/confirm-quote", headers=hdr(buyer),
                    json={"address_id": chk_addr["id"]})
    rq = r.json()["quote"]
    check("RFQ order prices without a listing", r.json()["status"] == "payment_pending"
          and rq["product_value"] == "4800.00")  # 24 * 200
    check("RFQ route_km auto-computed", rq.get("route_km_source") in ("haversine", "default"))
    terms_after = r.json()["accepted_terms"]
    check("checkout persists delivery destination from saved address",
          terms_after.get("destination_mandal_id") == mandal_id
          and terms_after.get("delivery_address_line") == "12-3-45 Market Rd")
    trk = client.get(f"/api/orders/{rfq_order_id}/tracking", headers=hdr(buyer)).json()
    check("tracking surfaces the delivery address line + label",
          trk.get("to_address_line") == "12-3-45 Market Rd" and trk.get("to_label") == "Shop")
    r = client.post(f"/api/orders/{rfq_order_id}/pay",
                    headers={**hdr(buyer), "Idempotency-Key": "rfq-pay-1"})
    check("RFQ order paid", r.json()["status"] == "paid")

    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger balanced across both orders", acct["balanced"] is True)

    print("\n== Superadmin GMV reports ==")
    rep = client.get("/api/admin/reports", headers=hdr(superadmin)).json()
    check("report has total GMV", float(rep["total_gmv"]) > 0)
    check("report breaks down by commodity", len(rep["by_commodity"]) >= 1)
    check("report breaks down by state", len(rep["by_state"]) >= 1)

    print("\n== Dashboard trend charts (admin GMV series + role-tailored trend) ==")
    # Admin GMV series: one zero-filled point per day, staff-only, days bounded 7..180.
    gs = client.get("/api/admin/gmv-series", headers=hdr(superadmin)).json()
    check("gmv-series defaults to 30 zero-filled daily points",
          gs["days"] == 30 and len(gs["series"]) == 30
          and all({"date", "gmv", "orders"} <= set(p) for p in gs["series"]))
    check("gmv-series captures the paid trades in the window",
          sum(p["orders"] for p in gs["series"]) > 0
          and sum(float(p["gmv"]) for p in gs["series"]) > 0)
    gs14 = client.get("/api/admin/gmv-series?days=14", headers=hdr(superadmin)).json()
    check("gmv-series honours the days param", gs14["days"] == 14 and len(gs14["series"]) == 14)
    check("gmv-series rejects out-of-range days",
          client.get("/api/admin/gmv-series?days=5", headers=hdr(superadmin)).status_code == 422
          and client.get("/api/admin/gmv-series?days=500", headers=hdr(superadmin)).status_code == 422)
    check("gmv-series is staff-only",
          client.get("/api/admin/gmv-series", headers=hdr(farmer)).status_code in (401, 403))

    # Role-tailored dashboard trend: each role gets its own metric + zero-filled series.
    def _trend(tok):
        return client.get("/api/dashboard/trend", headers=hdr(tok)).json()
    ft = _trend(farmer)
    check("farmer trend reports sales with a non-empty series",
          ft["metric"] == "sales" and ft["unit"] == "₹"
          and len(ft["series"]) == 30 and sum(p["value"] for p in ft["series"]) > 0)
    check("buyer trend reports spend", _trend(buyer)["metric"] == "spend")
    agt = _trend(agent)
    check("field-agent trend reports orders handled",
          agt["metric"] == "handled" and agt["unit"] == "")
    check("staff trend reports platform GMV", _trend(superadmin)["metric"] == "gmv")
    tt = _trend(transport)
    check("transport has no single-measure trend", tt["metric"] is None and tt["series"] is None)
    clamp_lo = client.get("/api/dashboard/trend?days=1", headers=hdr(superadmin)).json()
    clamp_hi = client.get("/api/dashboard/trend?days=999", headers=hdr(superadmin)).json()
    check("dashboard trend clamps days to 7..180",
          len(clamp_lo["series"]) == 7 and len(clamp_hi["series"]) == 180)

    print("\n== Market prices (today's govt prices, all-India, product-wise) ==")
    mp = client.get("/api/market-prices").json()
    check("market prices seeded", len(mp) > 0 and "disclaimer" in mp[0] and "state" in mp[0])
    pc = client.get("/api/market-prices/commodities").json()
    check("priced commodities list has market/state counts",
          any(c["commodity"] == "Paddy" and c["market_count"] >= 2 and c["state_count"] >= 2 for c in pc))
    check("priced commodities carry a category (for filtering)",
          all("category" in c for c in pc)
          and any(c["commodity"] == "Paddy" and c["category"] == "cereal" for c in pc))
    ai = client.get("/api/market-prices/all-india", params={"commodity": "Paddy"}).json()
    check("all-India price view groups a commodity by state",
          ai["commodity"] == "Paddy" and len(ai["states"]) >= 2 and ai["modal_avg"] is not None)
    filtered = client.get("/api/market-prices", params={"commodity": "Paddy", "state": "Punjab"}).json()
    check("prices filter by commodity + state",
          len(filtered) >= 1 and all(p["state"] == "Punjab" and p["commodity"] == "Paddy" for p in filtered))
    # Mandi-price anchor (sell form): national modal per kg for a commodity.
    ref = client.get("/api/market-prices/reference", params={"commodity": "Paddy"}).json()
    check("mandi reference gives a per-kg modal for the sell form",
          ref["available"] is True and float(ref["modal_per_kg"]) == 22.5 and ref["market_count"] == 5)
    check("mandi reference is graceful for an unpriced commodity",
          client.get("/api/market-prices/reference", params={"commodity": "Nonesuch"}).json()["available"] is False)
    check("mandi reference defaults to the national median (basis national)",
          ref["basis"] == "national")
    # State-preferred anchoring: a state that reports Paddy uses its own median
    # (Andhra Pradesh = Guntur 2300 -> 23.0/kg), not the national 22.5.
    ap = client.get("/api/market-prices/reference",
                    params={"commodity": "Paddy", "state": "Andhra Pradesh"}).json()
    check("mandi reference prefers the listing's state when it reports the commodity",
          ap["available"] is True and ap["basis"] == "state"
          and ap["scope_state"] == "Andhra Pradesh" and float(ap["modal_per_kg"]) == 23.0)
    # A state with no Paddy rows falls back to the national median.
    kl = client.get("/api/market-prices/reference",
                    params={"commodity": "Paddy", "state": "Kerala"}).json()
    check("mandi reference falls back to national when the state has no rows",
          kl["basis"] == "national" and float(kl["modal_per_kg"]) == 22.5)
    # mandal_id resolves to its state server-side and anchors well-formed.
    mref = client.get("/api/market-prices/reference",
                      params={"commodity": "Paddy", "mandal_id": mandal_id}).json()
    check("mandi reference resolves a mandal_id to its state",
          mref["available"] is True and mref["basis"] in ("state", "national")
          and (mref["basis"] != "state" or mref["scope_state"]))

    print("\n== Market price feed (data.gov.in / AGMARKNET) ==")
    # Unconfigured by default: the admin refresh reports "not configured" cleanly.
    rf = client.post("/api/admin/prices/refresh", headers=hdr(superadmin)).json()
    check("refresh reports not-configured when no feed key", rf.get("configured") is False)
    check("refresh is superadmin-only",
          client.post("/api/admin/prices/refresh", headers=hdr(farmer)).status_code == 403)
    # Exercise the parse/upsert path directly with a synthetic AGMARKNET payload.
    from app.core.database import SessionLocal  # noqa: E402
    from app.services import prices_feed  # noqa: E402
    _db = SessionLocal()
    try:
        res = prices_feed.refresh_prices(_db, records=[
            {"state": "Kerala", "market": "Kochi", "commodity": "Black Pepper",
             "variety": "Garbled", "min_price": "60000", "max_price": "66000",
             "modal_price": "63000", "arrival_date": "2026-11-11"},
            {"state": "Kerala", "market": "Kochi", "commodity": "Black Pepper",
             "variety": "Garbled", "min_price": "61000", "max_price": "67000",
             "modal_price": "64000", "arrival_date": "2026-11-12"},  # same key -> update
            {"commodity": "", "market": "", "modal_price": None},  # unusable -> skipped
        ])
        _db.commit()
    finally:
        _db.close()
    check("feed parses + upserts valid rows, skips junk", res["parsed"] == 2 and res["new"] == 1)
    check("feed is idempotent on a repeated key (1 new row, not 2)", res["upserted"] == 2)
    pepper = client.get("/api/market-prices", params={"commodity": "Black Pepper"}).json()
    check("upserted feed row is served + latest price wins",
          len(pepper) == 1 and pepper[0]["modal_price"] == "64000.00"
          and pepper[0]["source_name"] == prices_feed.SOURCE_NAME)
    _db2 = SessionLocal()
    try:
        check("live refresh not due when provider unconfigured", prices_feed.is_refresh_due(_db2) is False)
    finally:
        _db2.close()
    # Opportunistic page-load refresh: safe no-op when the feed is unconfigured
    # (must not raise and must not record an attempt), and the prices endpoints
    # still serve normally with the BackgroundTasks hook wired in.
    _before_attempt = prices_feed._last_attempt_monotonic
    prices_feed.maybe_refresh_in_background()
    check("background price refresh no-ops when feed unconfigured",
          prices_feed._last_attempt_monotonic == _before_attempt)
    check("prices endpoints serve with background-refresh hook wired",
          isinstance(client.get("/api/market-prices/commodities").json(), list)
          and isinstance(client.get("/api/market-prices").json(), list))
    sr = client.post("/api/admin/scheduler/run", headers=hdr(superadmin)).json()
    check("scheduler run reports prices + meeting-reminder keys",
          all(k in sr for k in ("digests_sent", "prices_refreshed", "meeting_reminders")))
    st = client.get("/api/admin/prices/status", headers=hdr(superadmin)).json()
    check("price-feed status reports config + counts",
          "configured" in st and st["row_count"] >= 1 and "feed_is_stale" in st
          and "stale_rows" in st)
    # feed-config (for the browser "import from this device" path) is superadmin-only.
    fc = client.get("/api/admin/prices/feed-config", headers=hdr(superadmin))
    check("feed-config returns fetch params to superadmin",
          fc.status_code == 200 and "resource_url" in fc.json() and "api_key" in fc.json())
    check("feed-config is superadmin-only",
          client.get("/api/admin/prices/feed-config", headers=hdr(farmer)).status_code in (401, 403))

    print("\n== Team console (field leader / manager) ==")
    ov = client.get("/api/team/overview", headers=hdr(manager)).json()
    check("team overview lists field agents + pipeline",
          isinstance(ov["agents"], list) and any(a["name"] for a in ov["agents"])
          and isinstance(ov["pipeline"], list))
    check("team overview reports counts",
          "unassigned" in ov and "active_orders" in ov)
    check("non-lead cannot read the team console",
          client.get("/api/team/overview", headers=hdr(farmer)).status_code == 403)

    print("\n== Field-leader targets ==")
    from datetime import date as _date, timedelta as _td  # noqa: E402
    agent_id = client.get("/api/auth/me", headers=hdr(agent)).json()["id"]
    start = (_date.today() - _td(days=1)).isoformat()
    end = (_date.today() + _td(days=1)).isoformat()
    r = client.post("/api/team/targets", headers=hdr(manager), json={
        "agent_id": agent_id, "metric": "inspections", "target_value": 3,
        "period_start": start, "period_end": end, "note": "Weekly goal"})
    check("leader sets a target for an agent", r.status_code == 200)
    tgt = r.json()
    # The agent already completed an inspection earlier today -> progress counts it.
    check("target shows live progress from the agent's inspections",
          tgt["progress"] >= 1 and tgt["target_value"] == 3 and 0 < tgt["pct"] <= 100)
    check("target lists for the leader",
          any(t["id"] == tgt["id"] for t in client.get("/api/team/targets", headers=hdr(manager)).json()))
    check("agent sees their own target",
          any(t["id"] == tgt["id"] for t in client.get("/api/team/my-targets", headers=hdr(agent)).json()))
    check("bad metric rejected",
          client.post("/api/team/targets", headers=hdr(manager), json={
              "agent_id": agent_id, "metric": "bogus", "target_value": 1,
              "period_start": start, "period_end": end}).status_code == 400)
    check("non-lead cannot set targets",
          client.post("/api/team/targets", headers=hdr(farmer), json={
              "agent_id": agent_id, "metric": "inspections", "target_value": 1,
              "period_start": start, "period_end": end}).status_code == 403)
    up = client.patch(f"/api/team/targets/{tgt['id']}", headers=hdr(manager),
                      json={"target_value": 10}).json()
    check("target value updated + pct recomputed", up["target_value"] == 10 and up["pct"] <= 30)

    print("\n== Field-leader meetings ==")
    r = client.post("/api/team/meetings", headers=hdr(manager), json={
        "title": "Mandal weekly sync", "scheduled_at": "2026-11-15T10:00",
        "location": "Guntur office", "agenda": "Targets + pending verifications",
        "attendee_ids": [agent_id]})
    check("leader schedules a meeting", r.status_code == 200)
    mtg = r.json()
    check("meeting records attendees", mtg["attendee_count"] == 1 and mtg["status"] == "scheduled")
    check("meeting lists for the leader",
          any(m["id"] == mtg["id"] for m in client.get("/api/team/meetings", headers=hdr(manager)).json()))
    check("invited agent sees the meeting",
          any(m["id"] == mtg["id"] for m in client.get("/api/team/my-meetings", headers=hdr(agent)).json()))
    check("agent notified of the meeting",
          any(n["object_type"] == "meeting"
              for n in client.get("/api/auth/notifications", headers=hdr(agent)).json()))
    done = client.patch(f"/api/team/meetings/{mtg['id']}", headers=hdr(manager),
                        json={"status": "done", "notes": "All targets reviewed",
                              "attended_ids": [agent_id]}).json()
    check("meeting marked done with minutes",
          done["status"] == "done" and done["notes"] == "All targets reviewed")
    check("non-lead cannot schedule a meeting",
          client.post("/api/team/meetings", headers=hdr(farmer), json={
              "title": "x", "scheduled_at": "2026-11-15T10:00"}).status_code == 403)

    print("\n== Team leaderboard + meeting reminders ==")
    lb = client.get("/api/team/leaderboard", headers=hdr(manager), params={"period": "month"}).json()
    check("leaderboard ranks agents with attainment",
          lb["period"] == "month" and len(lb["rows"]) >= 1 and lb["rows"][0]["rank"] == 1
          and "attainment_pct" in lb["rows"][0])
    row = next((r for r in lb["rows"] if r["agent_id"] == agent_id), None)
    check("leaderboard reflects the agent's inspections + meeting attendance",
          row is not None and row["inspections"] >= 1
          and row["meetings_invited"] >= 1 and row["meetings_attended"] >= 1)
    check("non-lead cannot read the leaderboard",
          client.get("/api/team/leaderboard", headers=hdr(farmer)).status_code == 403)
    check("leaderboard CSV served",
          client.get("/api/team/leaderboard.csv", headers=hdr(manager), params={"period": "month"}).status_code == 200)
    tr = client.get("/api/team/trends", headers=hdr(manager), params={"weeks": 4}).json()
    check("trends returns a weekly activity series",
          len(tr["series"]) == 4 and "inspections" in tr["series"][0] and "orders" in tr["series"][0])

    # Pre-meeting reminders: an imminent meeting reminds its attendees once.
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td3  # noqa: E402
    soon = (_dt.now(_tz.utc) + _td3(hours=2)).isoformat()
    client.post("/api/team/meetings", headers=hdr(manager),
                json={"title": "Imminent sync", "scheduled_at": soon, "attendee_ids": [agent_id]})
    from app.services.scheduler import raise_meeting_reminders  # noqa: E402
    _db3 = SessionLocal()
    try:
        n1 = raise_meeting_reminders(_db3)
        n2 = raise_meeting_reminders(_db3)
    finally:
        _db3.close()
    check("reminder raised for an imminent meeting", n1 >= 1)
    check("reminder is idempotent (reminded once)", n2 == 0)

    print("\n== Support ticket + dispute + proportional refund ==")
    r = client.post("/api/tickets", headers=hdr(buyer), json={
        "subject": "Bag short weight", "body": "Received less than ordered", "issue_type": "quantity",
        "order_id": rfq_order_id,
    })
    check("buyer opens support ticket", r.status_code == 201)
    tickets = client.get("/api/tickets", headers=hdr(buyer)).json()
    check("ticket listed for opener", any(t["id"] == r.json()["id"] for t in tickets))

    # Dispute the paid RFQ order, then finance issues a partial refund.
    r = client.post("/api/disputes", headers=hdr(buyer), json={
        "order_id": rfq_order_id, "issue_type": "quality", "description": "Moisture above agreed spec",
    })
    check("dispute opened -> order disputed", r.status_code == 201)
    dj = client.get(f"/api/orders/{rfq_order_id}", headers=hdr(buyer)).json()
    check("order now disputed", dj["status"] == "disputed")

    r = client.post(f"/api/orders/{rfq_order_id}/refunds",
                    headers={**hdr(superadmin), "Idempotency-Key": "ref-1"},
                    json={"amount": 500, "reason_code": "quality_adjustment"})
    check("partial refund posted", r.json()["order_status"] == "partially_refunded")
    # Idempotent replay.
    r2 = client.post(f"/api/orders/{rfq_order_id}/refunds",
                     headers={**hdr(superadmin), "Idempotency-Key": "ref-1"},
                     json={"amount": 500})
    check("refund idempotent", r2.json().get("duplicate") is True)

    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger still balanced after refund", acct["balanced"] is True)

    print("\n== Dispute resolution with evidence + decision-driven refund ==")
    # Re-open a dispute WITH photo evidence on the (partially refunded) RFQ order.
    r = client.post("/api/disputes", headers=hdr(buyer), json={
        "order_id": rfq_order_id, "issue_type": "quality",
        "description": "Second bag also off-spec",
        "evidence": {"media": ["sample/evidence-1.svg", "sample/evidence-2.svg"]},
    })
    check("dispute with evidence opened", r.status_code == 201)
    ev_dispute_id = r.json()["id"]
    dlist = client.get("/api/disputes", headers=hdr(superadmin)).json()
    mine = next(d for d in dlist if d["id"] == ev_dispute_id)
    check("evidence photos persisted on dispute", len(mine["evidence"].get("media", [])) == 2)
    # A field leader may run the dispute, but moving money (a refund) is finance-only.
    r = client.post(f"/api/disputes/{ev_dispute_id}/decision", headers=hdr(manager),
                    json={"decision": "full_refund", "note": "leader attempt"})
    check("field leader cannot resolve a dispute with a refund", r.status_code == 403)
    # Ops resolves with a FULL refund of the remaining balance via the decision endpoint.
    r = client.post(f"/api/disputes/{ev_dispute_id}/decision", headers=hdr(superadmin),
                    json={"decision": "full_refund", "note": "Lot rejected on re-inspection"})
    check("dispute decision posts refund", r.json()["decision"] == "full_refund")
    check("decision records refund amount", r.json()["financial_consequence"].get("refund_amount") is not None)
    oj = client.get(f"/api/orders/{rfq_order_id}", headers=hdr(buyer)).json()
    check("order fully refunded after decision", oj["status"] == "refunded")
    notes = client.get("/api/auth/notifications", headers=hdr(buyer)).json()
    check("opener notified of resolution", any("resolved" in n["title"].lower() for n in notes))
    r = client.post(f"/api/disputes/{ev_dispute_id}/decision", headers=hdr(superadmin),
                    json={"decision": "uphold"})
    check("already-decided dispute rejected", r.status_code == 409)
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger balanced after decision refund", acct["balanced"] is True)
    r = client.post(f"/api/disputes/{ev_dispute_id}/decision", headers=hdr(buyer),
                    json={"decision": "uphold"})
    check("non-staff cannot decide disputes", r.status_code in (401, 403))

    print("\n== Fraud / risk flags (rule-based, staff-only) ==")
    rf = client.get("/api/admin/risk-flags", headers=hdr(superadmin)).json()
    check("risk-flags returns a structured summary",
          "count" in rf and "by_severity" in rf and isinstance(rf.get("flags"), list))
    from app.core.config import settings as _cfg
    _orig_dc = _cfg.fraud_dispute_count
    try:
        _cfg.fraud_dispute_count = 2  # the smoke buyer opened 2 disputes in this run
        rf2 = client.get("/api/admin/risk-flags", headers=hdr(superadmin)).json()
        check("dispute-abuse rule flags a repeat opener",
              any(f["type"] == "dispute_abuse" for f in rf2["flags"]))
    finally:
        _cfg.fraud_dispute_count = _orig_dc
    check("risk-flags is staff-only (buyer forbidden)",
          client.get("/api/admin/risk-flags", headers=hdr(buyer)).status_code == 403)
    # Reused-image rule: the same uploaded photo attached to two published listings
    # is flagged (the crop-triage duplicate signal surfaced in the risk panel).
    shared_img = client.post("/api/media/upload", headers=hdr(farmer),
                             files=[("file", ("crop.png", b"\x89PNG\r\n\x1a\n" + b"\x07" * 64,
                                              "image/png"))]).json()["object_key"]

    def _open_listing_with(price):
        lid = client.post("/api/listings", headers=hdr(farmer), json={
            "commodity_id": paddy["id"], "grade_spec_id": grade_id, "total_qty": 50,
            "min_order_qty": 1, "asking_price": price, "mandal_id": mandal_id,
            "harvest_year": 2026}).json()["id"]
        client.post(f"/api/listings/{lid}/media", headers=hdr(farmer),
                    json={"object_key": shared_img, "media_type": "image"})
        for n in range(2):  # publish needs 3 images; two sample fillers
            client.post(f"/api/listings/{lid}/media", headers=hdr(farmer),
                        json={"object_key": f"sample/reuse-{lid}-{n}.svg", "media_type": "image"})
        client.post(f"/api/listings/{lid}/publish", headers=hdr(farmer))
        return lid

    _open_listing_with(20)
    _open_listing_with(21)
    rf3 = client.get("/api/admin/risk-flags", headers=hdr(superadmin)).json()
    check("reused-image rule flags listings sharing a photo",
          sum(1 for f in rf3["flags"] if f["type"] == "reused_image") >= 2)

    print("\n== Web-push subscription registry (gated on VAPID) ==")
    vk = client.get("/api/push/vapid-key").json()
    check("vapid-key endpoint exposes key + enabled flag", "enabled" in vk and "key" in vk)
    ep = "https://example-push.test/ep/abc123"
    sub = client.post("/api/push/subscribe", headers=hdr(farmer),
                      json={"endpoint": ep, "keys": {"p256dh": "BPtestkey", "auth": "authsecret"}})
    check("browser push subscription stored", sub.json().get("ok") is True)
    sub2 = client.post("/api/push/subscribe", headers=hdr(farmer),
                       json={"endpoint": ep, "keys": {"p256dh": "BPtestkey2", "auth": "authsecret2"}})
    check("re-subscribing the same endpoint upserts", sub2.status_code == 200)
    un = client.post("/api/push/unsubscribe", headers=hdr(farmer), json={"endpoint": ep})
    check("browser push unsubscribe ok", un.json().get("ok") is True)
    check("push subscribe requires auth",
          client.post("/api/push/subscribe",
                      json={"endpoint": "x", "keys": {"p256dh": "a", "auth": "b"}}).status_code in (401, 403))

    print("\n== Admin broadcast announcement (audience targeting) ==")
    r = client.post("/api/admin/broadcast", headers=hdr(superadmin),
                    json={"title": "Market holiday", "body": "Mandis closed Sunday.", "audience": "farmers"})
    check("broadcast sent to farmers", r.json()["sent"] >= 1 and r.json()["audience"] == "farmers")
    fnotes = client.get("/api/auth/notifications", headers=hdr(farmer)).json()
    check("farmer receives announcement", any(n["title"] == "Market holiday" for n in fnotes))
    bnotes = client.get("/api/auth/notifications", headers=hdr(buyer)).json()
    check("audience targeting excludes buyer", not any(n["title"] == "Market holiday" for n in bnotes))
    r = client.post("/api/admin/broadcast", headers=hdr(superadmin),
                    json={"title": "x", "body": "y", "audience": "aliens"})
    check("unknown audience rejected", r.status_code == 400)
    r = client.post("/api/admin/broadcast", headers=hdr(buyer), json={"title": "x", "body": "y"})
    check("non-staff cannot broadcast", r.status_code in (401, 403))

    print("\n== CSV exports (GMV report + farmer earnings) ==")
    r = client.get("/api/admin/reports.csv", headers=hdr(superadmin))
    check("GMV report CSV served", r.status_code == 200 and "text/csv" in r.headers.get("content-type", ""))
    check("GMV CSV has header row", r.text.splitlines()[0].startswith("dimension,key,gmv"))
    check("GMV CSV has a total row", any(line.startswith("total,ALL,") for line in r.text.splitlines()))
    r = client.get("/api/auth/me/earnings.csv", headers=hdr(farmer))
    check("earnings CSV served", r.status_code == 200 and "text/csv" in r.headers.get("content-type", ""))
    check("earnings CSV has header", r.text.splitlines()[0].startswith("order,status,gross_inr"))

    print("\n== Announcement reaches the inbox (object_type=announcement) ==")
    fnotes = client.get("/api/auth/notifications", headers=hdr(farmer)).json()
    check("announcement tagged for inbox filter",
          any(n.get("object_type") == "announcement" and n["title"] == "Market holiday" for n in fnotes))

    print("\n== Order invoice / receipt PDF ==")
    # BUY-05: a paid order carries a gap-free KS/LAN invoice number on its record.
    od = client.get(f"/api/orders/{order_id}", headers=hdr(buyer)).json()
    check("paid order carries a KS/LAN invoice number",
          isinstance(od.get("invoice_number"), str) and od["invoice_number"].startswith("KS/LAN/"))
    r = client.get(f"/api/orders/{order_id}/invoice.pdf", headers=hdr(buyer))
    check("invoice PDF served to buyer", r.status_code == 200 and r.headers.get("content-type") == "application/pdf")
    check("invoice is a real PDF", r.content[:4] == b"%PDF")
    r = client.get(f"/api/orders/{order_id}/invoice.pdf", headers=hdr(farmer))
    check("seller can fetch invoice", r.status_code == 200)
    r = client.get(f"/api/orders/{order_id}/invoice.pdf", headers=hdr(transport))
    check("non-party cannot fetch invoice", r.status_code == 403)
    # "Buyer sees another buyer's data" (Critical) — a second, unrelated buyer must
    # be denied this order's detail AND its invoice.
    other_buyer = login(client, "919000000777", role="buyer_household", name="Other Buyer")
    check("another buyer cannot read this order's detail",
          client.get(f"/api/orders/{order_id}", headers=hdr(other_buyer)).status_code in (403, 404))
    check("another buyer cannot fetch this order's invoice",
          client.get(f"/api/orders/{order_id}/invoice.pdf", headers=hdr(other_buyer)).status_code in (403, 404))

    print("\n== Scheduled payout batches (accrue -> disburse) ==")
    po = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    check("settled order accrued a pending payout", po["pending_count"] >= 1 and float(po["pending_total"]) > 0)

    # Payouts disburse ONLY to verified payout accounts.
    r = client.post("/api/admin/payouts/run", headers=hdr(superadmin), json={})
    check("payout run blocked while no payee account is verified", r.status_code == 409)
    client.put("/api/auth/payout-account", headers=hdr(farmer),
               json={"method": "upi", "upi_id": "ravi@okaxis"})
    client.put("/api/auth/payout-account", headers=hdr(transport),
               json={"method": "bank", "account_name": "Kisan Logistics",
                     "account_number": "123456789012", "ifsc": "HDFC0001234"})
    queue = client.get("/api/admin/payout-accounts", headers=hdr(superadmin)).json()
    check("unverified accounts show in the verify queue", len(queue) >= 2)
    check("verify queue masks bank account numbers",
          all(a["method"] != "bank" or (a["account_number_masked"] or "").startswith("****") for a in queue))
    po_blocked = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    check("overview flags payouts blocked on unverified accounts", po_blocked.get("blocked_unverified", 0) >= 1)
    r = client.post("/api/admin/payouts/run", headers=hdr(superadmin), json={})
    check("payout run still blocked while accounts unverified", r.status_code == 409)
    check("non-finance cannot verify payout accounts",
          client.post(f"/api/admin/payout-accounts/{queue[0]['user_id']}/verify",
                      headers=hdr(agent), json={"approve": True}).status_code in (401, 403))
    for a in queue:
        vr = client.post(f"/api/admin/payout-accounts/{a['user_id']}/verify",
                         headers=hdr(superadmin), json={"approve": True})
        check("admin verifies a payout account", vr.json()["verified"] is True)
    check("nothing blocked after verification",
          client.get("/api/admin/payouts", headers=hdr(superadmin)).json().get("blocked_unverified", 0) == 0)

    r = client.post("/api/admin/payouts/run", headers=hdr(superadmin), json={})
    check("payout batch disburses pending", r.json()["payout_count"] >= 1 and float(r.json()["total_amount"]) > 0)
    po2 = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    check("no pending payouts after batch", po2["pending_count"] == 0)
    check("batch recorded in history", len(po2["batches"]) >= 1)
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger balanced after payout batch", acct["balanced"] is True)
    check("seller_clearing cleared to 0", acct["accounts"].get("seller_clearing", "0.00") == "0.00")
    check("transport_clearing cleared to 0 too", acct["accounts"].get("transport_clearing", "0.00") == "0.00")
    snotes = client.get("/api/auth/notifications", headers=hdr(farmer)).json()
    check("seller notified of payout", any("payout" in n["title"].lower() for n in snotes))
    te2 = client.get("/api/transport/earnings", headers=hdr(transport)).json()
    check("transport payout marked paid after the batch", float(te2["paid_total"]) > 0)
    r = client.post("/api/admin/payouts/run", headers=hdr(superadmin), json={})
    check("empty payout run rejected", r.status_code == 409)
    r = client.post("/api/admin/payouts/run", headers=hdr(agent), json={})
    check("non-finance cannot run payouts", r.status_code in (401, 403))

    print("\n== Marketplace search + sort ==")
    allp = client.get("/api/listings/products").json()
    check("products list non-empty", len(allp) >= 1)
    check("product card carries an image", all("image" in p for p in allp))
    srch = client.get("/api/listings/products", params={"q": "paddy"}).json()
    check("search narrows the catalog", len(srch) < len(allp) and len(srch) >= 1)
    check("search matches the term", all("paddy" in p["commodity"].lower() for p in srch))
    asc = client.get("/api/listings/products", params={"sort": "price_asc"}).json()
    priced = [p["price_min"] for p in asc if p["price_min"] is not None]
    check("price_asc sorted ascending", priced == sorted(priced))
    desc = client.get("/api/listings/products", params={"sort": "price_desc"}).json()
    priced_d = [p["price_max"] for p in desc if p["price_max"] is not None]
    check("price_desc sorted descending", priced_d == sorted(priced_d, reverse=True))
    # Mandi anchor on buyer product cards: a priced commodity shows the mandi modal
    # per kg and how the listing price compares.
    paddy_card = next((p for p in allp if p["commodity"].lower() == "paddy"), None)
    check("product card carries a mandi anchor",
          paddy_card is not None and paddy_card.get("mandi") is not None
          and float(paddy_card["mandi"]["modal_per_kg"]) == 22.5
          and "delta_pct" in paddy_card["mandi"] and paddy_card["mandi"]["basis"] == "national")

    print("\n== Buyer home / discovery ==")
    disc = client.get("/api/listings/discovery").json()
    check("discovery returns the curated sections",
          all(k in disc for k in ("featured", "fresh", "categories", "near_you", "stats")))
    check("discovery featured non-empty with images",
          len(disc["featured"]) >= 1 and all(p.get("image") for p in disc["featured"]))
    check("discovery featured items have live stock",
          all(p["offering_count"] >= 1 for p in disc["featured"]))
    check("discovery categories carry offering counts",
          len(disc["categories"]) >= 1 and all(c["offering_count"] >= 1 for c in disc["categories"]))
    check("discovery fresh items link to a listing + price",
          all("listing_id" in f and "price" in f for f in disc["fresh"]))
    check("discovery stats count live products/farmers",
          disc["stats"]["live_products"] >= 1 and disc["stats"]["farmers"] >= 1)
    check("discovery near_you is None without a location", disc["near_you"] is None)
    # Near-you scoped to the district of a real paddy listing's mandal.
    some = client.get("/api/listings", params={"commodity_id": paddy["id"]}).json()
    mid = next((l["mandal_id"] for l in some if l.get("mandal_id")), None)
    check("a published listing has a mandal to localise by", mid is not None)
    near = client.get("/api/listings/discovery", params={"mandal_id": mid}).json()
    check("near_you populated for a known mandal",
          near["near_you"] is not None and near["near_you"]["mandal_id"] == mid)
    check("near_you reports the district + local produce",
          "district" in near["near_you"] and len(near["near_you"]["products"]) >= 1)

    print("\n== Admin user management ==")
    login(client, "919000000044", role="buyer_household", name="Temp Buyer")  # throwaway target
    us = client.get("/api/admin/users", headers=hdr(superadmin)).json()
    check("admin lists users", len(us) >= 6)
    check("staff (manager) can list users too",
          client.get("/api/admin/users", headers=hdr(manager)).status_code == 200)
    target = next(u for u in us if u["phone"] == "919000000044")
    r = client.post(f"/api/admin/users/{target['id']}/status", headers=hdr(superadmin),
                    json={"status": "suspended", "reason": "test"})
    check("superadmin suspends a user", r.json()["status"] == "suspended")
    again = client.get("/api/admin/users", headers=hdr(superadmin), params={"q": "919000000044"}).json()
    check("suspension persisted", again[0]["status"] == "suspended")
    r = client.post(f"/api/admin/users/{target['id']}/status", headers=hdr(superadmin),
                    json={"status": "active"})
    check("superadmin reactivates a user", r.json()["status"] == "active")
    su = next(u for u in us if u["role"] == "superadmin")
    r = client.post(f"/api/admin/users/{su['id']}/status", headers=hdr(superadmin), json={"status": "suspended"})
    check("cannot suspend self", r.status_code == 400)
    r = client.post(f"/api/admin/users/{target['id']}/status", headers=hdr(manager), json={"status": "suspended"})
    check("non-superadmin cannot change status", r.status_code in (401, 403))

    print("\n== Notification preferences (mute proactive categories) ==")
    def fcount():
        return len(client.get("/api/auth/notifications", headers=hdr(farmer)).json())

    prefs = client.get("/api/auth/notification-preferences", headers=hdr(farmer)).json()
    check("prefs list muteable categories", len(prefs["categories"]) >= 5
          and all(c["muted"] is False for c in prefs["categories"]))
    # Mute 'requests' -> a matching paddy RFQ should no longer alert the farmer.
    r = client.put("/api/auth/notification-preferences", headers=hdr(farmer), json={"muted": ["requests"]})
    check("farmer mutes buyer-request alerts",
          any(c["key"] == "requests" and c["muted"] for c in r.json()["categories"]))
    before = fcount()
    client.post("/api/rfqs", headers=hdr(buyer),
                json={"commodity_id": paddy["id"], "requested_qty": 300, "target_price": 24})
    check("muted category suppresses the alert", fcount() == before)
    # Unmute -> alerts resume.
    client.put("/api/auth/notification-preferences", headers=hdr(farmer), json={"muted": []})
    before = fcount()
    client.post("/api/rfqs", headers=hdr(buyer),
                json={"commodity_id": paddy["id"], "requested_qty": 300, "target_price": 24})
    check("unmuting restores the alert", fcount() > before)
    # Unknown keys are ignored.
    r = client.put("/api/auth/notification-preferences", headers=hdr(farmer), json={"muted": ["bogus", "offers"]})
    muted_keys = {c["key"] for c in r.json()["categories"] if c["muted"]}
    check("unknown pref keys ignored", muted_keys == {"offers"})
    client.put("/api/auth/notification-preferences", headers=hdr(farmer), json={"muted": []})
    # Announcements are muteable too (broadcast respects the preference).
    client.put("/api/auth/notification-preferences", headers=hdr(buyer), json={"muted": ["announcements"]})
    before = len(client.get("/api/auth/notifications", headers=hdr(buyer)).json())
    client.post("/api/admin/broadcast", headers=hdr(superadmin),
                json={"title": "Muted broadcast", "body": "should not arrive", "audience": "buyers"})
    after = len(client.get("/api/auth/notifications", headers=hdr(buyer)).json())
    check("muted buyer skips the broadcast", after == before)
    client.put("/api/auth/notification-preferences", headers=hdr(buyer), json={"muted": []})

    print("\n== Daily digest (batched proactive alerts) ==")
    # Put 'requests' on daily digest for the farmer.
    dr = client.put("/api/auth/notification-preferences", headers=hdr(farmer), json={"digest": ["requests"]})
    check("category can be set to digest mode",
          any(c["key"] == "requests" and c["mode"] == "digest" for c in dr.json()["categories"]))
    def unread_count():
        cards = client.get("/api/dashboard", headers=hdr(farmer)).json()["cards"]
        return next(c["value"] for c in cards if c["label"] == "Unread alerts")
    feed_before = fcount()
    dash_before = unread_count()
    # A matching paddy RFQ now routes to the digest, not the instant bell.
    client.post("/api/rfqs", headers=hdr(buyer),
                json={"commodity_id": paddy["id"], "requested_qty": 250, "target_price": 24})
    check("digest alert stays out of the instant feed", fcount() == feed_before)
    check("digest alert does not bump the bell count", unread_count() == dash_before)
    dg = client.get("/api/auth/notifications/digest", headers=hdr(farmer)).json()
    check("digest rolls up the batched alert",
          dg["total"] >= 1 and any(g["category"] == "requests" and g["count"] >= 1 for g in dg["groups"]))
    check("digest reports which categories are batched", "requests" in dg["digest_categories"])
    # Reading the digest moves those items into the normal history.
    rd = client.post("/api/auth/notifications/digest/read", headers=hdr(farmer)).json()
    check("marking digest read clears the batch", rd["marked"] >= 1)
    check("digest empty after read",
          client.get("/api/auth/notifications/digest", headers=hdr(farmer)).json()["total"] == 0)
    check("digested alert now appears in history", fcount() > feed_before)
    # Mute wins when a category is set to both muted and digest.
    mw = client.put("/api/auth/notification-preferences", headers=hdr(farmer),
                    json={"muted": ["requests"], "digest": ["requests"]})
    check("mute overrides digest for the same category",
          any(c["key"] == "requests" and c["mode"] == "off" for c in mw.json()["categories"]))
    client.put("/api/auth/notification-preferences", headers=hdr(farmer), json={"muted": [], "digest": []})

    print("\n== Operations scorecard (agents, couriers, disputes, payouts) ==")
    ops = client.get("/api/admin/ops-report", headers=hdr(superadmin)).json()
    check("ops report has all four sections",
          all(k in ops for k in ("agents", "couriers", "disputes", "payouts")))
    check("agent scorecard counts inspections + pass rate",
          any(a["inspections"] >= 1 and "pass_rate_pct" in a for a in ops["agents"]))
    courier = next((c for c in ops["couriers"] if c["name"] == "Test Courier"), None)
    check("courier scorecard tracks a delivered shipment",
          courier is not None and courier["delivered"] >= 1 and courier["completion_rate_pct"] == 100.0)
    check("courier scorecard computes avg transit time", courier["avg_transit_hours"] is not None)
    check("dispute scorecard has rate + outcomes",
          ops["disputes"]["total"] >= 1 and ops["disputes"]["decided"] >= 1
          and isinstance(ops["disputes"]["dispute_rate_pct"], (int, float)))
    check("payout scorecard shows a processed batch",
          ops["payouts"]["processed_count"] >= 1 and ops["payouts"]["batches"] >= 1)
    r = client.get("/api/admin/ops-report.csv", headers=hdr(superadmin))
    check("ops report CSV served", r.status_code == 200 and "text/csv" in r.headers.get("content-type", ""))
    check("ops CSV has sectioned blocks",
          "AGENTS" in r.text and "COURIERS" in r.text and "DISPUTES" in r.text and "PAYOUTS" in r.text)
    r = client.get("/api/admin/ops-report", headers=hdr(buyer))
    check("non-staff cannot read ops report", r.status_code in (401, 403))

    print("\n== Date-ranged reports (this-month-vs-last filtering) ==")
    from datetime import date as _date, timedelta as _td
    wide_from = (_date.today() - _td(days=2)).isoformat()
    wide_to = (_date.today() + _td(days=2)).isoformat()
    future = (_date.today() + _td(days=3)).isoformat()
    rep_all = client.get("/api/admin/reports", headers=hdr(superadmin)).json()
    rep_wide = client.get(f"/api/admin/reports?from={wide_from}&to={wide_to}", headers=hdr(superadmin)).json()
    check("window around now matches all-time (recent data)",
          float(rep_wide["total_gmv"]) == float(rep_all["total_gmv"]) and rep_wide["total_orders"] == rep_all["total_orders"])
    rep_future = client.get(f"/api/admin/reports?from={future}", headers=hdr(superadmin)).json()
    check("future-only window excludes past orders",
          rep_future["total_orders"] == 0 and float(rep_future["total_gmv"]) == 0.0)
    check("report echoes its window", rep_future["from"] == future)
    ops_future = client.get(f"/api/admin/ops-report?from={future}", headers=hdr(superadmin)).json()
    check("ops report respects the window",
          ops_future["disputes"]["total"] == 0 and ops_future["payouts"]["processed_count"] == 0
          and len(ops_future["couriers"]) == 0 and len(ops_future["agents"]) == 0)
    r = client.get("/api/admin/reports?from=2026-13-99", headers=hdr(superadmin))
    check("invalid date rejected", r.status_code == 400)
    r = client.get(f"/api/admin/reports.csv?from={wide_from}&to={wide_to}", headers=hdr(superadmin))
    check("ranged GMV CSV served", r.status_code == 200 and "text/csv" in r.headers.get("content-type", ""))
    r = client.get(f"/api/admin/ops-report.csv?from={future}", headers=hdr(superadmin))
    check("ranged ops CSV served", r.status_code == 200 and "text/csv" in r.headers.get("content-type", ""))

    print("\n== Partner payout accounts (UPI / bank) ==")
    r = client.put("/api/auth/payout-account", headers=hdr(farmer),
                   json={"method": "upi", "upi_id": "ravi@okaxis"})
    check("farmer saves a UPI payout account", r.json()["account"]["upi_id"] == "ravi@okaxis")
    acc = client.get("/api/auth/payout-account", headers=hdr(farmer)).json()["account"]
    check("payout account read back", acc and acc["method"] == "upi")
    check("UPI without @ rejected",
          client.put("/api/auth/payout-account", headers=hdr(farmer),
                     json={"method": "upi", "upi_id": "notaupi"}).status_code == 400)
    r = client.put("/api/auth/payout-account", headers=hdr(transport),
                   json={"method": "bank", "account_name": "Fast Logistics",
                         "account_number": "123456789012", "ifsc": "HDFC0001234"})
    check("transport saves a bank payout account", r.json()["account"]["method"] == "bank")
    check("bank account number is masked",
          r.json()["account"]["account_number_masked"].endswith("9012")
          and r.json()["account"]["account_number_masked"].startswith("****"))
    check("bank without IFSC rejected",
          client.put("/api/auth/payout-account", headers=hdr(transport),
                     json={"method": "bank", "account_name": "X", "account_number": "1"}).status_code == 400)
    po = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    check("payouts overview flags missing payout accounts", "missing_payout_accounts" in po)

    print("\n== Buyer saved addresses ==")
    a1 = client.post("/api/auth/addresses", headers=hdr(buyer),
                     json={"label": "Shop", "mandal_id": mandal_id, "address_line": "Main Rd",
                           "latitude": 16.24, "longitude": 80.64, "is_default": True})
    check("buyer adds a default address (with map pin)",
          a1.status_code == 201 and a1.json()["is_default"] and a1.json()["latitude"] == 16.24)
    check("admin live-bags map endpoint is accessible",
          isinstance(client.get("/api/bags/live", headers=hdr(superadmin)).json(), list))
    a2 = client.post("/api/auth/addresses", headers=hdr(buyer),
                     json={"label": "Home", "mandal_id": mandal_id, "is_default": True})
    check("second default demotes the first",
          a2.json()["is_default"] and sum(1 for a in client.get("/api/auth/addresses", headers=hdr(buyer)).json() if a["is_default"]) == 1)
    addrs = client.get("/api/auth/addresses", headers=hdr(buyer)).json()
    check("addresses list resolves mandal name", any(a["mandal"] for a in addrs))
    check("address deleted",
          client.delete(f"/api/auth/addresses/{a1.json()['id']}", headers=hdr(buyer)).status_code == 200)

    print("\n== One-tap reorder ==")
    r = client.post(f"/api/orders/{order_id}/reorder", headers=hdr(buyer)).json()
    check("buyer reorders -> fresh offer on an active listing",
          r.get("reorderable") is True and r.get("offer_id"))
    check("reorder targets the same commodity", r.get("commodity_id") is not None)
    check("non-party cannot reorder someone else's order",
          client.post(f"/api/orders/{order_id}/reorder", headers=hdr(farmer)).status_code in (403, 404))

    print("\n== Farmer withdrawals ==")
    wf = login(client, "919000000061", role="farmer", name="Withdraw Farmer")
    bal = client.get("/api/auth/me/balance", headers=hdr(wf)).json()
    check("balance endpoint returns available + can_request",
          "available" in bal and bal["can_request"] is False)
    check("withdrawal blocked without a verified payout account",
          client.post("/api/auth/me/withdrawals", headers=hdr(wf)).status_code == 400)
    client.put("/api/auth/payout-account", headers=hdr(wf), json={"method": "upi", "upi_id": "wf@okaxis"})
    wf_id = client.get("/api/auth/me", headers=hdr(wf)).json()["id"]
    client.post(f"/api/admin/payout-accounts/{wf_id}/verify", headers=hdr(superadmin), json={"approve": True})
    check("withdrawal blocked with a verified account but zero balance",
          client.post("/api/auth/me/withdrawals", headers=hdr(wf)).status_code == 400)
    check("finance withdrawals queue is accessible",
          client.get("/api/admin/withdrawals", headers=hdr(superadmin)).status_code == 200)

    # Identity-KYC gate: even with a verified payout account, a withdrawal is held
    # until the farmer's identity is verified by staff.
    bal2 = client.get("/api/auth/me/balance", headers=hdr(wf)).json()
    check("balance exposes identity_verified flag (unverified farmer)",
          bal2.get("identity_verified") is False)
    wd = client.post("/api/auth/me/withdrawals", headers=hdr(wf))
    check("withdrawal blocked while identity unverified",
          wd.status_code == 400 and "identity" in str(wd.json().get("detail", "")).lower())
    client.post(f"/api/admin/kyc/{wf_id}/decision", headers=hdr(superadmin), json={"approve": True})
    bal3 = client.get("/api/auth/me/balance", headers=hdr(wf)).json()
    check("identity flag flips to verified after staff approval",
          bal3.get("identity_verified") is True)
    wd2 = client.post("/api/auth/me/withdrawals", headers=hdr(wf))
    check("after identity approval only the zero-balance block remains",
          wd2.status_code == 400 and "identity" not in str(wd2.json().get("detail", "")).lower())
    ov = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()
    check("payouts overview exposes identity-gate fields",
          "blocked_unverified_identity" in ov
          and all("identity_verified" in p for p in ov["pending"]))

    print("\n== Service areas (coverage) ==")
    sa = client.get("/api/admin/service-areas", headers=hdr(superadmin)).json()
    check("service-areas lists states with districts+mandals",
          isinstance(sa, list) and any(s["districts"] for s in sa))
    # One-click Hyderabad metro, then confirm a KPHB point is now serviceable.
    hz = client.post("/api/admin/service-areas/preset/hyderabad", headers=hdr(superadmin))
    check("hyderabad preset applied", hz.status_code == 200 and hz.json()["total"] >= 10)
    near = client.get("/api/locations/nearest", params={"lat": 17.4948, "lng": 78.3996},
                      headers=hdr(buyer)).json()
    check("KPHB now resolves inside the service area", near.get("within_service_area") is True)
    # Non-superadmin cannot change coverage.
    check("non-superadmin cannot add coverage",
          client.post("/api/admin/service-areas/preset/hyderabad", headers=hdr(farmer)).status_code == 403)
    # Add + toggle a single mandal.
    add = client.post("/api/admin/service-areas/mandal", headers=hdr(superadmin),
                      json={"state": "Telangana", "district": "Hyderabad", "name": "Kompally",
                            "latitude": 17.54, "longitude": 78.48, "serviceable": True})
    check("add single mandal", add.status_code == 200 and add.json()["serviceable"] is True)
    mid = add.json()["id"]
    off = client.patch(f"/api/admin/service-areas/mandal/{mid}", headers=hdr(superadmin),
                       json={"serviceable": False})
    check("toggle mandal serviceable off", off.json()["serviceable"] is False)

    # Launch config: both states loaded, ONLY Hyderabad serviceable, rest off.
    lr = client.post("/api/admin/service-areas/preset/launch", headers=hdr(superadmin))
    check("launch preset: both states loaded, hyderabad-only active",
          lr.status_code == 200 and lr.json()["hyderabad_active"] >= 10)
    sa2 = client.get("/api/admin/service-areas", headers=hdr(superadmin)).json()
    tg = next((s for s in sa2 if s["code"] == "TG"), None)
    ap = next((s for s in sa2 if s["code"] == "AP"), None)
    check("Telangana + Andhra Pradesh both present after launch", bool(tg) and bool(ap))
    serv_mandals = [(s["name"], d["name"], m["name"]) for s in sa2 for d in s["districts"]
                    for m in d["mandals"] if m["serviceable"]]
    hyd_districts = {"Hyderabad", "Rangareddy", "Medchal-Malkajgiri"}
    check("only Hyderabad-region mandals are serviceable after launch",
          len(serv_mandals) >= 10 and all(d in hyd_districts for (_, d, _) in serv_mandals))
    # A Guntur (AP) point is loaded but NOT serviceable now.
    gnt = client.get("/api/locations/nearest", params={"lat": 16.31, "lng": 80.44},
                     headers=hdr(buyer)).json()
    check("Guntur loaded but outside the active service area", gnt.get("within_service_area") is False)

    print("\n== Ledger edge cases ==")
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger globally balanced", acct["balanced"] is True)
    check("no clearing balances left stranded",
          acct["accounts"].get("seller_clearing", "0.00") == "0.00"
          and acct["accounts"].get("transport_clearing", "0.00") == "0.00")
    # Re-settling an already-settled order must not double-accrue a payout.
    before = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()["pending_count"]
    client.post(f"/api/orders/{order_id}/acceptance", headers=hdr(buyer))  # already settled -> no-op/err
    after = client.get("/api/admin/payouts", headers=hdr(superadmin)).json()["pending_count"]
    check("re-accepting a settled order does not double-accrue payouts", after == before)
    check("ledger still balanced after the edge-case probe",
          client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"] is True)

    print("\n== Failed inspection auto-cancels + releases stock ==")
    resv_before = float(client.get(f"/api/listings/{listing['id']}").json()["reserved_qty"])
    r = client.post("/api/offers", headers=hdr(buyer), json={
        "listing_id": listing["id"], "price_per_unit": 24.0, "quantity": 100})
    fail_offer_id = r.json()["id"]
    r = client.post(f"/api/offers/{fail_offer_id}/accept", headers=hdr(farmer))
    fail_order_id = r.json()["order"]["id"]
    resv_reserved = float(client.get(f"/api/listings/{listing['id']}").json()["reserved_qty"])
    check("fresh order reserves stock", resv_reserved == resv_before + 100)
    client.post(f"/api/orders/{fail_order_id}/assign-inspection", headers=hdr(manager),
                json={"agent_id": 3})
    r = client.post(f"/api/agent/orders/{fail_order_id}/inspection", headers=hdr(agent),
                    json={"client_draft_id": "draft-fail-1", "gross_weight": 100, "tare_weight": 0,
                          "outcome": "fail", "checklist": {"foreign_matter": "high"}})
    check("failed inspection auto-cancels the order", r.json()["order_status"] == "cancelled")
    resv_after = float(client.get(f"/api/listings/{listing['id']}").json()["reserved_qty"])
    check("failed inspection releases the reserved stock back", resv_after == resv_before)

    print("\n== Buy Now + Cash on Delivery (end to end) ==")
    bn = client.post("/api/offers/buy-now", headers=hdr(buyer),
                     json={"listing_id": listing["id"], "quantity": 100})
    check("buy-now creates a provisional order",
          bn.status_code == 200 and bn.json()["order"]["status"] == "provisional_agreement")
    ask_price = client.get(f"/api/listings/{listing['id']}").json()["asking_price"]
    check("buy-now uses the listing asking price",
          bn.json()["order"]["accepted_terms"]["price_per_unit"] == ask_price)
    check("cannot buy-now your own listing",
          client.post("/api/offers/buy-now", headers=hdr(farmer),
                      json={"listing_id": listing["id"], "quantity": 100}).status_code == 400)
    cod_order = bn.json()["order"]["id"]
    client.post(f"/api/orders/{cod_order}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
    client.post(f"/api/agent/orders/{cod_order}/inspection", headers=hdr(agent),
                json={"client_draft_id": "draft-cod-1", "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
    client.post(f"/api/orders/{cod_order}/buyer-approve", headers=hdr(buyer))
    r = client.post(f"/api/orders/{cod_order}/confirm-quote", headers=hdr(buyer),
                    json={"route_km": 40, "payment_method": "cod"})
    check("checkout records cash-on-delivery", r.json()["quote"]["payment_method"] == "cod")
    check("online pay refused on a COD order",
          client.post(f"/api/orders/{cod_order}/pay", headers=hdr(buyer)).status_code == 409)
    r = client.post(f"/api/orders/{cod_order}/cod-confirm", headers=hdr(buyer))
    check("COD confirm moves the order to paid", r.json()["status"] == "paid")
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("COD receivable booked and ledger balanced",
          acct["balanced"] is True and float(acct["accounts"].get("cod_receivable", "0")) != 0)
    client.post(f"/api/orders/{cod_order}/packing-complete", headers=hdr(agent), json={})
    client.post(f"/api/orders/{cod_order}/assign-courier", headers=hdr(buyer),
                json={"courier_id": carrier_id, "vehicle_class": "mini_truck"})
    for ev in ("picked_up", "in_transit", "out_for_delivery", "delivered"):
        client.post(f"/api/orders/{cod_order}/shipment/event", headers=hdr(transport), json={"event": ev})
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("COD cash collected at delivery (receivable cleared)",
          float(acct["accounts"].get("cod_receivable", "0")) == 0.0)
    r = client.post(f"/api/orders/{cod_order}/acceptance", headers=hdr(buyer))
    check("COD order settles after acceptance", r.json()["status"] == "settled")
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger balanced after COD settlement", acct["balanced"] is True)

    print("\n== Failed delivery -> warehouse hold -> reschedule / pickup ==")
    fd = client.post("/api/offers/buy-now", headers=hdr(buyer),
                     json={"listing_id": listing["id"], "quantity": 100})
    fd_order = fd.json()["order"]["id"]
    client.post(f"/api/orders/{fd_order}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
    client.post(f"/api/agent/orders/{fd_order}/inspection", headers=hdr(agent),
                json={"client_draft_id": "draft-fd-1", "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
    client.post(f"/api/orders/{fd_order}/buyer-approve", headers=hdr(buyer))
    client.post(f"/api/orders/{fd_order}/confirm-quote", headers=hdr(buyer), json={"route_km": 40})
    client.post(f"/api/orders/{fd_order}/pay", headers=hdr(buyer))
    client.post(f"/api/orders/{fd_order}/packing-complete", headers=hdr(agent), json={})
    client.post(f"/api/orders/{fd_order}/assign-courier", headers=hdr(buyer), json={"courier_id": carrier_id})
    for ev in ("picked_up", "in_transit", "out_for_delivery"):
        client.post(f"/api/orders/{fd_order}/shipment/event", headers=hdr(transport), json={"event": ev})
    r = client.post(f"/api/orders/{fd_order}/shipment/event", headers=hdr(transport),
                    json={"event": "failed_delivery"})
    check("failed delivery holds the order at the warehouse (not disputed)",
          r.json()["order"]["status"] == "delivery_failed")
    r = client.post(f"/api/orders/{fd_order}/redeliver", headers=hdr(buyer),
                    json={"delivery_lat": 17.49, "delivery_lng": 78.39})
    check("buyer reschedules -> back out for delivery", r.json()["status"] == "out_for_delivery")
    client.post(f"/api/orders/{fd_order}/shipment/event", headers=hdr(transport),
                json={"event": "failed_delivery"})
    check("a non-party cannot reschedule someone else's delivery",
          client.post(f"/api/orders/{fd_order}/redeliver", headers=hdr(farmer), json={}).status_code in (403, 404))
    r = client.post(f"/api/orders/{fd_order}/warehouse-pickup", headers=hdr(transport))
    check("warehouse pickup -> delivered pending acceptance",
          r.json()["status"] == "delivered_pending_acceptance")
    r = client.post(f"/api/orders/{fd_order}/acceptance", headers=hdr(buyer))
    check("accepted after warehouse pickup -> settled", r.json()["status"] == "settled")
    check("ledger balanced after warehouse-pickup settlement",
          client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"] is True)

    print("\n== Return policy: inspect-at-unboxing defect report -> dispute -> refund ==")
    df = client.post("/api/offers/buy-now", headers=hdr(buyer),
                     json={"listing_id": listing["id"], "quantity": 100})
    df_order = df.json()["order"]["id"]
    client.post(f"/api/orders/{df_order}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
    client.post(f"/api/agent/orders/{df_order}/inspection", headers=hdr(agent),
                json={"client_draft_id": "draft-df-1", "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
    client.post(f"/api/orders/{df_order}/buyer-approve", headers=hdr(buyer))
    client.post(f"/api/orders/{df_order}/confirm-quote", headers=hdr(buyer), json={"route_km": 40})
    client.post(f"/api/orders/{df_order}/pay", headers=hdr(buyer))
    client.post(f"/api/orders/{df_order}/packing-complete", headers=hdr(agent), json={})
    client.post(f"/api/orders/{df_order}/assign-courier", headers=hdr(buyer), json={"courier_id": carrier_id})
    for ev in ("picked_up", "in_transit", "out_for_delivery", "delivered"):
        client.post(f"/api/orders/{df_order}/shipment/event", headers=hdr(transport), json={"event": ev})
    oj = client.get(f"/api/orders/{df_order}", headers=hdr(buyer)).json()
    check("delivered order exposes an inspect-at-unboxing return window",
          oj["status"] == "delivered_pending_acceptance"
          and oj.get("return_window", {}).get("can_report_defect") is True)
    # Paddy is a dry staple -> it gets the longer (staple) window, not the 2h perishable one.
    check("staple commodity gets the longer return window (per-commodity)",
          oj["return_window"]["window_hours"] == 24)
    # Classifier: perishables -> short window, dry staples -> long window.
    from app.services.order_acceptance import _is_perishable as _isp  # noqa: E402
    _Stub = type("C", (), {})
    def _c(cat, hc):
        o = _Stub(); o.category = cat; o.handling_class = hc; return o
    check("vegetables/fruit classed perishable; grains/spices not",
          _isp(_c("vegetables", "perishable")) and _isp(_c("fruits", "fresh"))
          and _isp(_c("dairy_meat", "cold_chain"))
          and not _isp(_c("cereals", "dry_grain")) and not _isp(_c("spices", "dry_spice")))
    # Recorded evidence is mandatory.
    r = client.post(f"/api/orders/{df_order}/report-defect", headers=hdr(buyer),
                    json={"description": "Rotten produce at the bottom layer"})
    check("defect report without evidence rejected (422)", r.status_code == 422)
    r = client.post(f"/api/orders/{df_order}/report-defect", headers=hdr(buyer),
                    json={"description": "", "evidence": {"media": ["sample/x.jpg"]}})
    check("defect report without a description rejected (422)", r.status_code == 422)
    # Only the buyer may report a defect on their order.
    r = client.post(f"/api/orders/{df_order}/report-defect", headers=hdr(farmer),
                    json={"description": "x", "evidence": {"media": ["sample/x.jpg"]}})
    check("a non-buyer cannot report a defect", r.status_code in (403, 404))
    # Upload real recorded evidence, then file the defect claim.
    up = client.post("/api/media/upload", headers=hdr(buyer),
                     files={"file": ("unboxing.jpg", b"\xff\xd8\xff\xe0defect-photo", "image/jpeg")})
    check("buyer uploads unboxing evidence", up.status_code == 200 and bool(up.json().get("object_key")))
    ev_key = up.json()["object_key"]
    r = client.post(f"/api/orders/{df_order}/report-defect", headers=hdr(buyer),
                    json={"issue_type": "defect_on_delivery",
                          "description": "Rotten produce at the bottom, recorded while opening the package",
                          "evidence": {"media": [ev_key]}})
    rj = r.json()
    check("defect report with evidence -> order disputed (payout frozen)",
          r.status_code == 200 and rj["status"] == "disputed"
          and bool(rj.get("dispute", {}).get("public_id")))
    # A staple is return-required: a reverse pickup is opened automatically.
    check("staple defect opens a return pickup (reverse logistics)",
          rj.get("return_required") is True and bool(rj.get("return_request", {}).get("id")))
    return_id = rj["return_request"]["id"]
    check("a disputed order can no longer be accepted/settled",
          client.post(f"/api/orders/{df_order}/acceptance", headers=hdr(buyer)).status_code == 409)
    dl = client.get("/api/disputes", headers=hdr(superadmin)).json()
    dd = next(d for d in dl if d["order_id"] == df_order and d["issue_type"] == "defect_on_delivery")
    check("defect claim carries the recorded evidence + unboxing channel",
          ev_key in (dd["evidence"].get("media") or [])
          and dd["evidence"].get("channel") == "unboxing_defect_report")
    # Refund is BLOCKED until the goods come back (return-required order).
    r = client.post(f"/api/disputes/{dd['id']}/decision", headers=hdr(superadmin),
                    json={"decision": "full_refund", "note": "Produce confirmed rotten"})
    check("refund blocked while the return pickup is still open (409)", r.status_code == 409)
    # Ops progress the return: requested -> picked_up -> received.
    r = client.post(f"/api/returns/{return_id}/status", headers=hdr(transport),
                    json={"status": "picked_up"})
    check("transport marks the return picked up", r.status_code == 200 and r.json()["status"] == "picked_up")
    r = client.post(f"/api/returns/{return_id}/status", headers=hdr(superadmin),
                    json={"status": "received"})
    check("ops mark the return received", r.status_code == 200 and r.json()["status"] == "received")
    # Now the refund releases.
    r = client.post(f"/api/disputes/{dd['id']}/decision", headers=hdr(superadmin),
                    json={"decision": "full_refund", "note": "Produce confirmed rotten from unboxing evidence"})
    check("staff resolve the defect claim with a full refund once goods are back",
          r.status_code == 200 and r.json()["decision"] == "full_refund")
    oj = client.get(f"/api/orders/{df_order}", headers=hdr(buyer)).json()
    check("defective order refunded", oj["status"] == "refunded")
    check("order json now surfaces the refund to the buyer",
          oj.get("refunded_total") is not None and len(oj.get("refunds", [])) >= 1)
    check("ledger balanced after defect refund",
          client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"] is True)

    print("\n== Return policy: auto-accept + settle after the inspection window elapses ==")
    aa = client.post("/api/offers/buy-now", headers=hdr(buyer),
                     json={"listing_id": listing["id"], "quantity": 100})
    aa_order = aa.json()["order"]["id"]
    client.post(f"/api/orders/{aa_order}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
    client.post(f"/api/agent/orders/{aa_order}/inspection", headers=hdr(agent),
                json={"client_draft_id": "draft-aa-1", "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
    client.post(f"/api/orders/{aa_order}/buyer-approve", headers=hdr(buyer))
    client.post(f"/api/orders/{aa_order}/confirm-quote", headers=hdr(buyer), json={"route_km": 40})
    client.post(f"/api/orders/{aa_order}/pay", headers=hdr(buyer))
    client.post(f"/api/orders/{aa_order}/packing-complete", headers=hdr(agent), json={})
    client.post(f"/api/orders/{aa_order}/assign-courier", headers=hdr(buyer), json={"courier_id": carrier_id})
    for ev in ("picked_up", "in_transit", "out_for_delivery", "delivered"):
        client.post(f"/api/orders/{aa_order}/shipment/event", headers=hdr(transport), json={"event": ev})
    # Inside the window, the scheduler must NOT auto-accept.
    client.post("/api/admin/scheduler/run", headers=hdr(superadmin))
    oj = client.get(f"/api/orders/{aa_order}", headers=hdr(buyer)).json()
    check("order not auto-accepted while inside the inspection window",
          oj["status"] == "delivered_pending_acceptance")
    # Elapse the window and run the scheduler: it auto-accepts + settles.
    from app.core.config import settings as _cfg
    _orig_win = (_cfg.defect_report_window_hours, _cfg.defect_report_window_hours_staple)
    _cfg.defect_report_window_hours = 0
    _cfg.defect_report_window_hours_staple = 0  # paddy is a staple
    try:
        sr = client.post("/api/admin/scheduler/run", headers=hdr(superadmin)).json()
    finally:
        _cfg.defect_report_window_hours, _cfg.defect_report_window_hours_staple = _orig_win
    check("scheduler reports auto-accepted orders", sr.get("auto_accepted_orders", 0) >= 1)
    oj = client.get(f"/api/orders/{aa_order}", headers=hdr(buyer)).json()
    check("order auto-accepted + settled after the window elapses", oj["status"] == "settled")
    check("ledger balanced after auto-accept settlement",
          client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"] is True)

    print("\n== Superadmin pricing (km+weight transport, seller commission) ==")
    draft = client.post("/api/admin/pricing-rules/draft", headers=hdr(superadmin), json={
        "rate_per_km": 5, "rate_per_kg": 2, "fixed_pickup_fee": 50,
        "min_transport_charge": 100, "seller_commission_pct": 1.5})
    check("superadmin creates a pricing draft", draft.status_code == 201)
    rid = draft.json()["id"]
    check("non-superadmin cannot draft pricing",
          client.post("/api/admin/pricing-rules/draft", headers=hdr(manager),
                      json={"rate_per_km": 1}).status_code in (401, 403))
    sj = client.post(f"/api/admin/pricing-rules/{rid}/simulate", headers=hdr(superadmin),
                     json={"product_value": 10000, "billable_kg": 100, "route_km": 20}).json()
    # transport = 5*20 + 2*100 + 50 = 350 (buyer); commission = 1.5% of 10000 = 150 (seller)
    check("transport computed by km + weight, charged to buyer", float(sj["transport_charge"]) == 350.0)
    check("agent commission is % of value, deducted from seller",
          float(sj["seller_commission"]) == 150.0 and float(sj["seller_payable"]) == 9850.0)
    check("buyer total = produce + transport", float(sj["buyer_total"]) == 10350.0)
    check("pricing draft publishes to live",
          client.post(f"/api/admin/pricing-rules/{rid}/publish", headers=hdr(superadmin)).json()["status"] == "published")

    print("\n== WhatsApp transactional alerts (mock provider + gating) ==")
    from app.core.config import settings as _st
    from app.services import whatsapp as _wa
    _prev_provider = _st.whatsapp_provider
    # The real (gupshup) provider stays a no-op without credentials.
    _st.whatsapp_provider = "gupshup"
    _st.whatsapp_enabled, _st.gupshup_api_key, _st.gupshup_source = False, "", ""
    check("whatsapp (gupshup) is a no-op without credentials",
          _wa.enabled() is False and _wa.send_text("919999999999", "hi") is False)
    # The dummy (mock) provider records messages to the outbox, no network.
    _st.whatsapp_provider = "mock"
    _wa.outbox_clear()
    try:
        check("mock provider is enabled", _wa.enabled() is True)
        bn2 = client.post("/api/offers/buy-now", headers=hdr(buyer),
                          json={"listing_id": listing["id"], "quantity": 100})
        check("an order event records a WhatsApp message (mock)",
              bn2.status_code == 200 and len(_wa.outbox()) >= 1)
        before = len(_wa.outbox())
        client.post("/api/offers", headers=hdr(buyer),
                    json={"listing_id": listing["id"], "price_per_unit": 20.0, "quantity": 100})
        check("a proactive offer alert does NOT hit WhatsApp", len(_wa.outbox()) == before)
    finally:
        _st.whatsapp_provider = _prev_provider

    print("\n== External cron endpoint (gated) ==")
    check("cron endpoint disabled without a token (404)",
          client.get("/api/cron/run").status_code == 404)
    from app.core.config import settings as _st2
    _st2.cron_token = "secret123"
    try:
        check("cron rejects a wrong token (403)",
              client.get("/api/cron/run?token=nope").status_code == 403)
        r = client.get("/api/cron/run?token=secret123")
        check("cron runs scheduled jobs with the right token",
              r.status_code == 200 and "prices_refreshed" in r.json())
        # Token-protected price import (India-region auto-importer path).
        check("cron import-prices rejects a wrong token (403)",
              client.post("/api/cron/import-prices?token=nope", json={"records": []}).status_code == 403)
        imp = client.post("/api/cron/import-prices?token=secret123", json={"records": [
            {"state": "Telangana", "market": "Bowenpally", "commodity": "Tomato",
             "variety": "Local", "min_price": "800", "max_price": "1400",
             "modal_price": "1100", "arrival_date": "24/11/2026"},
        ]})
        check("cron import-prices upserts pushed records",
              imp.status_code == 200 and imp.json().get("ok") is True
              and imp.json().get("upserted") == 1)
        pushed = client.get("/api/market-prices", params={"commodity": "Tomato"}).json()
        check("imported price is served", any(p["market"] == "Bowenpally" for p in pushed))
    finally:
        _st2.cron_token = ""

    print("\n== Auto-expiry sweeps (stuck reservations, stale listings/RFQs) ==")
    from datetime import timedelta as _td

    from sqlalchemy import select as _sel

    from app.core.database import SessionLocal as _SLx
    from app.models.common import utcnow as _utc
    from app.models.marketplace import RFQ as _RFQ, Listing as _Lst
    from app.models.order import OrderStatusEvent as _OSE

    # Top up the main (already published) listing's stock so the end-of-suite flows
    # have ample availability regardless of what earlier orders consumed.
    _db = _SLx()
    try:
        _l = _db.get(_Lst, listing["id"])
        _l.total_qty = float(_l.total_qty) + 10000
        _db.commit()
    finally:
        _db.close()
    xl = {"id": listing["id"]}
    lav0 = client.get(f"/api/listings/{xl['id']}").json().get("available_qty")

    # An order that reserves stock but is never paid must be auto-cancelled and the
    # stock released, so a silent buyer can't lock a farmer's produce forever.
    ue = client.post("/api/offers/buy-now", headers=hdr(buyer),
                     json={"listing_id": xl["id"], "quantity": 100}).json()
    ue_order = ue["order"]["id"]
    client.post(f"/api/orders/{ue_order}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
    client.post(f"/api/agent/orders/{ue_order}/inspection", headers=hdr(agent),
                json={"client_draft_id": "draft-ue-1", "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
    client.post(f"/api/orders/{ue_order}/buyer-approve", headers=hdr(buyer))
    client.post(f"/api/orders/{ue_order}/confirm-quote", headers=hdr(buyer), json={"route_km": 40})
    oj = client.get(f"/api/orders/{ue_order}", headers=hdr(buyer)).json()
    check("unpaid order sits at payment_pending (holding reserved stock)",
          oj["status"] == "payment_pending")
    # Backdate the time it entered payment_pending so the 48h sweep fires now.
    _db = _SLx()
    try:
        ev = _db.scalars(_sel(_OSE).where(_OSE.order_id == ue_order,
                                          _OSE.to_status == "payment_pending")).all()[-1]
        ev.at = _utc() - _td(hours=72)
        _db.commit()
    finally:
        _db.close()
    sr = client.post("/api/admin/scheduler/run", headers=hdr(superadmin)).json()
    check("scheduler reports expired unpaid orders", sr.get("expired_unpaid_orders", 0) >= 1)
    oj = client.get(f"/api/orders/{ue_order}", headers=hdr(buyer)).json()
    check("unpaid order auto-cancelled by the sweep", oj["status"] == "cancelled")
    lav1 = client.get(f"/api/listings/{xl['id']}").json().get("available_qty")
    check("auto-expiry released the reserved stock back to the listing",
          lav0 is None or lav1 is None or float(lav1) >= float(lav0))

    # A stale open buyer request is swept to EXPIRED.
    rfq = client.post("/api/rfqs", headers=hdr(buyer), json={
        "commodity_id": paddy["id"], "requested_qty": 50, "unit": "kg",
        "price_min": 10, "price_max": 20}).json()
    _db = _SLx()
    try:
        row = _db.get(_RFQ, rfq["id"])
        row.created_at = _utc() - _td(days=60)
        _db.commit()
    finally:
        _db.close()
    sr = client.post("/api/admin/scheduler/run", headers=hdr(superadmin)).json()
    check("scheduler reports expired stale requests", sr.get("expired_rfqs", 0) >= 1)
    rj = client.get(f"/api/rfqs/{rfq['id']}", headers=hdr(buyer)).json()
    check("stale request swept to expired", rj["status"] == "expired")

    print("\n== DPDP: data export + account erasure ==")
    erase_tok = login(client, "919870000071", role="buyer_household", name="Erase Me")
    exp = client.get("/api/auth/me/export", headers=hdr(erase_tok))
    check("user can export their own data", exp.status_code == 200 and "account" in exp.json())
    check("export is scoped to the user (no foreign orders)",
          exp.json().get("orders") == [])
    check("deletion needs explicit confirmation",
          client.post("/api/auth/me/delete", headers=hdr(erase_tok), json={}).status_code == 400)
    # A user with an in-flight order cannot be erased until it resolves.
    check("erasure blocked while an order is in progress",
          client.post("/api/auth/me/delete", headers=hdr(buyer),
                      json={"confirm": True}).status_code == 409)
    dr = client.post("/api/auth/me/delete", headers=hdr(erase_tok), json={"confirm": True})
    check("clean account is erased", dr.status_code == 200 and dr.json().get("deleted") is True)
    check("sessions revoked after erasure (token no longer valid)",
          client.get("/api/auth/me", headers=hdr(erase_tok)).status_code == 401)

    print("\n== GST: HSN + place-of-supply split; gated statutory withholding ==")
    from app.core.database import SessionLocal as _SL
    from app.models.order import Order as _Ord
    from app.services.invoicing import tax_breakdown as _taxb
    from app.core.money import money as _mny
    _db = _SL()
    try:
        _o = _db.get(_Ord, aa_order)
        tb = _taxb(_db, _o)
        tax_total = _mny(tb["tax_total"])
        split_sum = _mny(tb["cgst"]) + _mny(tb["sgst"]) + _mny(tb["igst"])
        check("GST split (CGST+SGST+IGST) reconciles to the tax total", split_sum == tax_total)
        check("intra-state supply uses CGST+SGST, not IGST",
              _mny(tb["igst"]) == _mny(0) if tb["intra_state"] else _mny(tb["igst"]) == tax_total)
    finally:
        _db.close()
    # A commodity with an HSN code prints it on the invoice PDF.
    from app.services.invoice_pdf import build_invoice_pdf as _bip
    _db = _SL()
    try:
        _o = _db.get(_Ord, aa_order)
        pdf = _bip(order=_o, buyer_name="B", seller_name="S", commodity_name="Paddy",
                   paid=True, invoice_number="KS/LAN/2026-27/200000000999",
                   hsn_code="1006", tax_split=_taxb(_db, _o))
        check("invoice PDF builds with HSN + tax split", isinstance(pdf, (bytes, bytearray)) and len(pdf) > 500)
    finally:
        _db.close()
    # Gated statutory withholding: with TCS/TDS rates set, a fresh settlement deducts
    # them from the seller payout and the ledger still balances.
    from app.core.config import settings as _xp
    _orig_rates = (_xp.tcs_gst_rate, _xp.tds_194o_rate)
    _xp.tcs_gst_rate, _xp.tds_194o_rate = 1.0, 1.0
    try:
        wo = client.post("/api/offers/buy-now", headers=hdr(buyer),
                         json={"listing_id": xl["id"], "quantity": 100}).json()["order"]["id"]
        client.post(f"/api/orders/{wo}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
        client.post(f"/api/agent/orders/{wo}/inspection", headers=hdr(agent),
                    json={"client_draft_id": "draft-wh-1", "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
        client.post(f"/api/orders/{wo}/buyer-approve", headers=hdr(buyer))
        client.post(f"/api/orders/{wo}/confirm-quote", headers=hdr(buyer), json={"route_km": 40})
        client.post(f"/api/orders/{wo}/pay", headers=hdr(buyer))
        client.post(f"/api/orders/{wo}/packing-complete", headers=hdr(agent), json={})
        client.post(f"/api/orders/{wo}/assign-courier", headers=hdr(buyer), json={"courier_id": carrier_id})
        for ev in ("picked_up", "in_transit", "out_for_delivery", "delivered"):
            client.post(f"/api/orders/{wo}/shipment/event", headers=hdr(transport), json={"event": ev})
        client.post(f"/api/orders/{wo}/acceptance", headers=hdr(buyer))
        oj = client.get(f"/api/orders/{wo}", headers=hdr(buyer)).json()
        check("order settles with withholding enabled", oj["status"] == "settled")
        accts = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
        check("ledger balanced with TCS/TDS withholding", accts["balanced"] is True)
        names = set(accts.get("accounts", {}).keys())
        check("TCS + TDS payable legs posted", "tcs_payable" in names and "tds_payable" in names)
    finally:
        _xp.tcs_gst_rate, _xp.tds_194o_rate = _orig_rates

    print("\n== Reviews: moderation + seller reliability ==")
    sj = client.get(f"/api/orders/{aa_order}", headers=hdr(buyer)).json()
    seller_uid = sj["seller_id"]
    rv = client.post("/api/reviews", headers=hdr(buyer),
                     json={"order_id": aa_order, "subject_type": "farmer", "rating": 5,
                           "comment": "Great produce"})
    check("buyer can review the seller after settlement", rv.status_code == 201)
    rid = rv.json()["id"]
    before = client.get("/api/reviews", params={"subject_type": "farmer", "subject_id": seller_uid}).json()
    check("review counts toward the seller's public rating", before["summary"]["count"] >= 1)
    check("seller card exposes fulfilment reliability", "fulfilment" in before)
    # A farmer can't moderate; ops can hide an abusive review.
    check("non-ops cannot moderate a review",
          client.post(f"/api/reviews/{rid}/moderate", headers=hdr(buyer),
                      json={"hidden": True}).status_code == 403)
    mod = client.post(f"/api/reviews/{rid}/moderate", headers=hdr(superadmin),
                      json={"hidden": True, "note": "spam"})
    check("ops hide a review", mod.status_code == 200 and mod.json()["hidden"] is True)
    after = client.get("/api/reviews", params={"subject_type": "farmer", "subject_id": seller_uid}).json()
    check("hidden review drops out of the public aggregate",
          after["summary"]["count"] == before["summary"]["count"] - 1)
    rep = client.get(f"/api/reviews/seller/{seller_uid}").json()
    check("seller reputation endpoint returns rating + fulfilment",
          "rating" in rep and "fulfilment" in rep and "reliability_pct" in rep["fulfilment"])

    print("\n== Payment/settlement reconciliation + exception queue ==")
    rc = client.post("/api/admin/payments/reconcile", headers=hdr(superadmin)).json()
    if rc["exceptions"]["open"]:  # diagnostic: surface anything unexpected on a clean run
        import pprint
        pprint.pprint(client.get("/api/admin/payments/exceptions",
                                 headers=hdr(superadmin)).json()["exceptions"])
    check("reconciliation reports a balanced ledger", rc["ledger"]["balanced"] is True)
    check("a clean ledger yields zero open exceptions", rc["exceptions"]["open"] == 0)
    check("exceptions queue is empty",
          client.get("/api/admin/payments/exceptions", headers=hdr(superadmin)).json()["exceptions"] == [])
    check("reconcile is finance-only (farmer blocked)",
          client.post("/api/admin/payments/reconcile", headers=hdr(farmer)).status_code in (401, 403))

    # Inject an out-of-band unbalanced ledger row and prove reconciliation catches it.
    from sqlalchemy import select as _sel
    from app.core.database import SessionLocal
    from app.models.common import LedgerDirection, utcnow
    from app.models.finance import LedgerEntry
    _s = SessionLocal()
    _s.add(LedgerEntry(txn_group="recon-smoke-bad", order_id=None, account="seller_payable",
                       direction=LedgerDirection.DEBIT, amount=123.45, currency="INR",
                       memo="injected fault", at=utcnow()))
    _s.commit()
    _s.close()
    rc2 = client.post("/api/admin/payments/reconcile", headers=hdr(superadmin)).json()
    check("reconciliation detects the unbalanced ledger",
          rc2["ledger"]["balanced"] is False and rc2["exceptions"]["open"] >= 1
          and rc2["exceptions"]["critical"] >= 1 and rc2["new"] >= 1)
    exc = client.get("/api/admin/payments/exceptions", headers=hdr(superadmin)).json()
    bad = next((e for e in exc["exceptions"] if e["reference"] == "recon-smoke-bad"), None)
    check("the unbalanced txn surfaces as a critical exception",
          bad is not None and bad["kind"] == "unbalanced_txn" and bad["severity"] == "critical")
    check("exceptions list is staff-readable but resolve is finance-only",
          client.get("/api/admin/payments/exceptions", headers=hdr(agent)).status_code in (401, 403)
          and client.post(f"/api/admin/payments/exceptions/{bad['id']}/resolve",
                          headers=hdr(farmer), json={}).status_code in (401, 403))
    rr = client.post(f"/api/admin/payments/exceptions/{bad['id']}/resolve",
                     headers=hdr(superadmin), json={"note": "known injected test fault"})
    check("staff resolve an exception", rr.status_code == 200 and rr.json()["status"] == "resolved")

    # Remove the fault; re-running clears live issues but leaves the resolved one resolved.
    _s = SessionLocal()
    _bad = _s.scalar(_sel(LedgerEntry).where(LedgerEntry.txn_group == "recon-smoke-bad"))
    _s.delete(_bad)
    _s.commit()
    _s.close()
    rc3 = client.post("/api/admin/payments/reconcile", headers=hdr(superadmin)).json()
    check("ledger balances again once the fault is removed", rc3["ledger"]["balanced"] is True)
    open_now = client.get("/api/admin/payments/exceptions?status=open",
                          headers=hdr(superadmin)).json()["exceptions"]
    check("a resolved-and-gone exception does not reappear as open",
          all(e["reference"] != "recon-smoke-bad" for e in open_now))

    print("\n== Business trade credit (net terms): grant, pay-later, settle, overdue ==")
    # A dedicated published listing so these credit orders have their own stock.
    clr = client.post("/api/listings", headers=hdr(farmer), json={
        "commodity_id": paddy["id"], "grade_spec_id": grade_id,
        "total_qty": 1000, "min_order_qty": 100, "asking_price": 25.0,
        "mandal_id": mandal_id, "harvest_year": 2026, "quality_grade": "A"})
    credit_listing = clr.json()
    for _n in range(1, 4):
        client.post(f"/api/listings/{credit_listing['id']}/media", headers=hdr(farmer),
                    json={"object_key": f"sample/credit-{_n}.svg", "media_type": "image"})
    client.post(f"/api/listings/{credit_listing['id']}/publish", headers=hdr(farmer))

    def _credit_order_pending(draft):
        """Drive a fresh order from this listing to PAYMENT_PENDING (buyer approved)."""
        bn = client.post("/api/offers/buy-now", headers=hdr(buyer),
                         json={"listing_id": credit_listing["id"], "quantity": 100})
        oid = bn.json()["order"]["id"]
        client.post(f"/api/orders/{oid}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
        client.post(f"/api/agent/orders/{oid}/inspection", headers=hdr(agent),
                    json={"client_draft_id": draft, "gross_weight": 100, "tare_weight": 0, "outcome": "pass"})
        client.post(f"/api/orders/{oid}/buyer-approve", headers=hdr(buyer))
        return oid

    # The seeded business buyer has a ₹200000 / net-15 line (no outstanding yet).
    summ = client.get("/api/orders/credit/summary", headers=hdr(buyer)).json()
    check("business buyer has a seeded credit line (net-15, nothing outstanding)",
          summ.get("has_line") is True and summ["net_days"] == 15
          and float(summ["available"]) == float(summ["limit"]))

    # Place a credit order end-to-end: checkout on credit, then confirm on credit.
    ca = _credit_order_pending("draft-credit-a")
    cq = client.post(f"/api/orders/{ca}/confirm-quote", headers=hdr(buyer),
                     json={"route_km": 40, "payment_method": "credit"}).json()
    check("checkout records trade credit", cq["quote"]["payment_method"] == "credit")
    ca_total = float(cq["buyer_total"])
    buyer_id, farmer_id = cq["buyer_id"], cq["seller_id"]
    check("online pay refused on a credit order",
          client.post(f"/api/orders/{ca}/pay", headers=hdr(buyer)).status_code == 409)
    cc = client.post(f"/api/orders/{ca}/credit-confirm", headers=hdr(buyer)).json()
    check("credit-confirm moves the order to paid", cc["status"] == "paid")
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("credit receivable booked and ledger balanced",
          acct["balanced"] is True and float(acct["accounts"].get("credit_receivable", "0")) != 0)
    summ = client.get("/api/orders/credit/summary", headers=hdr(buyer)).json()
    check("outstanding reflects the credit order with a due date",
          float(summ["outstanding"]) == ca_total and summ["overdue_count"] == 0
          and summ["invoices"] and summ["invoices"][0]["due_at"])

    # The buyer settles; the receivable clears to cash and credit frees up again.
    client.post(f"/api/orders/{ca}/credit-settle", headers=hdr(buyer))
    acct = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("credit receivable cleared to cash after settle",
          acct["balanced"] is True and float(acct["accounts"].get("credit_receivable", "0")) == 0.0)
    check("a second settle on the same order is a 409",
          client.post(f"/api/orders/{ca}/credit-settle", headers=hdr(buyer)).status_code == 409)
    summ = client.get("/api/orders/credit/summary", headers=hdr(buyer)).json()
    check("available restored after settlement",
          float(summ["outstanding"]) == 0.0 and float(summ["available"]) == float(summ["limit"]))

    # Admin: lines are visible to staff; granting is superadmin-only and validated.
    cl = client.get("/api/admin/credit-lines", headers=hdr(superadmin)).json()
    check("admin credit-lines lists the business line with live figures",
          any(l["buyer_id"] == buyer_id for l in cl["lines"]))
    check("granting credit is superadmin-only (field leader blocked)",
          client.post("/api/admin/credit-lines", headers=hdr(manager),
                      json={"buyer_id": buyer_id, "limit_amount": 50000}).status_code in (401, 403))
    check("credit cannot be granted to a non-business buyer",
          client.post("/api/admin/credit-lines", headers=hdr(superadmin),
                      json={"buyer_id": farmer_id, "limit_amount": 50000}).status_code == 400)
    check("an invalid net term is rejected",
          client.post("/api/admin/credit-lines", headers=hdr(superadmin),
                      json={"buyer_id": buyer_id, "limit_amount": 50000, "net_days": 10}).status_code == 400)

    # Over-limit: cut the limit below an order's value and prove checkout blocks it,
    # yet the order can still complete another way (so it's never stuck).
    client.post("/api/admin/credit-lines", headers=hdr(superadmin),
                json={"buyer_id": buyer_id, "limit_amount": 10, "net_days": 15, "status": "active"})
    cb = _credit_order_pending("draft-credit-b")
    over = client.post(f"/api/orders/{cb}/confirm-quote", headers=hdr(buyer),
                       json={"route_km": 40, "payment_method": "credit"})
    check("a credit order over the available limit is blocked at checkout", over.status_code == 409)
    client.post("/api/admin/credit-lines", headers=hdr(superadmin),
                json={"buyer_id": buyer_id, "limit_amount": 200000, "net_days": 15, "status": "active"})
    cbq = client.post(f"/api/orders/{cb}/confirm-quote", headers=hdr(buyer),
                      json={"route_km": 40, "payment_method": "online"}).json()
    check("the blocked order can still check out online (not stuck)",
          cbq["quote"]["payment_method"] == "online")

    # Credit declined AFTER the quote is locked (limit cut between confirm-quote and
    # credit-confirm): the order must not strand in payment_pending — the buyer
    # re-quotes to online in place and pays.
    ce = _credit_order_pending("draft-credit-e")
    ceq = client.post(f"/api/orders/{ce}/confirm-quote", headers=hdr(buyer),
                      json={"route_km": 40, "payment_method": "credit"}).json()
    check("a credit quote locks while the buyer is eligible",
          ceq["quote"]["payment_method"] == "credit" and ceq["status"] == "payment_pending")
    client.post("/api/admin/credit-lines", headers=hdr(superadmin),
                json={"buyer_id": buyer_id, "limit_amount": 10, "net_days": 15, "status": "active"})
    dec = client.post(f"/api/orders/{ce}/credit-confirm", headers=hdr(buyer))
    check("credit-confirm is declined once the limit is cut mid-flow", dec.status_code == 409)
    client.post("/api/admin/credit-lines", headers=hdr(superadmin),
                json={"buyer_id": buyer_id, "limit_amount": 200000, "net_days": 15, "status": "active"})
    req = client.post(f"/api/orders/{ce}/confirm-quote", headers=hdr(buyer),
                      json={"payment_method": "online"})
    check("a declined credit order re-quotes to online in place (not stuck)",
          req.status_code == 200 and req.json()["quote"]["payment_method"] == "online"
          and req.json()["status"] == "payment_pending")
    check("the re-quoted order pays online and reaches paid",
          client.post(f"/api/orders/{ce}/pay", headers=hdr(buyer)).json()["status"] == "paid")
    # A paid order can no longer be re-quoted (outside confirmed/payment_pending).
    check("a paid order can no longer be re-quoted",
          client.post(f"/api/orders/{ce}/confirm-quote", headers=hdr(buyer),
                      json={"payment_method": "cod"}).status_code == 409)

    # Overdue: force a credit invoice past due; reconciliation flags it (a warning),
    # it blocks new credit, and it clears once settled.
    cc2 = _credit_order_pending("draft-credit-c")
    client.post(f"/api/orders/{cc2}/confirm-quote", headers=hdr(buyer),
                json={"route_km": 40, "payment_method": "credit"})
    client.post(f"/api/orders/{cc2}/credit-confirm", headers=hdr(buyer))
    from datetime import timedelta as _td
    from app.models.finance import Payment as _Pay
    _s = SessionLocal()
    _p = _s.scalar(_sel(_Pay).where(_Pay.order_id == cc2, _Pay.provider == "credit"))
    _p.due_at = utcnow() - _td(days=3)
    _s.commit()
    _s.close()
    client.post("/api/admin/payments/reconcile", headers=hdr(superadmin))
    excC = client.get("/api/admin/payments/exceptions", headers=hdr(superadmin)).json()["exceptions"]
    over_ex = next((e for e in excC if e["kind"] == "credit_overdue"), None)
    check("reconciliation flags an overdue credit invoice (warning)",
          over_ex is not None and over_ex["severity"] == "warning")
    cd = _credit_order_pending("draft-credit-d")
    blocked = client.post(f"/api/orders/{cd}/confirm-quote", headers=hdr(buyer),
                          json={"route_km": 40, "payment_method": "credit"})
    check("an overdue buyer cannot place a new credit order", blocked.status_code == 409)
    client.post(f"/api/orders/{cc2}/credit-settle", headers=hdr(superadmin))
    client.post("/api/admin/payments/reconcile", headers=hdr(superadmin))
    still = client.get("/api/admin/payments/exceptions?status=open", headers=hdr(superadmin)).json()["exceptions"]
    check("the overdue exception clears once the invoice is settled",
          all(e["kind"] != "credit_overdue" for e in still))
    acctF = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()
    check("ledger balanced after staff settles the overdue credit", acctF["balanced"] is True)

    print("\n== Recurring (standing) orders: set, schedule, pause, resume, cancel ==")
    # Standing order off the first settled order (buyer owns it; its paddy listing
    # is still open with stock, so a fired reorder creates an offer).
    rset = client.post(f"/api/orders/{order_id}/recurring", headers=hdr(buyer),
                       json={"interval_days": 7})
    check("buyer sets a standing order (active, next run scheduled)",
          rset.status_code == 200 and rset.json()["status"] == "active"
          and rset.json()["interval_days"] == 7 and rset.json()["next_run_at"])
    rid = rset.json()["id"]
    check("an invalid repeat interval is rejected",
          client.post(f"/api/orders/{order_id}/recurring", headers=hdr(buyer),
                      json={"interval_days": 10}).status_code == 400)
    check("setting it again upserts (no duplicate standing order)",
          client.post(f"/api/orders/{order_id}/recurring", headers=hdr(buyer),
                      json={"interval_days": 14}).json()["id"] == rid)
    check("standing order appears in the buyer's list",
          any(r["id"] == rid for r in client.get("/api/orders/recurring", headers=hdr(buyer)).json()))

    # Force it due and run the scheduler: it fires, creates an offer, advances.
    from datetime import timedelta as _td2
    from app.models.order import RecurringOrder as _RO
    _s = SessionLocal()
    _ro = _s.get(_RO, rid)
    _ro.next_run_at = utcnow() - _td2(minutes=1)
    _s.commit()
    _s.close()
    sr_r = client.post("/api/admin/scheduler/run", headers=hdr(superadmin)).json()
    check("scheduler fires a due standing order", sr_r.get("recurring_orders_fired", 0) >= 1)
    after = next(r for r in client.get("/api/orders/recurring", headers=hdr(buyer)).json() if r["id"] == rid)
    check("a fired standing order advances its schedule + records a result",
          after["last_run_at"] and after["last_result"] and "offer" in after["last_result"]
          and after["next_run_at"] > utcnow().isoformat())

    # Pause: a paused standing order does not fire even when due.
    client.post(f"/api/orders/recurring/{rid}", headers=hdr(buyer), json={"status": "paused"})
    _s = SessionLocal()
    _ro = _s.get(_RO, rid)
    _ro.next_run_at = utcnow() - _td2(minutes=1)
    _s.commit()
    _s.close()
    sr_p = client.post("/api/admin/scheduler/run", headers=hdr(superadmin)).json()
    paused = next(r for r in client.get("/api/orders/recurring", headers=hdr(buyer)).json() if r["id"] == rid)
    check("a paused standing order does not fire", paused["status"] == "paused"
          and paused["next_run_at"] < utcnow().isoformat())  # untouched (still in the past)
    check("resume rolls a past next-run forward (no immediate burst)",
          client.post(f"/api/orders/recurring/{rid}", headers=hdr(buyer),
                      json={"status": "active"}).json()["next_run_at"] > utcnow().isoformat())
    check("another buyer cannot touch this standing order",
          client.post(f"/api/orders/recurring/{rid}", headers=hdr(farmer),
                      json={"status": "cancelled"}).status_code == 404)
    check("buyer cancels the standing order",
          client.post(f"/api/orders/recurring/{rid}", headers=hdr(buyer),
                      json={"status": "cancelled"}).json()["status"] == "cancelled")
    print("\n== Transport-cost pooling (delivery runs) ==")
    def _paid_order_to(dest_mandal, q, draft):
        """A prepaid, paid order to `dest_mandal` (left pre-pickup, so poolable)."""
        bn = client.post("/api/offers/buy-now", headers=hdr(buyer),
                         json={"listing_id": listing["id"], "quantity": q})
        oid = bn.json()["order"]["id"]
        client.post(f"/api/orders/{oid}/assign-inspection", headers=hdr(manager), json={"agent_id": 3})
        client.post(f"/api/agent/orders/{oid}/inspection", headers=hdr(agent),
                    json={"client_draft_id": draft, "gross_weight": q, "tare_weight": 0, "outcome": "pass"})
        client.post(f"/api/orders/{oid}/buyer-approve", headers=hdr(buyer))
        client.post(f"/api/orders/{oid}/confirm-quote", headers=hdr(buyer),
                    json={"to_mandal_id": dest_mandal, "route_km": 40, "payment_method": "online"})
        client.post(f"/api/orders/{oid}/pay", headers=hdr(buyer))
        return oid

    pa = _paid_order_to(mandal_id, 100, "draft-pool-a")
    pb = _paid_order_to(mandal_id, 200, "draft-pool-b")
    bal0 = client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"]
    check("ledger balanced before pooling", bal0 is True)
    # Pooling needs at least two orders.
    check("pooling a single order is rejected",
          client.post("/api/admin/delivery-runs", headers=hdr(superadmin),
                      json={"order_ids": [pa]}).status_code == 400)
    run = client.post("/api/admin/delivery-runs", headers=hdr(superadmin),
                      json={"order_ids": [pa, pb]})
    check("ops pool two same-destination orders into a run",
          run.status_code == 200 and run.json()["order_count"] == 2)
    rj = run.json()
    pooled = float(rj["pooled_trip_cost"])
    rebated = float(rj["total_rebated"])
    shares = sum(float(o["fair_share"]) for o in rj["orders"])
    check("pooled trip cost is one trip (the longest leg), shares sum to it",
          rebated > 0 and abs(shares - pooled) < 0.05)
    check("each buyer paid more than their pooled share (a real saving)",
          all(float(o["transport_charge"]) >= float(o["fair_share"]) for o in rj["orders"]))
    check("ledger stays balanced after the pooling rebates",
          client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"] is True)
    check("the pooled rebate shows on the buyer's order as a refund",
          any(float(r["amount"]) > 0 for r in client.get(f"/api/orders/{pb}", headers=hdr(buyer)).json().get("refunds", [])))
    check("a pooled order cannot be pooled again",
          client.post("/api/admin/delivery-runs", headers=hdr(superadmin),
                      json={"order_ids": [pa, pb]}).status_code == 400)
    # Settle one pooled order end-to-end: transport is paid the fair share, and the
    # ledger stays balanced (the key correctness check for the whole flow).
    client.post(f"/api/orders/{pa}/packing-complete", headers=hdr(agent), json={})
    client.post(f"/api/orders/{pa}/assign-courier", headers=hdr(buyer),
                json={"courier_id": carrier_id, "vehicle_class": "mini_truck"})
    for ev in ("picked_up", "in_transit", "out_for_delivery", "delivered"):
        client.post(f"/api/orders/{pa}/shipment/event", headers=hdr(transport), json={"event": ev})
    client.post(f"/api/orders/{pa}/acceptance", headers=hdr(buyer))
    check("ledger balanced after settling a pooled order (transport paid fair share)",
          client.get("/api/admin/ledger/accounts", headers=hdr(superadmin)).json()["balanced"] is True)

    print("\n== Procurement ledger (v2 agent->farmer, two-sided) ==")
    from sqlalchemy import select as _select
    from app.core.database import SessionLocal
    from app.core.money import D as _D, money as _money, qty as _qty
    from app.models.catalog import Commodity as _Commodity
    from app.models.common import LedgerDirection as _LD
    from app.models.finance import LedgerEntry as _LedgerEntry
    from app.models.hub import Hub as _Hub, Intake as _Intake
    from app.models.user import User as _User
    from app.services import ledger as _ledger, procurement as _procurement
    from app.api.admin import _disburse_payouts

    def _global_balance(_db):
        bal = _money(0)
        for row in _db.scalars(_select(_LedgerEntry)):
            amt = _money(row.amount)
            bal += amt if row.direction == _LD.CREDIT else -amt
        return bal

    _db = SessionLocal()
    try:
        _f = _db.scalar(_select(_User).where(_User.phone == "919000000003"))
        _com = _db.scalar(_select(_Commodity))
        _hub = _Hub(name="Test Kendra", status="active")
        _db.add(_hub); _db.flush()
        _intake = _Intake(
            hub_id=_hub.id, farmer_id=_f.id, agent_id=_f.id, commodity_id=_com.id,
            net_weight=_D("100"), procurement_price_per_kg=_D("20"),
            procurement_total=_D("2000"), status="received",
        )
        _db.add(_intake); _db.flush()
        check("the ledger is globally balanced to start", _global_balance(_db) == _money(0))
        check("farmer procurement accounts start empty",
              _ledger.account_balance(_db, "farmer_procurement_payable") == _money(0)
              and _ledger.account_balance(_db, "godown_inventory") == _money(0)
              and _ledger.account_balance(_db, "farmer_clearing") == _money(0))

        _procurement.post_intake_payable(_db, _intake); _db.flush()
        check("intake posts the farmer procurement payable",
              _ledger.account_balance(_db, "farmer_procurement_payable") == _money("2000"))
        check("intake debits the godown inventory asset",
              _ledger.account_balance(_db, "godown_inventory") == _money("-2000"))
        check("ledger stays balanced after intake", _global_balance(_db) == _money(0))
        _procurement.post_intake_payable(_db, _intake); _db.flush()
        check("posting the same intake again is idempotent",
              _ledger.account_balance(_db, "farmer_procurement_payable") == _money("2000"))

        _po = _procurement.approve_farmer_payment(_db, _intake); _db.flush()
        check("approving payment clears the procurement payable",
              _ledger.account_balance(_db, "farmer_procurement_payable") == _money(0))
        check("the approved amount moves to farmer_clearing",
              _ledger.account_balance(_db, "farmer_clearing") == _money("2000"))
        check("a pending farmer payout is accrued",
              _po is not None and _po.payee_type == "farmer" and _po.status == "pending"
              and _money(_po.amount) == _money("2000"))
        check("ledger stays balanced after approval", _global_balance(_db) == _money(0))
        check("approving again is idempotent (no duplicate payout)",
              _procurement.approve_farmer_payment(_db, _intake) is _po)

        _cash_before = _ledger.account_balance(_db, "cash_clearing")
        _disburse_payouts(_db, [_po], created_by=_f.id, note="smoke farmer payout"); _db.flush()
        check("disbursement clears farmer_clearing",
              _ledger.account_balance(_db, "farmer_clearing") == _money(0))
        check("the farmer's cash is paid out of cash_clearing",
              _ledger.account_balance(_db, "cash_clearing") - _cash_before == _money("2000"))
        check("the farmer payout is marked processed", _po.status == "processed")
        check("ledger stays balanced after disbursement", _global_balance(_db) == _money(0))
        _db.rollback()  # self-contained section; leave the smoke DB untouched
    finally:
        _db.close()

    print("\n== Shelf orders (v2 hub model: buy -> pay -> settle) ==")
    from app.models.common import OrderStatus as _OS
    from app.models.finance import Payout as _Payout
    from app.models.hub import StockItem as _SI
    from app.models.location import Mandal as _Mandal
    from app.models.order import Order as _Order
    from app.services import order_acceptance as _oa, shelf_orders as _so
    from app.services.state_machine import transition as _trans

    # Stand up a godown + shelf item (no admin API for hubs yet — that lands in a
    # later PR), then exercise the buyer-facing flow over HTTP.
    _db = SessionLocal()
    try:
        _buyer_u = _db.scalar(_select(_User).where(_User.phone == "919000000004"))
        _agent_u = _db.scalar(_select(_User).where(_User.phone == "919000000002"))
        _com = _db.scalar(_select(_Commodity))
        _mandal = (_db.scalar(_select(_Mandal).where(_Mandal.latitude.isnot(None)))
                   or _db.scalar(_select(_Mandal)))
        _hub = _Hub(name="Smoke Kendra", status="active", lead_agent_id=_agent_u.id,
                    mandal_id=_mandal.id if _mandal else None,
                    latitude=_mandal.latitude if _mandal else None,
                    longitude=_mandal.longitude if _mandal else None)
        _db.add(_hub); _db.flush()
        _stock = _SI(hub_id=_hub.id, commodity_id=_com.id, unit="kg",
                     total_qty=_D("100"), shelf_price=_D("50"), avg_cost_per_unit=_D("30"),
                     min_order_qty=_D("0"), status="active", created_by=_agent_u.id)
        _db.add(_stock); _db.commit()
        _stock_id, _mandal_id, _agent_id, _buyer_id = _stock.id, _hub.mandal_id, _agent_u.id, _buyer_u.id
    finally:
        _db.close()

    _r = client.post(f"/api/stock/{_stock_id}/buy", json={"quantity": 30}, headers=hdr(buyer))
    check("buyer can purchase shelf stock", _r.status_code == 201)
    _ord = _r.json()["order"]
    _oid = _ord["id"]
    check("shelf order is born CONFIRMED (skips the 5 inspection states + buyer approval)",
          _ord["status"] == str(_OS.CONFIRMED))
    check("the order snapshots its hub source",
          _ord["accepted_terms"].get("source") == "hub")
    _gs = client.get(f"/api/stock/{_stock_id}", headers=hdr(buyer)).json()
    check("shelf availability drops by the reserved quantity", _gs["available_qty"] == "70.000")

    _cq = client.post(f"/api/orders/{_oid}/confirm-quote",
                      json={"to_mandal_id": _mandal_id, "payment_method": "online"}, headers=hdr(buyer))
    check("a born-confirmed shelf order can be quoted", _cq.status_code == 200)
    _q = _cq.json()["quote"]
    check("a shelf quote carries no per-order inspection fee", _money(_q["inspection_fee"]) == _money(0))

    _pay = client.post(f"/api/orders/{_oid}/pay", headers=hdr(buyer))
    check("shelf order payment is captured",
          _pay.status_code == 200 and _pay.json()["status"] == str(_OS.PAID))

    _db = SessionLocal()
    try:
        def _obal(acct):
            return _ledger.account_balance(_db, acct, order_id=_oid)
        check("shelf sale credits platform sales revenue (not a seller payable)",
              _obal("platform_sales_revenue") == _money(_q["net_product_value"]))
        check("shelf sale accrues no seller payable", _obal("seller_payable") == _money(0))
        check("the ledger stays globally balanced after a shelf payment",
              _global_balance(_db) == _money(0))

        # Drive the order to delivered, then settle (acceptance). The farmer was
        # paid at intake, so settlement must NOT create a seller payout — it moves
        # stock reserved -> sold and relieves godown inventory at cost (COGS).
        _o = _db.get(_Order, _oid)
        for _st in (_OS.PACKING, _OS.READY_FOR_PICKUP, _OS.PICKED_UP, _OS.IN_TRANSIT,
                    _OS.OUT_FOR_DELIVERY, _OS.DELIVERED_PENDING_ACCEPTANCE):
            _trans(_db, _o, _st, actor_id=_agent_id)
        _db.flush()
        _hist = [e.to_status for e in _o.status_events]
        check("a shelf order never enters an inspection state",
              not any("inspection" in (s or "") for s in _hist))

        _oa.accept_and_settle(_db, _o, actor_id=_buyer_id)
        _db.commit()
        check("the settled shelf order reaches SETTLED", _o.status == str(_OS.SETTLED))
        _si2 = _db.get(_SI, _stock_id)
        check("settlement moves shelf stock reserved -> sold",
              _qty(_si2.sold_qty) == _qty("30") and _qty(_si2.reserved_qty) == _qty(0))
        check("COGS debits the expense at procurement cost (30kg x Rs.30)",
              _obal("cogs") == _money("-900"))
        check("COGS relieves the godown inventory asset by the same amount",
              _obal("godown_inventory") == _money("900"))
        check("a shelf sale accrues no seller payout (the platform owns the goods)",
              _db.scalar(_select(_Payout).where(_Payout.order_id == _oid)) is None)
        check("the ledger stays globally balanced after shelf settlement",
              _global_balance(_db) == _money(0))
    finally:
        _db.close()

    print("\n== Shelf discovery (v2 hub model: nearest-first + radius widening) ==")
    from app.core.config import settings as _settings

    # Two commodities distinct from the one the shelf-order section used, so these
    # geo checks aren't perturbed by that leftover stock.
    _db = SessionLocal()
    try:
        _agent_u = _db.scalar(_select(_User).where(_User.phone == "919000000002"))
        _coms = list(_db.scalars(_select(_Commodity).order_by(_Commodity.id)))
        _com_near, _com_far = _coms[1], _coms[2]

        def _mk_hub(name, lat, lng):
            h = _Hub(name=name, status="active", lead_agent_id=_agent_u.id,
                     latitude=_D(str(lat)), longitude=_D(str(lng)))
            _db.add(h); _db.flush()
            return h

        def _mk_stock(hub, com, total=100, reserved=0, status="active"):
            s = _SI(hub_id=hub.id, commodity_id=com.id, unit="kg", total_qty=_D(str(total)),
                    reserved_qty=_D(str(reserved)), shelf_price=_D("40"), min_order_qty=_D("0"),
                    status=status, created_by=_agent_u.id)
            _db.add(s); _db.flush()
            return s

        # Origin (17.0, 78.0). A ~= 0 km, B ~= 53 km (both < 100 base radius).
        _hub_a = _mk_hub("Near Kendra A", 17.0, 78.0)
        _hub_b = _mk_hub("Near Kendra B", 17.0, 78.5)
        _mk_stock(_hub_a, _com_near)
        _mk_stock(_hub_b, _com_near)
        # An out-of-stock item right at the origin must never surface.
        _oos = _mk_stock(_hub_a, _com_near, total=10, reserved=10)
        # Far hub (~212 km) stocks a different commodity — only reachable by widening.
        _hub_c = _mk_hub("Far Kendra C", 17.0, 80.0)
        _mk_stock(_hub_c, _com_far)
        _db.commit()
        _near_id, _far_id = _com_near.id, _com_far.id
        _oos_pub, _a_pub, _b_pub, _c_pub = _oos.public_id, _hub_a.public_id, _hub_b.public_id, _hub_c.public_id
    finally:
        _db.close()

    _nr = client.get("/api/stock/nearby",
                     params={"lat": 17.0, "lng": 78.0, "commodity_id": _near_id}, headers=hdr(buyer))
    check("nearby returns stock near the buyer", _nr.status_code == 200)
    _body = _nr.json()
    _hubs = [it["hub_public_id"] for it in _body["items"]]
    check("both in-radius hubs are returned", _a_pub in _hubs and _b_pub in _hubs)
    check("results are sorted nearest-first", _hubs[0] == _a_pub)
    check("the base radius is used when stock is close", _body["radius_km"] == _settings.discovery_radius_base_km)
    check("every result is within the search radius",
          all(it["distance_km"] <= _body["radius_km"] for it in _body["items"]))
    check("out-of-stock items are excluded", _oos_pub not in _hubs)
    check("each result carries a distance-scaled delivery estimate",
          all(it.get("est_delivery_hours") and it["est_delivery_hours"] >= 2.0 for it in _body["items"]))
    check("no mandi/market price leaks into discovery",
          all("mandi" not in it and "market_price" not in it for it in _body["items"]))

    _fr = client.get("/api/stock/nearby",
                     params={"lat": 17.0, "lng": 78.0, "commodity_id": _far_id}, headers=hdr(buyer)).json()
    _far_hubs = [it["hub_public_id"] for it in _fr["items"]]
    check("radius widens when nothing is in stock nearby",
          _c_pub in _far_hubs and _fr["radius_km"] > _settings.discovery_radius_base_km)

    _mr = client.get("/api/stock/nearby",
                     params={"mandal_id": _mandal_id, "commodity_id": _near_id}, headers=hdr(buyer))
    check("manual location search by mandal resolves an origin", _mr.status_code == 200)

    _no_loc = client.get("/api/stock/nearby", params={"commodity_id": _far_id}, headers=hdr(agent))
    check("discovery asks for a location when none can be resolved", _no_loc.status_code == 400)

    print("\n== Multi-hub cart (v2 hub model: add -> split checkout) ==")
    # Two hubs; H1 holds two items (one shipment), H2 holds one (a second shipment).
    _db = SessionLocal()
    try:
        _agent_u = _db.scalar(_select(_User).where(_User.phone == "919000000002"))
        _coms = list(_db.scalars(_select(_Commodity).order_by(_Commodity.id)))

        def _mk_hub(name):
            h = _Hub(name=name, status="active", lead_agent_id=_agent_u.id)
            _db.add(h); _db.flush()
            return h

        def _mk_stock(hub, com, total=100, price=50):
            s = _SI(hub_id=hub.id, commodity_id=com.id, unit="kg", total_qty=_D(str(total)),
                    shelf_price=_D(str(price)), min_order_qty=_D("0"), status="active",
                    created_by=_agent_u.id)
            _db.add(s); _db.flush()
            return s

        _h1, _h2 = _mk_hub("Cart Kendra 1"), _mk_hub("Cart Kendra 2")
        _s1 = _mk_stock(_h1, _coms[3], price=50)
        _s2 = _mk_stock(_h1, _coms[4], price=60)
        _s3 = _mk_stock(_h2, _coms[5], price=70)
        _s4 = _mk_stock(_h1, _coms[6], total=100, price=80)  # will be sold out before checkout
        _db.commit()
        _s1id, _s2id, _s3id, _s4id = _s1.id, _s2.id, _s3.id, _s4.id
    finally:
        _db.close()

    check("adding a shelf item opens the cart",
          client.post("/api/cart/items", json={"stock_item_id": _s1id, "quantity": 30}, headers=hdr(buyer)).status_code == 201)
    client.post("/api/cart/items", json={"stock_item_id": _s2id, "quantity": 40}, headers=hdr(buyer))
    client.post("/api/cart/items", json={"stock_item_id": _s3id, "quantity": 30}, headers=hdr(buyer))
    _c4 = client.post("/api/cart/items", json={"stock_item_id": _s4id, "quantity": 30}, headers=hdr(buyer))
    _cart = client.get("/api/cart", headers=hdr(buyer)).json()
    check("the cart holds every added product", _cart["count"] == 4)
    check("the cart counts shipments per hub (H1 x3 items + H2 x1 = 2)", _cart["shipment_count"] == 2)
    check("the cart subtotal sums the line totals",
          _cart["subtotal"] == str(_money(_D("30") * _D("50") + _D("40") * _D("60")
                                     + _D("30") * _D("70") + _D("30") * _D("80"))))

    # Updating and removing a line.
    _c4_id = next(it["id"] for it in _cart["items"] if it["stock_item_id"] == _s4id)
    check("a cart line quantity can be changed",
          client.patch(f"/api/cart/items/{_c4_id}", json={"quantity": 50}, headers=hdr(buyer)).status_code == 200)
    check("over-ordering a line is rejected",
          client.patch(f"/api/cart/items/{_c4_id}", json={"quantity": 9999}, headers=hdr(buyer)).status_code == 409)

    # Auto-remove: sell out S4's stock behind the buyer's back, then view the cart.
    _db = SessionLocal()
    try:
        _si4 = _db.get(_SI, _s4id)
        _si4.reserved_qty = _si4.total_qty  # available -> 0
        _si4.status = "out_of_stock"
        _db.commit()
    finally:
        _db.close()
    _cart2 = client.get("/api/cart", headers=hdr(buyer)).json()
    check("a sold-out item is auto-removed from the cart on view",
          _s4id in _cart2.get("removed_sold_out", []) and _cart2["count"] == 3)

    # Checkout splits the remaining 3 items (across 2 hubs) into 3 shelf orders.
    _co = client.post("/api/cart/checkout", headers=hdr(buyer)).json()
    check("checkout creates one shelf order per cart item", _co["order_count"] == 3)
    check("shipment responsibility splits per hub/agent", _co["shipment_count"] == 2)
    check("every checkout order is a born-confirmed shelf order",
          all(o["status"] == str(_OS.CONFIRMED) for o in _co["orders"]))
    check("the cart is emptied after checkout",
          client.get("/api/cart", headers=hdr(buyer)).json()["count"] == 0)

    _db = SessionLocal()
    try:
        _o0 = _db.get(_Order, _co["orders"][0]["order_id"])
        check("a checkout order reserves its shelf stock and is shelf-sourced",
              _so.is_shelf_order(_o0) and _o0.lines[0].stock_item_id is not None)
        _si1 = _db.get(_SI, _s1id)
        check("the ordered item's stock is reserved", _qty(_si1.reserved_qty) == _qty("30"))
    finally:
        _db.close()

    print("\n== Godown operations (v2 hub model: intake -> stock -> pay) ==")
    _db = SessionLocal()
    try:
        _agent_u = _db.scalar(_select(_User).where(_User.phone == "919000000002"))
        _farmer_u = _db.scalar(_select(_User).where(_User.phone == "919000000003"))
        _com = list(_db.scalars(_select(_Commodity).order_by(_Commodity.id)))[7]
        _oh = _Hub(name="Ops Kendra", status="active", lead_agent_id=_agent_u.id)
        _db.add(_oh); _db.commit()
        _ohid, _farmer_id, _com_id = _oh.id, _farmer_u.id, _com.id
    finally:
        _db.close()

    _intake_body = {"farmer_id": _farmer_id, "commodity_id": _com_id,
                    "net_weight": 100, "quality_grade": "A", "procurement_price_per_kg": 25}
    _ci = client.post(f"/api/hubs/{_ohid}/intakes", json=_intake_body, headers=hdr(agent))
    check("an agent can record a farmer intake", _ci.status_code == 201)
    _intake = _ci.json()
    check("intake computes the procurement total (100kg x Rs.25)",
          _intake["procurement_total"] == "2500.00")
    check("a fresh intake starts unpaid", _intake["payment_status"] == "pending")
    _iid1 = _intake["id"]

    check("a buyer cannot record intakes (role-gated)",
          client.post(f"/api/hubs/{_ohid}/intakes", json=_intake_body, headers=hdr(buyer)).status_code == 403)

    _st = client.post(f"/api/hubs/intakes/{_iid1}/stock", json={"shelf_price": 40}, headers=hdr(agent))
    check("stocking a new intake creates a shelf item", _st.status_code == 200)
    _si = _st.json()["stock_item"]
    _ohs_stock_id = _si["id"]
    check("the new shelf item carries intake qty + cost basis (avg cost = Rs.25)",
          _si["total_qty"] == "100.000" and _si["avg_cost_per_unit"] == "25.00")

    # A second intake of the same commodity+grade appends and reweights the cost.
    _ci2 = client.post(f"/api/hubs/{_ohid}/intakes",
                       json={**_intake_body, "net_weight": 50, "procurement_price_per_kg": 31},
                       headers=hdr(agent)).json()
    _iid2 = _ci2["id"]
    _st2 = client.post(f"/api/hubs/intakes/{_iid2}/stock", json={}, headers=hdr(agent)).json()
    check("a second intake appends to the same shelf item",
          _st2["stock_item"]["id"] == _ohs_stock_id and _st2["stock_item"]["total_qty"] == "150.000")
    check("stocking recomputes the weighted-average cost ((100x25+50x31)/150 = 27)",
          _st2["stock_item"]["avg_cost_per_unit"] == "27.00")
    check("re-stocking an already-stocked intake is refused",
          client.post(f"/api/hubs/intakes/{_iid1}/stock", json={}, headers=hdr(agent)).status_code == 409)

    _pz = client.post(f"/api/hubs/intakes/{_iid1}/pay", headers=hdr(agent))
    check("the agent can approve the farmer's payment", _pz.status_code == 200)
    check("an approved intake shows payment approved", _pz.json()["payment_status"] == "approved")

    # Manual stock management.
    _up = client.patch(f"/api/hubs/stock/{_ohs_stock_id}",
                       json={"shelf_price": 45, "status": "paused"}, headers=hdr(agent))
    check("the agent can manually update shelf price + pause stock",
          _up.status_code == 200 and _up.json()["shelf_price"] == "45.00" and _up.json()["status"] == "paused")
    check("a recount below committed stock is refused",
          client.patch(f"/api/hubs/stock/{_ohs_stock_id}", json={"set_total_qty": -1},
                       headers=hdr(agent)).status_code == 409)

    _mh = client.get("/api/hubs/mine", headers=hdr(agent))
    check("an agent sees the godowns they operate",
          _mh.status_code == 200 and any(h["id"] == _ohid for h in _mh.json()))
    check("a buyer has no godowns to operate",
          client.get("/api/hubs/mine", headers=hdr(buyer)).status_code == 403)

    _fi = client.get("/api/hubs/farmer-intakes", headers=hdr(farmer))
    check("a farmer sees their handed-over goods", _fi.status_code == 200)
    _fij = _fi.json()
    check("the farmer view shows the agent who received the goods",
          all(it.get("agent_name") for it in _fij["items"]) and _fij["count"] >= 2)
    check("the farmer view totals what is still owed (both intakes unpaid = 4050)",
          _fij["pending_amount"] == "4050.00")
    check("an agent cannot open the farmer-only view",
          client.get("/api/hubs/farmer-intakes", headers=hdr(agent)).status_code == 403)

    print("\n== Buyer sees the shelf storefront, not mandi prices (v2) ==")
    _buyer_actions = client.get("/api/dashboard", headers=hdr(buyer)).json()["actions"]
    _buyer_hrefs = [a["href"] for a in _buyer_actions]
    check("the buyer dashboard offers the godown shelf storefront", "/shop" in _buyer_hrefs)
    check("the buyer dashboard offers their cart", "/cart" in _buyer_hrefs)
    check("the buyer dashboard does NOT surface mandi/market prices", "/prices" not in _buyer_hrefs)
    # Market prices stay available to farmers (and field staff) in their own dashboard.
    _farmer_hrefs = [a["href"] for a in client.get("/api/dashboard", headers=hdr(farmer)).json()["actions"]]
    check("the farmer dashboard still offers market prices", "/prices" in _farmer_hrefs)

    print("\n== Escalation matrix (v2: open -> route up the ladder -> resolve) ==")
    _eb = {"object_type": "order", "object_id": "KS-ESC-TEST", "category": "delivery",
           "subject": "Order stuck in transit", "priority": "high", "start_level": 2}
    _eo = client.post("/api/escalations", json=_eb, headers=hdr(buyer))
    check("anyone can open an escalation", _eo.status_code == 201)
    _esc = _eo.json()
    _escid = _esc["id"]
    check("it starts at the field-leader rung with an SLA clock",
          _esc["level"] == 2 and _esc["assignee_role"] == "field_leader"
          and _esc["sla_due_at"] and _esc["overdue"] is False)
    check("opening the same object again is idempotent",
          client.post("/api/escalations", json=_eb, headers=hdr(buyer)).json()["id"] == _escid)
    check("the opener sees it in their list",
          any(e["id"] == _escid for e in client.get("/api/escalations", headers=hdr(buyer)).json()))
    check("the responsible leader sees it in their queue",
          any(e["id"] == _escid for e in client.get("/api/escalations", headers=hdr(manager)).json()))
    check("a lower-rung agent cannot escalate it",
          client.post(f"/api/escalations/{_escid}/escalate", json={}, headers=hdr(agent)).status_code == 403)

    _up = client.post(f"/api/escalations/{_escid}/escalate",
                      json={"note": "No response from leader"}, headers=hdr(manager))
    check("the leader can push it up to the manager", _up.status_code == 200)
    check("escalating bumps the level and reassigns the role",
          _up.json()["level"] == 3 and _up.json()["assignee_role"] == "field_manager"
          and _up.json()["status"] == "escalated")

    _rz = client.post(f"/api/escalations/{_escid}/resolve",
                      json={"resolution": "Rerouted and delivered"}, headers=hdr(superadmin))
    check("a superadmin can resolve any escalation",
          _rz.status_code == 200 and _rz.json()["status"] == "resolved")
    check("resolving a closed escalation is refused",
          client.post(f"/api/escalations/{_escid}/resolve", json={}, headers=hdr(superadmin)).status_code == 409)

    # SLA auto-escalation: a breached clock bumps the item one rung.
    _db = SessionLocal()
    try:
        from app.models.escalation import Escalation as _Esc
        from app.models.common import utcnow as _utcnow
        from app.services import escalation as _esvc
        from datetime import timedelta as _td
        _e2 = _esvc.open_escalation(_db, object_type="intake", object_id="KS-SLA-TEST",
                                    category="payment", subject="SLA breach test",
                                    opened_by=None, priority="urgent", start_level=2)
        _db.flush()
        _e2.sla_due_at = _utcnow() - _td(hours=1)  # already overdue
        _db.commit()
        _before = _e2.level
        _bumped = _esvc.auto_escalate_overdue(_db)
        _db.refresh(_e2)
        check("an overdue escalation is auto-escalated up the ladder",
              _bumped >= 1 and _e2.level == _before + 1)
    finally:
        _db.close()

    print(f"\n==== {_checks['pass']} passed, {_checks['fail']} failed ====")
    return _checks["fail"] == 0


if __name__ == "__main__":
    ok = run()
    sys.exit(0 if ok else 1)
