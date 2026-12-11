const usd = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 4,
});
const usdSmall = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumSignificantDigits: 2,
});
const num = new Intl.NumberFormat("en-US");
const compact = new Intl.NumberFormat("en-US", { notation: "compact" });

/** Money; amounts under a cent keep 2 significant digits ($0.000042). */
export const fmtUsd = (v: number | string | null | undefined) => {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return n !== 0 && Math.abs(n) < 0.01 ? usdSmall.format(n) : usd.format(n);
};
/** Axis ticks: same rule, so small scales stay distinct ($0.00025). */
export const fmtUsdShort = (v: number) => fmtUsd(v);
export const fmtNum = (v: number | null | undefined) =>
  v === null || v === undefined ? "—" : num.format(v);
export const fmtCompact = (v: number) =>
  v < 10_000 ? num.format(v) : compact.format(v);
export const fmtDate = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString() : "—";
export const fmtDay = (iso: string) =>
  new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });

/** Daily totals across rows, with every day in the range present. */
export function dailyTotals(
  rows: { day: string; cost_usd: string; requests: number }[],
  days = 30,
) {
  const byDay = new Map<string, { cost: number; requests: number }>();
  for (const r of rows) {
    const t = byDay.get(r.day) ?? { cost: 0, requests: 0 };
    t.cost += Number(r.cost_usd);
    t.requests += r.requests;
    byDay.set(r.day, t);
  }
  // Rollup days are UTC dates, so step through UTC days too.
  const out = [];
  const now = Date.now();
  for (let i = days - 1; i >= 0; i--) {
    const key = new Date(now - i * 86_400_000).toISOString().slice(0, 10);
    out.push({ day: key, ...(byDay.get(key) ?? { cost: 0, requests: 0 }) });
  }
  return out;
}

export function sumUsage(rows: {
  requests: number;
  errors: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost_usd: string;
}[]) {
  return rows.reduce(
    (a, r) => ({
      requests: a.requests + r.requests,
      errors: a.errors + r.errors,
      tokens: a.tokens + r.input_tokens + r.output_tokens + r.cached_tokens,
      cost: a.cost + Number(r.cost_usd),
    }),
    { requests: 0, errors: 0, tokens: 0, cost: 0 },
  );
}
