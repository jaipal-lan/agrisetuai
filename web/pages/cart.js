import { useEffect, useState } from "react";
import Link from "next/link";

import { api, getUser } from "../lib/api";
import { GROUPS, roleGate } from "../lib/roles";
import { useI18n } from "../lib/i18n";
import { localizeName } from "../lib/translit";

// Buyer cart (KissanSetu v2 hub model). Items are godown shelf stock, possibly
// from several hubs; checkout splits into one CONFIRMED order per item (same-hub
// orders pool into one shipment). Sold-out items are auto-removed on load.

function CartRow({ row, lang, t, onChange, onRemove, busy }) {
  const name = lang === "te" && row.commodity_te ? row.commodity_te : localizeName(row.commodity, lang);
  const [qty, setQty] = useState(row.quantity);
  useEffect(() => { setQty(row.quantity); }, [row.quantity]);
  return (
    <tr>
      <td>
        <Link href={`/shop/${row.stock_item_id}`}>{name}</Link>
        {row.quality_grade ? <span className="muted"> · {row.quality_grade}</span> : null}
        <div className="muted" style={{ fontSize: 12 }}>{row.hub_name}</div>
        {!row.orderable && (
          <div className="muted" style={{ fontSize: 12, color: "var(--amber-600)" }}>
            {t("ct_only_left")} {row.available_qty} {row.unit}
          </div>
        )}
      </td>
      <td>₹{row.shelf_price}/{row.unit}</td>
      <td>
        <span className="row" style={{ gap: 6, alignItems: "center" }}>
          <input type="number" step="0.001" value={qty} onChange={(e) => setQty(e.target.value)}
                 style={{ width: 90 }} />
          <button className="ghost" disabled={busy || Number(qty) === Number(row.quantity) || !(Number(qty) > 0)}
                  onClick={() => onChange(row.id, Number(qty))}>{t("ct_update")}</button>
        </span>
      </td>
      <td>₹{row.line_total}</td>
      <td><button className="ghost" disabled={busy} onClick={() => onRemove(row.id)}>{t("ct_remove")}</button></td>
    </tr>
  );
}

export default function Cart() {
  const { t, lang } = useI18n();
  const [me, setMe] = useState(null);
  const [cart, setCart] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [result, setResult] = useState(null);   // checkout result

  useEffect(() => { setMe(getUser()); }, []);

  function apply(data, removedKey = "removed_sold_out") {
    setCart(data);
    const removed = data[removedKey];
    if (removed && removed.length) setNotice(t("ct_sold_out_removed"));
  }

  async function load() {
    setErr(null);
    try { apply(await api("/cart")); }
    catch (e) { setErr(e.message); }
  }
  useEffect(() => { if (me) load(); /* eslint-disable-next-line */ }, [me]);

  async function changeQty(id, quantity) {
    setBusy(true); setErr(null);
    try { setCart(await api(`/cart/items/${id}`, { method: "PATCH", body: { quantity } })); }
    catch (e) { setErr(e.message); if (/available/i.test(e.message)) load(); }
    finally { setBusy(false); }
  }
  async function remove(id) {
    setBusy(true); setErr(null);
    try { setCart(await api(`/cart/items/${id}`, { method: "DELETE" })); }
    catch (e) { setErr(e.message); } finally { setBusy(false); }
  }
  async function checkout() {
    setBusy(true); setErr(null); setNotice(null);
    try {
      const res = await api("/cart/checkout", { method: "POST" });
      setResult(res);
      await load();
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  }

  const gate = roleGate(me, GROUPS.shopper, { label: "the cart" });
  if (gate) return gate;

  if (result) {
    return (
      <div>
        <h1>{t("ct_order_placed")}</h1>
        <div className="card" style={{ maxWidth: 560, borderLeft: "4px solid var(--green-600, #2e7d32)" }}>
          <p>{result.order_count} {t("ct_orders_created")} · {result.shipment_count} {t("ct_shipments")}</p>
          <ul style={{ margin: "8px 0 0", paddingLeft: 18 }}>
            {result.orders.map((o) => <li key={o.order_id}>{o.order_public_id}</li>)}
          </ul>
          {result.skipped && result.skipped.length > 0 && (
            <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
              {t("ct_some_skipped")}: {result.skipped.map((s) => s.reason).join("; ")}
            </p>
          )}
        </div>
        <div className="row" style={{ gap: 10, marginTop: 16 }}>
          <Link href="/orders" className="btn">{t("ct_go_orders")}</Link>
          <Link href="/shop" className="btn ghost">{t("ct_keep_shopping")}</Link>
        </div>
      </div>
    );
  }

  return (
    <div>
      <div className="between" style={{ flexWrap: "wrap", gap: 10 }}>
        <h1 style={{ marginBottom: 0 }}>🛒 {t("ct_title")}</h1>
        <Link href="/shop" className="btn ghost">{t("ct_keep_shopping")}</Link>
      </div>

      {notice && <div className="card" style={{ borderLeft: "4px solid var(--amber-600)", margin: "12px 0" }}>{notice}</div>}
      {err && <div className="error">{err}</div>}

      {!cart ? <p className="muted">{t("loading")}</p> : cart.items.length === 0 ? (
        <div className="empty"><span className="emoji">🛒</span>
          <p>{t("ct_empty")}</p>
          <Link href="/shop" className="btn">{t("ct_start_shopping")}</Link>
        </div>
      ) : (
        <>
          <table style={{ marginTop: 12 }}>
            <thead><tr>
              <th>{t("fd_col_product")}</th><th>{t("ct_price")}</th><th>{t("fd_col_qty")}</th>
              <th>{t("ct_line_total")}</th><th></th>
            </tr></thead>
            <tbody>
              {cart.items.map((row) => (
                <CartRow key={row.id} row={row} lang={lang} t={t}
                         onChange={changeQty} onRemove={remove} busy={busy} />
              ))}
            </tbody>
          </table>

          <div className="card" style={{ maxWidth: 420, marginLeft: "auto", marginTop: 16 }}>
            <div className="between"><span>{t("ct_subtotal")}</span><b>₹{cart.subtotal}</b></div>
            <div className="between muted" style={{ fontSize: 13, marginTop: 4 }}>
              <span>{t("ct_shipments")}</span><span>{cart.shipment_count}</span>
            </div>
            <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>{t("ct_split_note")}</p>
            <button disabled={busy} style={{ width: "100%", marginTop: 8 }} onClick={checkout}>
              {t("ct_checkout")}
            </button>
          </div>
        </>
      )}
    </div>
  );
}
