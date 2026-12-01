import { useEffect, useState } from "react";

import { api, getUser } from "../lib/api";
import { usePoll } from "../lib/hooks";
import { useI18n } from "../lib/i18n";
import { GROUPS, roleGate } from "../lib/roles";

function Stat({ label, value, alert }) {
  return (
    <div className="card stat-card" style={{ borderLeft: `4px solid var(--${alert ? "amber-600" : "green-600"})` }}>
      <div className="muted" style={{ fontSize: 13 }}>{label}</div>
      <div className="price" style={{ fontSize: 26 }}>{value}</div>
    </div>
  );
}

export default function ControlTower() {
  const { t } = useI18n();
  const [me, setMe] = useState(null);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null); // order_id currently auto-assigning

  useEffect(() => { setMe(getUser()); }, []);

  async function load() {
    try { setData(await api("/logistics/control-tower")); }
    catch (e) { setErr(e.message); }
  }
  usePoll(load, 20000);

  async function autoAssign(orderId) {
    setBusy(orderId);
    setErr(null);
    try {
      await api(`/orders/${orderId}/auto-assign-courier`, { method: "POST", body: {} });
      await load();
    } catch (e) {
      setErr(`${t("ct_assign_failed")}: ${e.message}`);
    } finally {
      setBusy(null);
    }
  }

  const gate = roleGate(me, GROUPS.staff, { label: "the control tower" });
  if (gate) return gate;

  const p = data?.pipeline || {};
  const awaiting = data?.awaiting || [];
  const transit = data?.in_transit || [];
  const carriers = data?.carriers || [];
  const exceptions = data?.exceptions || [];
  const hrs = (n) => (n == null ? "—" : `${n}h`);

  return (
    <div>
      <h1 style={{ marginBottom: 2 }}>{t("ct_title")}</h1>
      <p className="muted" style={{ marginTop: 0 }}>{t("ct_sub")}</p>
      {err && <div className="error">{err}</div>}
      {!data && !err && <p className="muted">…</p>}

      {data && (
        <>
          <div className="grid" style={{ marginTop: 12 }}>
            <Stat label={t("ct_awaiting_courier")} value={p.awaiting_courier || 0} alert={(p.awaiting_courier || 0) > 0} />
            <Stat label={t("ct_ready_for_pickup")} value={p.ready_for_pickup || 0} />
            <Stat label={t("ct_in_transit")} value={p.in_transit || 0} />
            <Stat label={t("ct_delivered_pending")} value={p.delivered_pending || 0} />
            <Stat label={t("ct_held_warehouse")} value={p.held_warehouse || 0} alert={(p.held_warehouse || 0) > 0} />
          </div>

          {/* Exceptions */}
          <h2 style={{ marginTop: 24 }}>{t("ct_exceptions")}</h2>
          {exceptions.length === 0 ? (
            <p className="muted">{t("ct_all_clear")}</p>
          ) : (
            <div className="row" style={{ flexDirection: "column", gap: 8 }}>
              {exceptions.map((x, i) => (
                <div key={`${x.type}-${x.order_id}-${i}`} className="card"
                     style={{ borderLeft: "4px solid var(--amber-600)", padding: "10px 12px" }}>
                  <b>{x.public_id}</b> <span className="muted">· {x.detail}</span>
                </div>
              ))}
            </div>
          )}

          {/* Awaiting a courier */}
          <h2 style={{ marginTop: 24 }}>{t("ct_awaiting")}</h2>
          {awaiting.length === 0 ? (
            <p className="muted">{t("ct_none_awaiting")}</p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table>
                <thead>
                  <tr>
                    <th>#</th><th>{t("ct_destination")}</th><th>{t("ct_waiting")}</th>
                    <th>{t("ct_suggested")}</th><th />
                  </tr>
                </thead>
                <tbody>
                  {awaiting.map((o) => (
                    <tr key={o.order_id}>
                      <td>{o.public_id}</td>
                      <td>{o.destination || "—"}</td>
                      <td>{hrs(o.waiting_hours)}</td>
                      <td>{o.suggestion ? o.suggestion.name : <span className="muted">{t("ct_no_suggestion")}</span>}</td>
                      <td style={{ textAlign: "right" }}>
                        <button onClick={() => autoAssign(o.order_id)} disabled={busy === o.order_id || !o.suggestion}>
                          {busy === o.order_id ? t("ct_assigning") : t("ct_auto_assign")}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* In transit */}
          <h2 style={{ marginTop: 24 }}>{t("ct_in_transit_h")}</h2>
          {transit.length === 0 ? (
            <p className="muted">{t("ct_none_transit")}</p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table>
                <thead>
                  <tr>
                    <th>#</th><th>{t("ct_courier")}</th><th>{t("ct_destination")}</th><th>{t("ct_last_ping")}</th>
                  </tr>
                </thead>
                <tbody>
                  {transit.map((o) => (
                    <tr key={o.order_id}>
                      <td>{o.public_id}</td>
                      <td>{o.courier_name || "—"}</td>
                      <td>{o.destination || "—"}</td>
                      <td>
                        {o.last_ping_hours == null ? (
                          <span className="badge" style={{ background: "var(--amber-100, #fef3c7)" }}>{t("ct_never")}</span>
                        ) : o.stale_gps ? (
                          <span className="badge" style={{ background: "var(--amber-100, #fef3c7)" }}>{t("ct_stale")} · {hrs(o.last_ping_hours)}</span>
                        ) : (
                          <span className="muted">{t("ct_live")} · {hrs(o.last_ping_hours)}</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Carriers */}
          <h2 style={{ marginTop: 24 }}>{t("ct_carriers")}</h2>
          {carriers.length === 0 ? (
            <p className="muted">{t("ct_no_carriers")}</p>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table>
                <thead>
                  <tr>
                    <th>{t("ct_courier")}</th><th>{t("ct_kyc")}</th><th>{t("ct_rating")}</th>
                    <th>{t("ct_load")}</th><th>{t("ct_active")}</th>
                  </tr>
                </thead>
                <tbody>
                  {carriers.map((c) => (
                    <tr key={c.carrier_id}>
                      <td>{c.name} <span className="muted">· {c.code}</span></td>
                      <td>{c.kyc_status}</td>
                      <td>{c.rating == null ? "—" : c.rating.toFixed(1)}</td>
                      <td>{c.active_load}</td>
                      <td>{c.active ? t("ct_active") : t("ct_inactive")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}
