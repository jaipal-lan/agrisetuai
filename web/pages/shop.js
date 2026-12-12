import { useEffect, useState } from "react";
import Link from "next/link";

import { api, getUser } from "../lib/api";
import { GROUPS, roleGate } from "../lib/roles";
import { useI18n } from "../lib/i18n";
import { localizeName } from "../lib/translit";

// Buyer shelf storefront (KissanSetu v2 hub model): browse godown shelf stock
// near the buyer, nearest-first. Location comes from the device, a manually
// chosen mandal, or the buyer's default saved address (server-resolved).
// Mandi/market prices are deliberately NOT shown here — only the shelf price.

const CAT_ORDER = ["vegetable", "fruit", "cereal", "pulse", "oilseed", "spice", "dairy_meat", "other"];

function ShelfCard({ item, lang, t, onAdd, adding }) {
  const name = lang === "te" && item.commodity_te ? item.commodity_te : localizeName(item.commodity, lang);
  return (
    <div className="card">
      <div className="between" style={{ gap: 8 }}>
        <b>{name}</b>
        {item.quality_grade && <span className="muted" style={{ fontSize: 12 }}>{t("sh_grade")} {item.quality_grade}</span>}
      </div>
      <div className="price" style={{ fontSize: 18, margin: "4px 0" }}>
        ₹{item.shelf_price}<small> /{item.unit}</small>
      </div>
      <div className="muted" style={{ fontSize: 13 }}>
        {item.hub_name} · {item.distance_km} {t("sh_km_away")}
      </div>
      <div className="muted" style={{ fontSize: 13 }}>
        {t("sh_available")}: {item.available_qty} {item.unit} · {t("sh_moq")} {item.min_order_qty} {item.unit}
      </div>
      <div className="muted" style={{ fontSize: 13, marginBottom: 8 }}>
        🚚 {t("sh_eta")} ~{item.est_delivery_hours} {t("sh_hours")} · {t("sh_from")} ₹{item.est_delivery_charge_from}
      </div>
      <div className="row" style={{ gap: 8 }}>
        <Link href={`/shop/${item.id}`} className="btn ghost">{t("sh_view")}</Link>
        <button disabled={adding} onClick={() => onAdd(item)}>{t("sh_add_to_cart")}</button>
      </div>
    </div>
  );
}

