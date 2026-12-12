import { useEffect, useState } from "react";
import { useRouter } from "next/router";
import Link from "next/link";

import { api, getUser } from "../../lib/api";
import { GROUPS, roleGate } from "../../lib/roles";
import { useI18n } from "../../lib/i18n";
import { localizeName } from "../../lib/translit";

// Buyer product page for a single godown shelf item. Add to cart or buy now;
// a "buy now" opens a CONFIRMED order the buyer then quotes + pays under /orders.
// Only the shelf price is shown (no mandi/market price).

export default function ShelfDetail() {
  const { t, lang } = useI18n();
  const router = useRouter();
  const { id } = router.query;
  const [me, setMe] = useState(null);
  const [item, setItem] = useState(null);
  const [quantity, setQuantity] = useState("");
  const [err, setErr] = useState(null);
  const [notFound, setNotFound] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null);

  useEffect(() => { setMe(getUser()); }, []);
  useEffect(() => {
    if (!id) return;
    api(`/stock/${id}`)
      .then((si) => { setItem(si); setQuantity(si.min_order_qty || ""); })
      .catch((e) => { if (/not found/i.test(e.message)) setNotFound(true); else setErr(e.message); });
  }, [id]);

  async function addToCart() {
    setErr(null); setToast(null); setBusy(true);
    try {
      await api("/cart/items", { method: "POST", body: {
        stock_item_id: item.id, quantity: Number(quantity),
      }});
      setToast(t("sh_added"));
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  }

  async function buyNow() {
    setErr(null); setToast(null); setBusy(true);
    try {
      await api(`/stock/${item.id}/buy`, { method: "POST", body: { quantity: Number(quantity) } });
      router.push("/orders");
    } catch (e) { setErr(e.message); setBusy(false); }
  }

  const gate = roleGate(me, GROUPS.shopper, { label: "the shop" });
  if (gate) return gate;

  if (notFound) {
    return (
      <div className="empty"><span className="emoji">🫙</span>
        <p>{t("sh_not_found")}</p>
        <Link href="/shop" className="btn">{t("sh_back_to_shop")}</Link>
      </div>
    );
  }
  if (!item) return <p className="muted">{t("loading")}</p>;

  const name = lang === "te" && item.commodity_te ? item.commodity_te : localizeName(item.commodity, lang);
  const avail = Number(item.available_qty);
  const moq = Number(item.min_order_qty);
  const qn = Number(quantity);
  const qtyBad = !(qn > 0) || qn > avail || (moq > 0 && qn < moq);
  const soldOut = item.status !== "active" || avail <= 0;
  const lineTotal = qn > 0 ? (qn * Number(item.shelf_price)).toFixed(2) : null;

  return (
    <div>
      <Link href="/shop" className="muted" style={{ fontSize: 13 }}>← {t("sh_back_to_shop")}</Link>
      <h1 style={{ marginBottom: 4 }}>{name}</h1>
      <div className="muted">
        {item.hub_name}
        {item.variety ? ` · ${item.variety}` : ""}
        {item.quality_grade ? ` · ${t("sh_grade")} ${item.quality_grade}` : ""}
      </div>

      <div className="card" style={{ marginTop: 16, maxWidth: 520 }}>
        <div className="price" style={{ fontSize: 24 }}>₹{item.shelf_price}<small> /{item.unit}</small></div>
        <div className="muted" style={{ marginTop: 6 }}>
          {t("sh_available")}: {item.available_qty} {item.unit}
        </div>
        <div className="muted">{t("sh_moq")} {item.min_order_qty} {item.unit}</div>

        {soldOut ? (
          <div className="error" style={{ marginTop: 12 }}>{t("sh_sold_out")}</div>
        ) : (
          <>
            <label style={{ display: "block", marginTop: 14 }}>
              <span className="muted" style={{ fontSize: 12 }}>{t("sh_quantity")} ({item.unit})</span>
              <input type="number" step="0.001" min={moq || 0} max={avail}
                     value={quantity} onChange={(e) => setQuantity(e.target.value)} />
            </label>
            {qtyBad && qn > 0 && (
              <div className="muted" style={{ fontSize: 12, color: "var(--amber-600)" }}>
                {qn > avail ? t("sh_qty_over") : t("sh_qty_below_moq")}
              </div>
            )}
            {lineTotal && !qtyBad && (
              <div style={{ marginTop: 8 }}><b>{t("sh_total")}: ₹{lineTotal}</b></div>
            )}
            <div className="row" style={{ gap: 10, marginTop: 14 }}>
              <button className="ghost" disabled={busy || qtyBad} onClick={addToCart}>{t("sh_add_to_cart")}</button>
              <button disabled={busy || qtyBad} onClick={buyNow}>{t("sh_buy_now")}</button>
            </div>
          </>
        )}
        {toast && <div style={{ marginTop: 12 }}>{toast} · <Link href="/cart">{t("sh_go_cart")}</Link></div>}
        {err && <div className="error" style={{ marginTop: 12 }}>{err}</div>}
      </div>
    </div>
  );
}
