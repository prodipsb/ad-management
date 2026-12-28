"use client";

import { useState } from "react";

export const SERIES = { created: "#008573", resets: "#2a78d6", failed: "#d03b3b" };

export function Sparkline({ data, color }: { data: number[]; color: string }) {
  const max = Math.max(1, ...data);
  const line = data.map((v, i) => `${(i / Math.max(1, data.length - 1)) * 100},${34 - (v / max) * 30}`).join(" ");
  return (
    <svg viewBox="0 0 100 36" preserveAspectRatio="none" className="mt-1 h-9 w-full" aria-hidden>
      <polygon points={`0,36 ${line} 100,36`} fill={color} opacity={0.1} />
      <polyline points={line} fill="none" stroke={color} strokeWidth={2} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

type Series = { name: string; color: string; data: number[] };

export function LineChart({ labels, series }: { labels: string[]; series: Series[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const n = labels.length;
  const max = Math.max(4, Math.ceil(Math.max(0, ...series.flatMap((s) => s.data)) / 4) * 4);
  const x = (i: number) => (i / Math.max(1, n - 1)) * 100;
  const y = (v: number) => 100 - (v / max) * 96;
  const ticks = [0, 1, 2, 3, 4].map((i) => (max / 4) * i);
  const every = Math.max(1, Math.ceil(n / 6));
  return (
    <div>
      <div className="mb-3 flex gap-4 text-xs text-ink-600">
        {series.map((s) => <span key={s.name} className="flex items-center gap-1.5"><i className="h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />{s.name}</span>)}
      </div>
      <div className="flex gap-2">
        <div className="relative h-56 w-6 text-right text-[10px] text-ink-500">
          {ticks.map((t) => <span key={t} className="absolute right-0 -translate-y-1/2" style={{ top: `${y(t)}%` }}>{t}</span>)}
        </div>
        <div className="relative h-56 flex-1" onMouseLeave={() => setHover(null)}
          onMouseMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            setHover(Math.min(n - 1, Math.max(0, Math.round(((e.clientX - r.left) / r.width) * (n - 1)))));
          }}>
          <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-full w-full overflow-visible" role="img"
            aria-label={series.map((s) => `${s.name}: ${s.data.reduce((a, b) => a + b, 0)}`).join(", ")}>
            {ticks.map((t) => <line key={t} x1={0} x2={100} y1={y(t)} y2={y(t)} stroke="var(--color-ink-200)" vectorEffect="non-scaling-stroke" />)}
            {series.map((s, k) => {
              const line = s.data.map((v, i) => `${x(i)},${y(v)}`).join(" ");
              return (
                <g key={s.name}>
                  {k === 0 && <polygon points={`0,100 ${line} 100,100`} fill={s.color} opacity={0.1} />}
                  <polyline points={line} fill="none" stroke={s.color} strokeWidth={2} vectorEffect="non-scaling-stroke" />
                </g>
              );
            })}
            {hover !== null && <line x1={x(hover)} x2={x(hover)} y1={0} y2={100} stroke="var(--color-ink-400)" vectorEffect="non-scaling-stroke" />}
          </svg>
          {hover !== null && (
            <div className="pointer-events-none absolute top-0 z-10 whitespace-nowrap rounded-md border border-ink-200 bg-white px-2.5 py-1.5 text-xs shadow"
              style={{ left: `${x(hover)}%`, transform: `translateX(${hover > n / 2 ? "calc(-100% - 8px)" : "8px"})` }}>
              <div className="font-medium text-ink-900">{labels[hover]}</div>
              {series.map((s) => <div key={s.name} className="text-ink-600">{s.name}: <b className="text-ink-900">{s.data[hover]}</b></div>)}
            </div>
          )}
        </div>
      </div>
      <div className="relative ml-8 mt-1 h-4 text-[10px] text-ink-500">
        {labels.map((l, i) => (n - 1 - i) % every === 0 && (
          <span key={i} className="absolute whitespace-nowrap" style={{ left: `${x(i)}%`, transform: `translateX(-${x(i)}%)` }}>{l}</span>
        ))}
      </div>
    </div>
  );
}

export function Donut({ parts, center, caption }: { parts: { name: string; value: number; color: string }[]; center: string; caption: string }) {
  const total = parts.reduce((a, p) => a + p.value, 0);
  const shown = parts.filter((p) => p.value > 0);
  const C = 2 * Math.PI * 62;
  let offset = 0;
  return (
    <div className="flex flex-wrap items-center gap-5">
      <svg width={160} height={160} viewBox="0 0 160 160" className="shrink-0">
        <circle cx={80} cy={80} r={62} fill="none" stroke="var(--color-ink-100)" strokeWidth={20} />
        {shown.map((p) => {
          const len = (p.value / total) * C;
          const at = offset;
          offset += len;
          return (
            <circle key={p.name} cx={80} cy={80} r={62} fill="none" stroke={p.color} strokeWidth={20}
              strokeDasharray={`${Math.max(1, len - (shown.length > 1 ? 2 : 0))} ${C}`} strokeDashoffset={-at} transform="rotate(-90 80 80)">
              <title>{`${p.name}: ${p.value}`}</title>
            </circle>
          );
        })}
        <text x={80} y={82} textAnchor="middle" className="fill-ink-900 text-[22px] font-semibold">{center}</text>
        <text x={80} y={100} textAnchor="middle" className="fill-ink-500 text-[11px]">{caption}</text>
      </svg>
      <ul className="min-w-32 flex-1 text-sm">
        {parts.map((p) => (
          <li key={p.name} className="flex items-center justify-between gap-4 py-1">
            <span className="flex items-center gap-2 text-ink-700"><i className="h-2.5 w-2.5 rounded-sm" style={{ background: p.color }} />{p.name}</span>
            <b className="text-ink-900">{p.value.toLocaleString()}</b>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Bars({ rows }: { rows: { name: string; count: number }[] }) {
  const max = Math.max(1, ...rows.map((r) => r.count));
  return (
    <ul className="space-y-2.5 text-sm">
      {rows.map((r) => (
        <li key={r.name} className="flex items-center gap-3">
          <span className="w-28 truncate text-ink-700" title={r.name}>{r.name}</span>
          <div className="flex-1"><div className="h-3 rounded-r bg-brand-600" style={{ width: `${(r.count / max) * 100}%` }} /></div>
          <b className="w-10 text-right text-ink-900">{r.count.toLocaleString()}</b>
        </li>
      ))}
    </ul>
  );
}

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** grid[weekday][hour], in the viewer's local time. */
export function Heatmap({ grid }: { grid: number[][] }) {
  const max = Math.max(1, ...grid.flat());
  return (
    <div className="overflow-x-auto">
      <div className="min-w-[420px] space-y-[3px]">
        {grid.map((row, d) => (
          <div key={d} className="flex items-center gap-[3px]">
            <span className="w-8 text-xs text-ink-500">{DAYS[d]}</span>
            {row.map((v, h) => (
              <span key={h} title={`${DAYS[d]} ${String(h).padStart(2, "0")}:00 — ${v} change${v === 1 ? "" : "s"}`}
                className={`h-5 flex-1 rounded-sm ${v ? "bg-brand-600" : "bg-ink-100"}`}
                style={v ? { opacity: 0.25 + 0.75 * (v / max) } : undefined} />
            ))}
          </div>
        ))}
        <div className="flex justify-between pl-9 pt-1 text-[10px] text-ink-500"><span>00:00</span><span>06:00</span><span>12:00</span><span>18:00</span><span>23:00</span></div>
      </div>
      <div className="mt-2 text-xs text-ink-500">Darker means more changes. Times are your local time.</div>
    </div>
  );
}
