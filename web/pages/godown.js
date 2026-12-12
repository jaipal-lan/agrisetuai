import { useEffect, useState } from "react";

import { api, getUser } from "../lib/api";
import { GROUPS, roleGate } from "../lib/roles";
import { useI18n } from "../lib/i18n";

// Agent godown console (v2 hub model): record produce received from farmers
// (intake), stock it onto the shelf, pay farmers, and keep shelf stock accurate.
// Backed by /hubs/* (see api/hubs.py). Mandi prices live elsewhere, not here.

const PAY_BADGE = { paid: "", approved: "grey", pending: "amber" };
const PAY_KEY = { paid: "fd_pay_paid", approved: "fd_pay_approved", pending: "fd_pay_pending" };

function IntakeForm({ hubId, commodities, onDone }) {
  const { t } = useI18n();
  const [f, setF] = useState({ farmer_id: "", commodity_id: "", net_weight: "",
                               quality_grade: "A", procurement_price_per_kg: "" });
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });

  async function submit(e) {
    e.preventDefault();
    setErr(null); setBusy(true);
    try {
      await api(`/hubs/${hubId}/intakes`, { method: "POST", body: {
        farmer_id: Number(f.farmer_id),
        commodity_id: Number(f.commodity_id),
        net_weight: Number(f.net_weight),
        quality_grade: f.quality_grade || null,
        procurement_price_per_kg: Number(f.procurement_price_per_kg),
      }});
      setF({ farmer_id: "", commodity_id: "", net_weight: "", quality_grade: "A", procurement_price_per_kg: "" });
      onDone();
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  }

  const total = Number(f.net_weight) > 0 && Number(f.procurement_price_per_kg) > 0
    ? (Number(f.net_weight) * Number(f.procurement_price_per_kg)).toFixed(2) : null;

  return (
    <form className="card" onSubmit={submit}>
      <h3 style={{ marginTop: 0 }}>{t("gd_record_intake")}</h3>
      <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
        <label style={{ flex: "1 1 140px" }}>
          <span className="muted" style={{ fontSize: 12 }}>{t("gd_farmer_id")}</span>
          <input type="number" value={f.farmer_id} onChange={set("farmer_id")} required />
        </label>
        <label style={{ flex: "1 1 160px" }}>
          <span className="muted" style={{ fontSize: 12 }}>{t("gd_commodity")}</span>
          <select value={f.commodity_id} onChange={set("commodity_id")} required>
            <option value="">—</option>
            {commodities.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
        <label style={{ flex: "1 1 120px" }}>
          <span className="muted" style={{ fontSize: 12 }}>{t("gd_net_weight")}</span>
          <input type="number" step="0.001" value={f.net_weight} onChange={set("net_weight")} required />
        </label>
        <label style={{ flex: "1 1 90px" }}>
          <span className="muted" style={{ fontSize: 12 }}>{t("gd_grade")}</span>
          <select value={f.quality_grade} onChange={set("quality_grade")}>
            <option value="A">A</option><option value="B">B</option><option value="C">C</option>
          </select>
        </label>
        <label style={{ flex: "1 1 130px" }}>
          <span className="muted" style={{ fontSize: 12 }}>{t("gd_price_per_kg")}</span>
          <input type="number" step="0.01" value={f.procurement_price_per_kg} onChange={set("procurement_price_per_kg")} required />
        </label>
      </div>
      {total && <div className="muted" style={{ marginTop: 8 }}>{t("gd_owed")}: ₹{total}</div>}
      {err && <div className="error" style={{ marginTop: 8 }}>{err}</div>}
      <div style={{ marginTop: 10 }}>
        <button disabled={busy}>{t("gd_save_intake")}</button>
      </div>
    </form>
  );
}

function IntakeRow({ intake, onChanged }) {
  const { t } = useI18n();
  const [stocking, setStocking] = useState(false);
  const [price, setPrice] = useState("");
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);

  async function stock() {
    setErr(null); setBusy(true);
    try {
      await api(`/hubs/intakes/${intake.id}/stock`,
        { method: "POST", body: price ? { shelf_price: Number(price) } : {} });
      setStocking(false); onChanged();
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  }
  async function pay() {
    setErr(null); setBusy(true);
    try { await api(`/hubs/intakes/${intake.id}/pay`, { method: "POST" }); onChanged(); }
    catch (e) { setErr(e.message); } finally { setBusy(false); }
  }

  const stocked = !!intake.stock_item_id;
  return (
    <tr>
      <td>{intake.commodity || "—"}{intake.quality_grade ? <span className="muted"> · {intake.quality_grade}</span> : null}</td>
      <td>{intake.net_weight} kg</td>
      <td>₹{intake.procurement_total}</td>
      <td><span className={`badge ${PAY_BADGE[intake.payment_status] || "grey"}`}>{t(PAY_KEY[intake.payment_status] || "fd_pay_pending")}</span></td>
      <td>
        {err && <div className="error" style={{ fontSize: 12 }}>{err}</div>}
        {!stocked && !stocking && (
          <button className="ghost" disabled={busy} onClick={() => setStocking(true)}>{t("gd_stock")}</button>
        )}
        {!stocked && stocking && (
          <span className="row" style={{ gap: 6, alignItems: "center" }}>
            <input type="number" step="0.01" placeholder={t("gd_shelf_price")}
                   value={price} onChange={(e) => setPrice(e.target.value)} style={{ width: 110 }} />
            <button disabled={busy} onClick={stock}>{t("gd_confirm_stock")}</button>
          </span>
        )}
        {stocked && <span className="badge">{t("gd_stocked")}</span>}{" "}
        {intake.payment_status === "pending" && (
          <button className="ghost" disabled={busy} onClick={pay}>{t("gd_pay_farmer")}</button>
        )}
      </td>
    </tr>
  );
}

function StockRow({ item, onChanged }) {
  const { t } = useI18n();
  const [price, setPrice] = useState(item.shelf_price);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);

  async function patch(body) {
    setErr(null); setBusy(true);
    try { await api(`/hubs/stock/${item.id}`, { method: "PATCH", body }); onChanged(); }
    catch (e) { setErr(e.message); } finally { setBusy(false); }
  }

  return (
    <tr>
      <td>{item.commodity || "—"}{item.quality_grade ? <span className="muted"> · {item.quality_grade}</span> : null}</td>
      <td>{item.available_qty} / {item.total_qty} {item.unit}</td>
      <td>{item.avg_cost_per_unit ? `₹${item.avg_cost_per_unit}` : "—"}</td>
      <td>
        <span className="row" style={{ gap: 6, alignItems: "center" }}>
          <input type="number" step="0.01" value={price} onChange={(e) => setPrice(e.target.value)} style={{ width: 100 }} />
          <button className="ghost" disabled={busy || Number(price) === Number(item.shelf_price)}
                  onClick={() => patch({ shelf_price: Number(price) })}>{t("gd_save_price")}</button>
        </span>
      </td>
      <td><span className={`badge ${item.status === "active" ? "" : "amber"}`}>{t(`gd_status_${item.status}`)}</span></td>
      <td>
        {err && <div className="error" style={{ fontSize: 12 }}>{err}</div>}
        {item.status === "active"
          ? <button className="ghost" disabled={busy} onClick={() => patch({ status: "paused" })}>{t("gd_pause")}</button>
          : <button className="ghost" disabled={busy} onClick={() => patch({ status: "active" })}>{t("gd_resume")}</button>}
      </td>
    </tr>
  );
}