export default function Shop() {
  const { t, lang } = useI18n();
  const [me, setMe] = useState(null);
  const [mandals, setMandals] = useState([]);
  const [mandalId, setMandalId] = useState("");
  const [coords, setCoords] = useState(null);     // {lat, lng} from the device
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("");
  const [data, setData] = useState(null);         // nearby response
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [needLocation, setNeedLocation] = useState(false);
  const [geoMsg, setGeoMsg] = useState(null);
  const [addingId, setAddingId] = useState(null);
  const [toast, setToast] = useState(null);

  useEffect(() => { setMe(getUser()); }, []);
  useEffect(() => { api("/locations/mandals").then(setMandals).catch(() => {}); }, []);

  async function load() {
    setLoading(true); setErr(null); setNeedLocation(false);
    try {
      const p = new URLSearchParams();
      if (coords) { p.set("lat", coords.lat); p.set("lng", coords.lng); }
      else if (mandalId) p.set("mandal_id", mandalId);
      if (q.trim()) p.set("q", q.trim());
      if (cat) p.set("category", cat);
      const res = await api(`/stock/nearby?${p.toString()}`);
      setData(res);
    } catch (e) {
      // 400 = no origin resolved: prompt for a location rather than show an error.
      if (/location|deliver|mandal|address/i.test(e.message)) { setNeedLocation(true); setData(null); }
      else setErr(e.message);
    } finally { setLoading(false); }
  }

  // Refetch whenever the location lens or filters change (debounced for search).
  useEffect(() => {
    const id = setTimeout(load, q ? 300 : 0);
    return () => clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [coords, mandalId, q, cat]);

  function useMyLocation() {
    setGeoMsg(null);
    if (!navigator.geolocation) { setGeoMsg(t("sh_geo_unsupported")); return; }
    navigator.geolocation.getCurrentPosition(
      (pos) => { setMandalId(""); setCoords({ lat: pos.coords.latitude, lng: pos.coords.longitude }); },
      () => setGeoMsg(t("sh_geo_denied")),
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 300000 },
    );
  }

  function chooseMandal(id) { setCoords(null); setGeoMsg(null); setMandalId(id); }

  async function add(item) {
    setAddingId(item.id); setToast(null); setErr(null);
    try {
      await api("/cart/items", { method: "POST", body: {
        stock_item_id: item.id, quantity: Number(item.min_order_qty),
      }});
      setToast(t("sh_added"));
    } catch (e) { setErr(e.message); } finally { setAddingId(null); }
  }

  const gate = roleGate(me, GROUPS.shopper, { label: "the shop" });
  if (gate) return gate;

  const cats = CAT_ORDER;

  return (
    <div>
      <div className="between" style={{ flexWrap: "wrap", gap: 10 }}>
        <h1 style={{ marginBottom: 0 }}>{t("sh_title")}</h1>
        <Link href="/cart" className="btn ghost">🛒 {t("sh_cart")}</Link>
      </div>
      <p className="muted" style={{ marginTop: 2 }}>{t("sh_sub")}</p>

      {/* Location + filters */}
      <div className="card" style={{ marginBottom: 16 }}>
        <div className="row" style={{ gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}>
          <div style={{ flex: "0 0 auto" }}>
            <button className="ghost" type="button" onClick={useMyLocation}>📍 {t("sh_use_location")}</button>
          </div>
          <label style={{ flex: "1 1 180px" }}>
            <span className="muted" style={{ fontSize: 12 }}>{t("sh_or_pick_mandal")}</span>
            <select value={mandalId} onChange={(e) => chooseMandal(e.target.value)}>
              <option value="">{t("sh_default_area")}</option>
              {mandals.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
          </label>
          <label style={{ flex: "2 1 200px" }}>
            <span className="muted" style={{ fontSize: 12 }}>{t("sh_search")}</span>
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("sh_search_ph")} />
          </label>
          <label style={{ flex: "1 1 150px" }}>
            <span className="muted" style={{ fontSize: 12 }}>{t("sh_category")}</span>
            <select value={cat} onChange={(e) => setCat(e.target.value)}>
              <option value="">{t("sh_all")}</option>
              {cats.map((c) => <option key={c} value={c}>{t("cat_" + c)}</option>)}
            </select>
          </label>
        </div>
        {coords && <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>📍 {t("sh_using_device")}</div>}
        {geoMsg && <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>{geoMsg}</div>}
      </div>

      {toast && <div className="card" style={{ borderLeft: "4px solid var(--green-600, #2e7d32)", marginBottom: 12 }}>{toast} · <Link href="/cart">{t("sh_go_cart")}</Link></div>}
      {err && <div className="error">{err}</div>}

      {needLocation ? (
        <div className="empty"><span className="emoji">📍</span><p>{t("sh_need_location")}</p></div>
      ) : loading ? (
        <p className="muted">{t("loading")}</p>
      ) : !data ? null : data.items.length === 0 ? (
        <div className="empty"><span className="emoji">🫙</span><p>{t("sh_no_stock")}</p></div>
      ) : (
        <>
          <p className="muted" style={{ fontSize: 13 }}>
            {data.count} {t("sh_results_within")} {data.radius_km} {t("sh_km")}
          </p>
          <div className="grid">
            {data.items.map((it) => (
              <ShelfCard key={it.id} item={it} lang={lang} t={t}
                         onAdd={add} adding={addingId === it.id} />
            ))}
          </div>
        </>
      )}
    </div>
  );
}
