import Link from "next/link";
import { useRouter } from "next/router";
import { useEffect, useState } from "react";

import { getUser } from "../lib/api";
import { useI18n } from "../lib/i18n";

// Landing page (v2 agent-hub model). Buyers go straight to the godown shelf
// storefront (/shop); everyone else sees a short marketing hero. Farmer-direct
// listings/offers/RFQs were removed in the hub pivot — produce now flows through
// mandal agents, so there is no public listings marketplace here anymore.
export default function Landing() {
  const { t } = useI18n();
  const router = useRouter();
  const [me, setMe] = useState(null);

  useEffect(() => {
    const u = getUser();
    setMe(u);
    if (u && ["buyer_household", "buyer_business"].includes(u.role)) {
      router.replace("/shop");
    }
  }, [router]);

  // Buyers are being redirected to /shop — don't flash the hero at them.
  const isBuyer = me && ["buyer_household", "buyer_business"].includes(me.role);
  if (isBuyer) return null;

  return (
    <div>
      <section className="hero">
        <h1>{t("lp_hero_title")}</h1>
        <p>{t("lp_hero_sub")}</p>
        <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
          <Link href="/shop" className="btn light">{t("lp_cta_shop")}</Link>
          <Link href="/register" className="btn light-ghost">{t("lp_cta_sell")}</Link>
        </div>
        <div className="hero-chips">
          <span>✅ {t("lp_chip1")}</span>
          <span>🚚 {t("lp_chip2")}</span>
          <span>🌾 {t("lp_chip3")}</span>
        </div>
      </section>

      <div className="trust-strip" style={{ marginTop: 24 }}>
        <div className="trust-item">
          <span className="trust-ico" aria-hidden="true">✅</span>
          <div><div className="trust-ttl">{t("trust_q_t")}</div><div className="trust-sub">{t("trust_q_s")}</div></div>
        </div>
        <div className="trust-item">
          <span className="trust-ico" aria-hidden="true">🚚</span>
          <div><div className="trust-ttl">{t("trust_d_t")}</div><div className="trust-sub">{t("trust_d_s")}</div></div>
        </div>
        <div className="trust-item">
          <span className="trust-ico" aria-hidden="true">🌾</span>
          <div><div className="trust-ttl">{t("trust_p_t")}</div><div className="trust-sub">{t("trust_p_s")}</div></div>
        </div>
      </div>
    </div>
  );
}