export default function Godown() {
  const { t } = useI18n();
  const [me, setMe] = useState(null);
  const [hubs, setHubs] = useState(null);
  const [hubId, setHubId] = useState(null);
  const [commodities, setCommodities] = useState([]);
  const [intakes, setIntakes] = useState([]);
  const [stock, setStock] = useState([]);
  const [err, setErr] = useState(null);

  useEffect(() => { setMe(getUser()); }, []);
  useEffect(() => {
    api("/hubs/mine").then((h) => { setHubs(h); if (h[0]) setHubId(h[0].id); }).catch((e) => setErr(e.message));
    api("/catalog/commodities").then(setCommodities).catch(() => {});
  }, []);

  function reload(id = hubId) {
    if (!id) return;
    api(`/hubs/${id}/intakes`).then(setIntakes).catch((e) => setErr(e.message));
    api(`/hubs/${id}/stock`).then(setStock).catch((e) => setErr(e.message));
  }
  useEffect(() => { if (hubId) reload(hubId); }, [hubId]);

  const gate = roleGate(me, GROUPS.agent, { label: "the godown console" });
  if (gate) return gate;

  return (
    <div>
      <div className="between" style={{ flexWrap: "wrap", gap: 10 }}>
        <h1 style={{ marginBottom: 0 }}>{t("gd_title")}</h1>
        {hubs && hubs.length > 1 && (
          <select value={hubId || ""} onChange={(e) => setHubId(Number(e.target.value))}>
            {hubs.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
          </select>
        )}
      </div>
      <p className="muted" style={{ marginTop: 2 }}>{t("gd_sub")}</p>
      {err && <div className="error">{err}</div>}

      {hubs && hubs.length === 0 && <p className="muted">{t("gd_no_hub")}</p>}

      {hubId && (
        <>
          <IntakeForm hubId={hubId} commodities={commodities} onDone={() => reload()} />

          <h2 style={{ marginTop: 24 }}>{t("gd_intakes")}</h2>
          {intakes.length === 0 ? <p className="muted">{t("gd_no_intakes")}</p> : (
            <table>
              <thead><tr>
                <th>{t("fd_col_product")}</th><th>{t("fd_col_qty")}</th><th>{t("fd_col_amount")}</th>
                <th>{t("fd_col_payment")}</th><th>{t("gd_actions")}</th>
              </tr></thead>
              <tbody>{intakes.map((i) => <IntakeRow key={i.id} intake={i} onChanged={() => reload()} />)}</tbody>
            </table>
          )}

          <h2 style={{ marginTop: 24 }}>{t("gd_shelf")}</h2>
          {stock.length === 0 ? <p className="muted">{t("gd_no_stock")}</p> : (
            <table>
              <thead><tr>
                <th>{t("fd_col_product")}</th><th>{t("gd_avail")}</th><th>{t("gd_cost")}</th>
                <th>{t("gd_price")}</th><th>{t("gd_status")}</th><th>{t("gd_actions")}</th>
              </tr></thead>
              <tbody>{stock.map((s) => <StockRow key={s.id} item={s} onChanged={() => reload()} />)}</tbody>
            </table>
          )}
        </>
      )}
    </div>
  );
}
