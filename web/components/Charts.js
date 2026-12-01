// Lightweight, dependency-free, theme-aware charts (inline SVG + flex rows).
// Colors come from CSS tokens so light/dark both render correctly, and there is
// no runtime chart dependency to ship. One measure per chart (never dual-axis):
// for two measures of different scale, render two charts.

import { useState } from "react";

const GREEN = "var(--green-600, #16a34a)";
const GREEN_D = "var(--green-700, #15803d)";

// Compact Indian-style number: 1,20,000 -> "1.2L", 3,40,00,000 -> "3.4Cr".
export function inr(n) {
  const v = Number(n) || 0;
  const a = Math.abs(v);
  const sign = v < 0 ? "-" : "";
  if (a >= 1e7) return `${sign}${(a / 1e7).toFixed(a >= 1e8 ? 0 : 1)}Cr`;
  if (a >= 1e5) return `${sign}${(a / 1e5).toFixed(a >= 1e6 ? 0 : 1)}L`;
  if (a >= 1e3) return `${sign}${(a / 1e3).toFixed(a >= 1e4 ? 0 : 1)}k`;
  return `${sign}${Math.round(a)}`;
}

// "2026-11-12" -> "12 Nov". Falls back to the raw string.
function shortDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || ""));
  if (!m) return String(s || "");
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${Number(m[3])} ${months[Number(m[2]) - 1]}`;
}

// Ranked horizontal bars — identity carried by the row label (not colour), one
// brand hue, direct value labels, per-bar hover title.
export function BarList({ data, unit = "", compact = false }) {
  const max = Math.max(1, ...data.map((d) => Number(d.value) || 0));
  const fmt = (v) => (compact ? inr(v) : (Number(v) || 0).toLocaleString("en-IN"));
  return (
    <div style={{ display: "grid", gap: 6 }} role="list">
      {data.map((d) => {
        const pct = Math.round(((Number(d.value) || 0) / max) * 100);
        return (
          <div key={d.label} className="row" style={{ gap: 8, alignItems: "center" }} role="listitem"
               title={`${d.label}: ${unit}${(Number(d.value) || 0).toLocaleString("en-IN")}`}>
            <span className="muted" style={{ width: 110, fontSize: 12, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{d.label}</span>
            <div style={{ flex: 1, background: "var(--line, #e5e7eb)", borderRadius: 4, height: 14, minWidth: 40 }}>
              <div style={{ width: `${pct}%`, background: GREEN, height: "100%", borderRadius: 4, transition: "width .3s ease" }} />
            </div>
            <span style={{ width: 72, textAlign: "right", fontSize: 12 }}>{unit}{fmt(d.value)}</span>
          </div>
        );
      })}
    </div>
  );
}

// Single-series line + area over time, with a crosshair + tooltip on hover.
// `series`: [{ label, value }]  (label = date string or category).
export function TrendLine({ series = [], unit = "", height = 170, compact = false, emptyText = "No data" }) {
  const [hi, setHi] = useState(null);
  const pts = series.map((p) => ({ label: p.label, value: Number(p.value) || 0 }));
  const n = pts.length;
  if (n === 0) return <p className="muted" style={{ fontSize: 13 }}>{emptyText}</p>;

  const W = 600, H = height;
  const padL = 10, padR = 10, padT = 14, padB = 24;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const maxV = Math.max(1, ...pts.map((p) => p.value));
  const x = (i) => padL + (n === 1 ? plotW / 2 : (i * plotW) / (n - 1));
  const y = (v) => padT + (1 - v / maxV) * plotH;
  const base = padT + plotH;

  const line = pts.map((p, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(" ");
  const area = `${line} L${x(n - 1).toFixed(1)},${base} L${x(0).toFixed(1)},${base} Z`;
  const fmt = (v) => (compact ? inr(v) : v.toLocaleString("en-IN"));
  const total = pts.reduce((s, p) => s + p.value, 0);

  function onMove(e) {
    const r = e.currentTarget.getBoundingClientRect();
    const ratio = (e.clientX - r.left) / r.width;
    setHi(Math.max(0, Math.min(n - 1, Math.round(ratio * (n - 1)))));
  }

  const hp = hi != null ? pts[hi] : null;
  return (
    <div style={{ position: "relative" }}
         onMouseMove={onMove} onMouseLeave={() => setHi(null)}
         role="img" aria-label={`${emptyText === "No data" ? "Trend" : emptyText}: ${n} points, latest ${unit}${fmt(pts[n - 1].value)}, total ${unit}${fmt(total)}`}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" height={H} preserveAspectRatio="none" style={{ display: "block", overflow: "visible" }}>
        {/* recessive gridlines */}
        {[0, 0.5, 1].map((g) => (
          <line key={g} x1={padL} x2={W - padR} y1={padT + g * plotH} y2={padT + g * plotH}
                stroke="var(--line,#e7e5e4)" strokeWidth="1" />
        ))}
        <path d={area} fill={GREEN} opacity="0.12" />
        <path d={line} fill="none" stroke={GREEN_D} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        {hp && (
          <>
            <line x1={x(hi)} x2={x(hi)} y1={padT} y2={base} stroke="var(--muted,#78716c)" strokeWidth="1" strokeDasharray="3 3" vectorEffect="non-scaling-stroke" />
            <circle cx={x(hi)} cy={y(hp.value)} r="4.5" fill={GREEN_D} stroke="var(--card,#fff)" strokeWidth="2" />
          </>
        )}
      </svg>
      {/* endpoint date labels */}
      <div className="row between" style={{ fontSize: 11, color: "var(--muted)", marginTop: 2 }}>
        <span>{shortDate(pts[0].label)}</span>
        <span>{shortDate(pts[n - 1].label)}</span>
      </div>
      {hp && (
        <div className="chart-tip" style={{ left: `${(hi / Math.max(1, n - 1)) * 100}%` }}>
          <b>{unit}{fmt(hp.value)}</b>
          <span className="muted">{shortDate(hp.label)}</span>
        </div>
      )}
    </div>
  );
}
