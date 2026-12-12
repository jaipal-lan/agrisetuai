import { useEffect, useState } from "react";

import { api, getUser } from "../../lib/api";
import { GROUPS, roleGate } from "../../lib/roles";
import { usePoll } from "../../lib/hooks";
import { useI18n } from "../../lib/i18n";

// The farmer's simple view (v2 hub model): produce handed over to agents — which
// agent, where, how much, and whether they've been paid. No listings, no
// negotiation; the agent buys and the farmer tracks what they're owed.
const PAY_BADGE = { paid: "", approved: "grey", pending: "amber" };
const PAY_KEY = { paid: "fd_pay_paid", approved: "fd_pay_approved", pending: "fd_pay_pending" };

export default function FarmerDeliveries() {
  const { t } = useI18n();
  const [me, setMe] = useState(null);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);

  useEffect(() => { setMe(getUser()); }, []);
  usePoll(() => {
    api("/hubs/farmer-intakes").then(setData).catch((e) => setErr(e.message));
  }, 20000);

  const gate = roleGate(me, GROUPS.seller, { label: "deliveries" });
  if (gate) return gate;

  return (
    <div>
      <h1>{t("fd_title")}</h1>
      <p className="muted" style={{ marginTop: -6 }}>{t("fd_sub")}</p>
      {err && <div className="error">{err}</div>}

      {data && (
        <>
          <div className="grid" style={{ marginBottom: 16 }}>
            <div className="card">
              <div className="muted" style={{ fontSize: 13 }}>{t("fd_pending")}</div>
              <div className="price" style={{ fontSize: 26 }}>₹{data.pending_amount}</div>
            </div>
            <div className="card">
              <div className="muted" style={{ fontSize: 13 }}>{t("fd_handovers")}</div>
              <div className="price" style={{ fontSize: 26 }}>{data.count}</div>
            </div>
          </div>

          {data.count === 0 ? (
            <p className="muted">{t("fd_none")}</p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>{t("fd_col_product")}</th>
                  <th>{t("fd_col_qty")}</th>
                  <th>{t("fd_col_agent")}</th>
                  <th>{t("fd_col_place")}</th>
                  <th>{t("fd_col_amount")}</th>
                  <th>{t("fd_col_payment")}</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((it) => (
                  <tr key={it.id}>
                    <td>
                      {it.commodity || "—"}
                      {it.quality_grade ? <span className="muted"> · {it.quality_grade}</span> : null}
                    </td>
                    <td>{it.net_weight} {it.unit || "kg"}</td>
                    <td>{it.agent_name || "—"}</td>
                    <td>{it.location || "—"}</td>
                    <td>₹{it.procurement_total}</td>
                    <td>
                      <span className={`badge ${PAY_BADGE[it.payment_status] || "grey"}`}>
                        {t(PAY_KEY[it.payment_status] || "fd_pay_pending")}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </div>
  );
}
