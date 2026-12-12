"""Seed reference data + demo users for local development.

Idempotent: safe to run repeatedly. Run with `python -m app.seed`.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, run_migrations
from app.core.money import D
from app.core.rbac import Role
from app.models.catalog import Commodity, GradeSpec, Variety
from app.models.common import utcnow
from app.models.hub import Hub, StockItem
from app.models.location import District, Mandal, State
from app.models.pricing import PricingRule
from app.models.user import AgentProfile, BuyerProfile, FarmerProfile, User


def _get_or_create(db: Session, model, defaults=None, **keys):
    obj = db.scalar(select(model).filter_by(**keys))
    if obj:
        return obj, False
    obj = model(**keys, **(defaults or {}))
    db.add(obj)
    db.flush()
    return obj, True


def seed_locations(db: Session) -> dict:
    # (latitude, longitude) centroids let the distance service compute route_km.
    data = {
        "Andhra Pradesh": ("AP", {
            "Guntur": [("Tenali", 16.2430, 80.6400), ("Mangalagiri", 16.4300, 80.5500)],
            "Krishna": [("Gudivada", 16.4333, 80.9950)],
        }),
        "Telangana": ("TG", {
            "Nalgonda": [("Miryalaguda", 16.8716, 79.5650)],
            "Karimnagar": [("Huzurabad", 18.1950, 79.4050)],
        }),
    }
    # Fold in the Hyderabad-metro coverage preset (Telangana) so fresh installs
    # serve Hyderabad out of the box; existing DBs add it via the admin one-click.
    from app.core.geo_presets import HYDERABAD_METRO
    for sname, scode, dist, mandal, lat, lon in HYDERABAD_METRO:
        data.setdefault(sname, (scode, {}))[1].setdefault(dist, []).append((mandal, lat, lon))
    mandals: dict[str, Mandal] = {}
    for state_name, (code, districts) in data.items():
        state, _ = _get_or_create(db, State, name=state_name, code=code)
        for dname, mnames in districts.items():
            district, _ = _get_or_create(db, District, name=dname, state_id=state.id)
            for mname, lat, lon in mnames:
                m, created = _get_or_create(
                    db, Mandal, name=mname, district_id=district.id,
                    defaults={"serviceable": True, "latitude": D(lat), "longitude": D(lon)},
                )
                # Backfill coordinates for mandals seeded before this column existed.
                if m.latitude is None:
                    m.latitude = D(lat)
                    m.longitude = D(lon)
                mandals[mname] = m

    # Load the wider Telangana + Andhra Pradesh coverage menu as NON-serviceable
    # (present but inactive). The superadmin activates a region once agents/
    # transport are onboarded there; Hyderabad (folded in above) ships serviceable.
    from app.core.geo_presets import AP_TG_REGIONS
    for sname, scode, dist, mandal, lat, lon in AP_TG_REGIONS:
        state, _ = _get_or_create(db, State, name=sname, defaults={"code": scode})
        if not state.code:
            state.code = scode
        district, _ = _get_or_create(db, District, name=dist, state_id=state.id)
        m, created = _get_or_create(
            db, Mandal, name=mandal, district_id=district.id,
            defaults={"serviceable": False, "latitude": D(lat), "longitude": D(lon)},
        )
        if m.latitude is None:
            m.latitude, m.longitude = D(lat), D(lon)
        mandals.setdefault(mandal, m)
    return mandals


# (category, name, product_form, name_te, handling_class, [varieties], [grades])
_CATALOG = [
    ("paddy", "Paddy", "paddy", "వరి ధాన్యం", "dry_grain",
     [("BPT 5204", "బీపీటీ 5204"), ("MTU 1010", "ఎంటీయూ 1010"), ("Sona Masoori", "సోనా మసూరి")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 17, "max_foreign_matter_pct": 2})]),
    ("rice", "Milled Rice", "milled_rice", "బియ్యం", "dry_grain",
     [("Sona Masoori", "సోనా మసూరి"), ("HMT", "హెచ్ఎంటీ")],
     [("A", "Grade A", {"max_broken_pct": 5, "max_moisture_pct": 14})]),
    ("pulses", "Toor Dal", "whole", "కందిపప్పు", "dry_grain",
     [("LRG 41", "ఎల్ఆర్‌జీ 41")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 12, "max_foreign_matter_pct": 2})]),
    ("pulses", "Green Gram", "whole", "పెసలు", "dry_grain",
     [("WGG 42", "డబ్ల్యూజీజీ 42")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 12})]),
    ("pulses", "Bengal Gram", "whole", "శనగలు", "dry_grain",
     [("JG 11", "జేజీ 11")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 12})]),
    ("oilseeds", "Groundnut", "pods", "వేరుశెనగ", "dry_grain",
     [("K6", "కే6"), ("TMV 2", "టీఎంవీ 2")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 8, "max_oil_content_pct": None})]),
    ("cereals", "Maize", "grain", "మొక్కజొన్న", "dry_grain",
     [("DKC 9108", "డీకేసీ 9108")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 14, "max_foreign_matter_pct": 2})]),
    # ---- spices ----
    ("spices", "Red Chilli", "dried", "ఎండు మిర్చి", "dry_spice",
     [("Teja S17", "తేజా"), ("Byadgi", "బ్యాడ్గి"), ("334", "334")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 11, "min_colour_asta": 40})]),
    ("spices", "Turmeric", "dried_finger", "పసుపు", "dry_spice",
     [("Salem", "సేలం"), ("Rajapuri", "రాజాపురి"), ("Duggirala", "దుగ్గిరాల")],
     [("Finger", "Finger", {"min_curcumin_pct": 3, "max_moisture_pct": 10}),
      ("Bulb", "Bulb", {"min_curcumin_pct": 2.5, "max_moisture_pct": 10})]),
    ("spices", "Black Pepper", "dried_berry", "మిరియాలు", "dry_spice",
     [("Malabar Garbled", "మలబార్"), ("Tellicherry", "తెల్లిచెర్రి")],
     [("MG1", "Malabar Garbled 1", {"min_bulk_density_g_l": 500, "max_moisture_pct": 11})]),
    ("spices", "Coriander Seed", "dried_seed", "ధనియాలు", "dry_spice",
     [("Eagle", "ఈగల్"), ("Sadhana", "సాధన")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 9, "max_foreign_matter_pct": 2})]),
    ("spices", "Cumin Seed", "dried_seed", "జీలకర్ర", "dry_spice",
     [("Gujarat Local", "గుజరాత్")],
     [("99%", "99% Purity", {"min_purity_pct": 99, "max_moisture_pct": 9})]),
    ("spices", "Tamarind", "deseeded", "చింతపండు", "dry_spice",
     [("Seedless", "విత్తనరహిత")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 18})]),
    ("spices", "Dry Ginger", "dried", "సొంఠి", "dry_spice",
     [("Local", "లోకల్")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 10})]),
    ("spices", "Mustard", "dried_seed", "ఆవాలు", "dry_spice",
     [("Yellow", "పసుపు ఆవాలు")],
     [("FAQ", "Fair Average Quality", {"max_moisture_pct": 8})]),
]


# Minimum order quantity (kg) by category — the locked pilot MOQ rules.
_MOQ_BY_CATEGORY = {
    "rice": 25, "paddy": 25, "cereals": 25,
    "pulses": 10, "oilseeds": 10,
    "spices": 5, "vegetables": 2, "fruits": 2,
}


def seed_catalog(db: Session) -> dict:
    out = {}
    for category, name, form, name_te, hc, varieties, grades in _CATALOG:
        moq = _MOQ_BY_CATEGORY.get(category, 5)
        c, created = _get_or_create(
            db, Commodity, category=category, name=name, product_form=form,
            defaults={"name_te": name_te, "unit": "kg", "handling_class": hc,
                      "min_order_qty": D(moq)},
        )
        # Backfill MOQ for commodities seeded before this column existed.
        if not created and (c.min_order_qty is None or D(c.min_order_qty) == D(0)):
            c.min_order_qty = D(moq)
        for vname, vte in varieties:
            _get_or_create(db, Variety, commodity_id=c.id, name=vname, defaults={"name_te": vte})
        for code, label, attrs in grades:
            _get_or_create(db, GradeSpec, commodity_id=c.id, code=code,
                           defaults={"label": label, "attributes": attrs})
        out[name] = c
    # legacy keys used elsewhere in seeding
    out.update(paddy=out["Paddy"], rice=out["Milled Rice"],
               toor=out["Toor Dal"], chilli=out["Red Chilli"])
    return out


def _demo_farmers(db: Session, mandals: dict) -> list:
    """The demo farmers who hand produce to the godown (idempotent)."""
    farmer_defs = [
        ("919000000011", "Sita (Farmer)", "Tenali", "Kolakaluru"),
        ("919000000012", "Ramana (Farmer)", "Mangalagiri", "Nidamarru"),
        ("919000000013", "Anjali (Farmer)", "Gudivada", "Pedana"),
        ("919000000014", "Venkat (Farmer)", "Miryalaguda", "Vemulapalli"),
        ("919000000015", "Prasad (Farmer)", "Huzurabad", "Jammikunta"),
    ]
    farmers = []
    for phone, name, mandal_name, village in farmer_defs:
        u, _ = _get_or_create(db, User, phone=phone,
                              defaults={"name": name, "role": str(Role.FARMER),
                                        "onboarding_complete": True})
        m = mandals.get(mandal_name)
        if not db.scalar(select(FarmerProfile).where(FarmerProfile.user_id == u.id)):
            db.add(FarmerProfile(user_id=u.id, mandal_id=m.id if m else None,
                                 village=village, verification_status="verified"))
        farmers.append((u, m))
    db.flush()
    return farmers


def seed_shelf_stock(db: Session, catalog: dict, mandals: dict) -> int:
    """Hub-model demo: a Mandal Kendra godown holding shelf ``StockItem`` across
    commodities, so the buyer storefront (/shop) has stock near a demo location.
    Idempotent."""
    _demo_farmers(db, mandals)
    agent = db.scalar(select(User).where(User.phone == "919000000002"))

    tenali = mandals.get("Tenali")
    hub = db.scalar(select(Hub).where(Hub.name == "Tenali Mandal Kendra"))
    if hub is None:
        hub = Hub(name="Tenali Mandal Kendra",
                  mandal_id=tenali.id if tenali else None,
                  address="Mandal Kendra godown, Tenali",
                  latitude=D("16.243000"), longitude=D("80.640000"),
                  serviceable_radius_km=D(100),
                  lead_agent_id=agent.id if agent else None, status="active")
        db.add(hub)
        db.flush()

    def first(model, cid):
        return db.scalar(select(model).where(model.commodity_id == cid))

    # (commodity name, shelf qty kg, shelf price/kg, avg procurement cost/kg, grade).
    stock_defs = [
        ("Paddy", 20000, 26.0, 22.5, "A"),
        ("Red Chilli", 6000, 210.0, 185.0, "A"),
        ("Turmeric", 4000, 108.0, 92.0, "A"),
        ("Toor Dal", 5000, 112.0, 98.0, "B"),
        ("Black Pepper", 800, 560.0, 520.0, "A"),
        ("Coriander Seed", 3500, 110.0, 95.0, "B"),
        ("Cumin Seed", 1200, 320.0, 290.0, "A"),
        ("Groundnut", 8000, 78.0, 68.0, "B"),
        ("Green Gram", 4000, 98.0, 86.0, "A"),
        ("Maize", 10000, 24.0, 21.0, "B"),
    ]
    created = 0
    for i, (cname, qty, price, cost, grade) in enumerate(stock_defs):
        c = catalog.get(cname)
        if not c:
            continue
        if db.scalar(select(StockItem).where(StockItem.hub_id == hub.id,
                                             StockItem.commodity_id == c.id)):
            continue
        v = first(Variety, c.id)
        g = first(GradeSpec, c.id)
        # One item sold out, to demonstrate the out-of-stock state.
        sold_out = (i % 5 == 4)
        db.add(StockItem(
            hub_id=hub.id, commodity_id=c.id,
            variety_id=v.id if v else None, grade_spec_id=g.id if g else None,
            quality_grade=grade, unit="kg",
            total_qty=D(qty), reserved_qty=D(0), sold_qty=D(qty) if sold_out else D(0),
            min_order_qty=D(round(qty * 0.01, 3)),
            shelf_price=D(price), avg_cost_per_unit=D(cost), currency="INR",
            status="out_of_stock" if sold_out else "active",
            created_by=agent.id if agent else None,
        ))
        created += 1
    db.flush()
    return created


def seed_users(db: Session, mandals: dict) -> dict:
    tenali = mandals.get("Tenali")
    defs = [
        ("919999999998", "Platform Admin", Role.SUPERADMIN),
        ("919000000001", "Field Leader (Mandal)", Role.FIELD_LEADER),
        ("919000000002", "Field Agent", Role.FIELD_AGENT),
        ("919000000003", "Ravi (Farmer)", Role.FARMER),
        ("919000000004", "Lakshmi Traders", Role.BUYER_BUSINESS),
        ("919000000005", "Transport Co", Role.TRANSPORT),
        ("919000000006", "Field Manager (District)", Role.FIELD_MANAGER),
        ("919000000009", "Household Buyer", Role.BUYER_HOUSEHOLD),
    ]
    from app.core.security import hash_password

    # Shared demo password so every seeded account can use phone+password login
    # in dev/sandbox (never seeded in production — these are demo users only).
    demo_pw = hash_password("demo1234")
    users = {}
    for phone, name, role in defs:
        first = name.split(" ", 1)[0]
        last = name.split(" ", 1)[1] if " " in name else None
        u, created = _get_or_create(db, User, phone=phone,
                                    defaults={"name": name, "role": str(role),
                                              "first_name": first, "last_name": last,
                                              "password_hash": demo_pw,
                                              "onboarding_complete": True})
        if not created:
            # Keep demo accounts aligned with the current role set (the pivot
            # renamed/removed several roles).
            u.role = str(role)
            u.name = name
            if not u.first_name:
                u.first_name = first
                u.last_name = last
            if not u.password_hash:
                u.password_hash = demo_pw
        users[role] = u
    # Attach minimal profiles.
    farmer = users[Role.FARMER]
    fp = db.scalar(select(FarmerProfile).where(FarmerProfile.user_id == farmer.id))
    if not fp:
        fp = FarmerProfile(user_id=farmer.id, mandal_id=tenali.id if tenali else None,
                           village="Kolakaluru", verification_status="verified")
        db.add(fp)
    # Backfill demo farm details (also for a profile created before these fields).
    if fp.farm_size is None:
        fp.farm_size = 4.5
        fp.crops_grown = ["Paddy", "Red Chilli", "Turmeric"]
        fp.soil_type = "Black cotton"
        fp.irrigation_type = "Canal"
        fp.experience_years = 12
    # Demo address + KYC so the profile screen shows complete data.
    farmer.district = farmer.district or "Guntur"
    farmer.state = farmer.state or "Andhra Pradesh"
    farmer.pincode = farmer.pincode or "522201"
    farmer.aadhaar = farmer.aadhaar or "123412341234"
    farmer.pan = farmer.pan or "ABCDE1234F"
    buyer = users[Role.BUYER_BUSINESS]
    if not db.scalar(select(BuyerProfile).where(BuyerProfile.user_id == buyer.id)):
        db.add(BuyerProfile(user_id=buyer.id, buyer_type="business",
                            verification_status="verified"))
    # Sample trade-credit line so the business buyer can demo "pay on terms" and
    # the superadmin credit screen has a row. Superadmin edits limit/term live.
    from app.models.finance import CreditLine
    if not db.scalar(select(CreditLine).where(CreditLine.buyer_id == buyer.id)):
        db.add(CreditLine(buyer_id=buyer.id, limit_amount=D("200000"), net_days=15,
                          status="active", granted_by=users[Role.SUPERADMIN].id,
                          note="Pilot sample — adjust in Admin → Credit lines"))
    agent = users[Role.FIELD_AGENT]
    if not db.scalar(select(AgentProfile).where(AgentProfile.user_id == agent.id)):
        db.add(AgentProfile(user_id=agent.id, skill_level="Field Agricultural Advisor",
                            service_mandals=[tenali.id] if tenali else [], languages="te,en"))
    # Demo payout accounts, both awaiting verification so the admin verify queue
    # has something to act on (one UPI, one bank).
    from app.models.account import PayoutAccount
    transport_u = users[Role.TRANSPORT]
    if not db.scalar(select(PayoutAccount).where(PayoutAccount.user_id == farmer.id)):
        db.add(PayoutAccount(user_id=farmer.id, method="upi", upi_id="ravi@okaxis", verified=False))
    if not db.scalar(select(PayoutAccount).where(PayoutAccount.user_id == transport_u.id)):
        db.add(PayoutAccount(user_id=transport_u.id, method="bank", account_name="Transport Co",
                             account_number="123456789012", ifsc="HDFC0001234", verified=False))
    return users


def seed_pricing(db: Session) -> None:
    existing = db.scalar(select(PricingRule).where(PricingRule.status == "published"))
    if existing:
        # Keep the pilot rule aligned with the locked commercial rules: the
        # platform's cut is a 0.7% seller commission, and the buyer pays logistics
        # (no separate buyer service fee in the pilot).
        if D(existing.seller_commission_pct) == D(0) and D(existing.service_fee_pct) != D(0):
            existing.seller_commission_pct = 0.7
            existing.service_fee_pct = 0.0
            existing.reason = "Pilot tariff — 0.7% seller commission, buyer-paid logistics"
        return
    rule = PricingRule(
        version=1, status="published", handling_class=None, currency="INR",
        rate_per_kg=0.80, rate_per_km=12.0, fixed_pickup_fee=150, min_transport_charge=300,
        max_transport_charge=None, seller_commission_pct=0.7, service_fee_pct=3.0,
        service_fee_flat=0, service_fee_payer="buyer", inspection_fee=300, packing_fee=500,
        tax_pct=18.0, effective_from=utcnow(),
        # Sample bulk volume-discount ladder (superadmin-editable via draft/publish):
        # bulk orders earn a lower unit price, reaching near-/below-market delivered
        # cost. Tune the thresholds and percentages for the real tariff.
        volume_tiers=[{"min_kg": 100, "discount_pct": 5}, {"min_kg": 500, "discount_pct": 12},
                      {"min_kg": 2000, "discount_pct": 20}],
        reason="Approved tariff — 0.7% seller commission, 3% buyer service fee, 18% GST on platform services (produce transport exempt)",
    )
    db.add(rule)


def seed_carriers(db: Session) -> int:
    from app.models.carrier import Carrier

    carriers = [
        ("Krishna Logistics", "KRL", "919500000001",
         ["bike", "auto", "mini_truck"], ["Guntur", "Krishna"], "verified"),
        ("Deccan Freight", "DEC", "919500000002",
         ["mini_truck", "truck"], ["Nalgonda", "Karimnagar", "Hyderabad"], "verified"),
        ("AgriMove Couriers", "AGM", "919500000003",
         ["bike", "auto"], ["Guntur"], "pending"),
    ]
    n = 0
    for name, code, phone, vclasses, areas, kyc in carriers:
        _, created = _get_or_create(
            db, Carrier, code=code,
            defaults={"name": name, "contact_phone": phone, "vehicle_classes": vclasses,
                      "service_areas": areas, "kyc_status": kyc, "active": True},
        )
        n += 1
    return n


def seed_demo_reviews(db: Session, catalog: dict) -> int:
    """A few buyer reviews anchored to minimal SETTLED demo orders of godown shelf
    stock, so order history and ratings are visible out of the box. Idempotent —
    skips once any review exists."""
    from sqlalchemy import func

    from app.models.common import OrderStatus
    from app.models.order import Order, OrderLine
    from app.models.review import Review

    if db.scalar(select(func.count(Review.id))):
        return 0

    buyer = db.scalar(select(User).where(User.phone == "919000000004"))
    if not buyer:
        return 0

    # Review a spread of shelf items (distinct commodities) from the demo hub.
    items = db.scalars(
        select(StockItem).where(StockItem.status == "active").order_by(StockItem.id)
    ).all()
    picks: list[StockItem] = []
    seen_commodities: set[int] = set()
    for si in items:
        if si.commodity_id in seen_commodities:
            continue
        picks.append(si)
        seen_commodities.add(si.commodity_id)
        if len(picks) >= 5:
            break

    ratings = [
        (5, "Clean, well-dried grain exactly as described. Quick delivery."),
        (4, "Good quality and fair weight. Packaging could be tighter."),
        (5, "Reliable godown — second time buying, consistent produce."),
        (4, "Quantity matched the order; a little moisture but acceptable."),
        (5, "Excellent lot, agent-verified at intake and delivered on time."),
    ]

    hub_lead = None
    created = 0
    for i, si in enumerate(picks):
        rating, comment = ratings[i % len(ratings)]
        hub = db.get(Hub, si.hub_id)
        seller_id = (hub.lead_agent_id if hub else None) or si.created_by or buyer.id
        hub_lead = seller_id
        moq = float(si.min_order_qty) or 100.0
        order = Order(
            public_id=f"ODREV{si.id}",
            buyer_id=buyer.id,
            seller_id=seller_id,
            status=str(OrderStatus.SETTLED),
            accepted_terms={
                "source": "hub",
                "commodity_id": si.commodity_id,
                "mandal_id": hub.mandal_id if hub else None,
                "price_per_unit": float(si.shelf_price),
                "quantity": moq,
            },
            buyer_total=D(round(float(si.shelf_price) * moq, 2)),
            seller_payable=D(0),
        )
        db.add(order)
        db.flush()
        db.add(OrderLine(order_id=order.id, stock_item_id=si.id,
                         quantity=D(moq), unit="kg", price_per_unit=D(si.shelf_price)))
        db.add(Review(author_id=buyer.id, order_id=order.id, subject_type="hub",
                      subject_id=seller_id, rating=rating, comment=comment))
        created += 1

    db.flush()
    return created


def seed_prices(db: Session) -> int:
    """Today's government-declared mandi prices across India, product-wise, so a
    farmer or buyer can see the official price everywhere. Idempotent (skips if
    any price exists). Sample data — wire a live AGMARKNET/data.gov.in feed later."""
    from sqlalchemy import func

    from app.models.prices import MarketPrice

    if db.scalar(select(func.count(MarketPrice.id))):
        return 0

    as_of = "2026-11-10"
    src, url = "AGMARKNET (sample)", "https://agmarknet.gov.in/"
    # (state, market, commodity, variety, min, max, modal)  prices in ₹/qtl
    rows = [
        ("Andhra Pradesh", "Guntur", "Paddy", "BPT 5204", 2100, 2450, 2300),
        ("Telangana", "Karimnagar", "Paddy", "MTU 1010", 2050, 2400, 2250),
        ("Punjab", "Ludhiana", "Paddy", "PR 126", 2150, 2500, 2320),
        ("West Bengal", "Barddhaman", "Paddy", "Swarna", 1980, 2300, 2180),
        ("Tamil Nadu", "Thanjavur", "Paddy", "ADT 43", 2000, 2350, 2200),
        ("Andhra Pradesh", "Guntur", "Red Chilli", "Teja", 17000, 21000, 19000),
        ("Telangana", "Khammam", "Red Chilli", "Teja", 16500, 20500, 18500),
        ("Karnataka", "Byadgi", "Red Chilli", "Byadgi", 24000, 42000, 33000),
        ("Madhya Pradesh", "Indore", "Groundnut", "Bold", 6000, 7200, 6600),
        ("Gujarat", "Rajkot", "Groundnut", "Java", 6200, 7500, 6800),
        ("Andhra Pradesh", "Anantapur", "Groundnut", "TMV-2", 5800, 7000, 6400),
        ("Telangana", "Nizamabad", "Turmeric", "Finger", 12000, 15500, 13800),
        ("Maharashtra", "Sangli", "Turmeric", "Rajapuri", 11500, 16000, 13500),
        ("Tamil Nadu", "Erode", "Turmeric", "Erode", 12500, 16500, 14200),
        ("Maharashtra", "Latur", "Toor Dal", None, 9000, 10800, 9900),
        ("Karnataka", "Kalaburagi", "Toor Dal", None, 8800, 10500, 9700),
        ("Telangana", "Tandur", "Toor Dal", None, 9100, 10900, 10000),
        ("Madhya Pradesh", "Indore", "Maize", None, 1900, 2250, 2050),
        ("Bihar", "Gulabbagh", "Maize", None, 1850, 2150, 1980),
        ("Karnataka", "Davangere", "Maize", None, 1950, 2300, 2100),
    ]
    n = 0
    for state, market, commodity, variety, lo, hi, modal in rows:
        db.add(MarketPrice(
            state=state, market=market, commodity=commodity, variety=variety,
            min_price=lo, max_price=hi, modal_price=modal, unit="₹/qtl",
            arrivals="moderate", as_of=as_of, source_name=src, source_url=url,
        ))
        n += 1
    db.flush()
    return n


def seed_demo_barcodes(db: Session, users: dict) -> int:
    """Demo orders + barcoded bags in a spread of statuses (incl. a collection-
    centre mismatch), so the barcode-tracking screens have data on a fresh seed.
    Idempotent: skips entirely once any bag exists."""
    from app.core.ids import public_id
    from app.models.barcode import Bag, BagScan
    from app.models.common import utcnow
    from app.models.order import Order

    if db.scalar(select(Bag.id).limit(1)) is not None:
        return 0
    farmer = users.get(Role.FARMER)
    buyer = users.get(Role.BUYER_BUSINESS)
    agent = users.get(Role.FIELD_AGENT)
    leader = users.get(Role.FIELD_LEADER)
    transport = users.get(Role.TRANSPORT)
    if not (farmer and buyer and agent):
        return 0
    paddy = db.scalar(select(Commodity).where(Commodity.name == "Paddy"))
    commodity_id = paddy.id if paddy else None

    STAGE_PREV_BY = {"picked_up": ["pickup"], "at_collection": ["pickup", "collection"],
                     "in_transit": ["pickup", "collection", "loading"],
                     "delivered": ["pickup", "collection", "loading", "delivery"]}
    STAGE_STATUS = {"pickup": "picked_up", "collection": "at_collection",
                    "loading": "in_transit", "delivery": "delivered"}
    STAGE_ACTOR = {"pickup": agent, "collection": (leader or agent),
                   "loading": (transport or agent), "delivery": (transport or agent)}
    now = utcnow()

    def make_order(bag_statuses):
        o = Order(public_id=public_id("ORD", 8), buyer_id=buyer.id, seller_id=farmer.id,
                  assigned_agent_id=agent.id, status="ready_for_pickup",
                  accepted_terms={"commodity_id": commodity_id, "quantity": 50,
                                  "price_per_unit": 25, "unit": "kg"})
        db.add(o)
        db.flush()
        import random
        for i, st in enumerate(bag_statuses, start=1):
            # Scatter in-flight bags around the AP/TG region so the admin live map
            # has points to show (delivered/created have no live position).
            lat = lng = None
            if st in ("picked_up", "at_collection", "in_transit"):
                lat = round(16.4 + random.uniform(-0.4, 0.4), 6)
                lng = round(80.5 + random.uniform(-0.4, 0.4), 6)
            bag = Bag(bag_code=f"AGRI-{o.id}-BAG-{i:02d}", order_id=o.id, farmer_id=farmer.id,
                      agent_id=agent.id, commodity_id=commodity_id, bag_no=i, weight=50,
                      status=st, last_scan_at=now.isoformat(), last_lat=lat, last_lng=lng)
            db.add(bag)
            db.flush()
            for stage in STAGE_PREV_BY.get(st, []):
                actor = STAGE_ACTOR[stage]
                db.add(BagScan(bag_id=bag.id, stage=stage, to_status=STAGE_STATUS[stage],
                               scanned_by=actor.id if actor else None,
                               role=actor.role if actor else None))

    # Order A: all delivered (8). Order B: mismatch (6 at collection, 2 picked up, 2 created = 10).
    # Order C: in transit (7).
    make_order(["delivered"] * 8)
    make_order(["at_collection"] * 6 + ["picked_up"] * 2 + ["created"] * 2)
    make_order(["in_transit"] * 7)
    return 25


def main() -> None:
    run_migrations()
    db = SessionLocal()
    try:
        mandals = seed_locations(db)
        catalog = seed_catalog(db)
        users = seed_users(db, mandals)
        n_stock = seed_shelf_stock(db, catalog, mandals)
        seed_pricing(db)
        n_carriers = seed_carriers(db)
        n_prices = seed_prices(db)
        n_reviews = seed_demo_reviews(db, catalog)
        n_bags = seed_demo_barcodes(db, users)
        db.commit()
        print(f"Seeded locations, catalog ({len(catalog) - 4} commodities), demo users, "
              f"{n_stock} shelf stock items, pricing, {n_carriers} couriers, "
              f"{n_prices} market prices, "
              f"{n_reviews} demo reviews, {n_bags} demo bags.")
        print(f"Superadmin phone: {settings.superadmin_phone} (dev OTP: {settings.master_otp})")
    finally:
        db.close()


if __name__ == "__main__":
    main()
