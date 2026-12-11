import { tenant, type Me, type RequestLog, type UsageRow } from "../api";
import { CostChart } from "../components/CostChart";
import { RequestsTable, UsageTable } from "../components/tables";
import { ErrorBanner, PageHead, Tile, useAsync } from "../components/ui";
import { dailyTotals, fmtCompact, fmtDate, fmtNum, fmtUsd, sumUsage } from "../format";

export function TenantUsage() {
  const me = useAsync(() => tenant<Me>("/me"));
  const usage = useAsync(() => tenant<UsageRow[]>("/usage"));
  const requests = useAsync(() => tenant<RequestLog[]>("/requests?limit=50"));
  const t = sumUsage(usage.data ?? []);
  const m = me.data;
  const budgetLeft =
    m?.monthly_budget_usd != null
      ? Math.max(m.monthly_budget_usd - m.spent_this_month_usd, 0)
      : null;

  return (
    <div className="page">
      <PageHead
        title={m ? m.tenant_name : "Usage"}
        subtitle={
          m && (
            <>
              Signed in with key <code>{m.key_prefix}…</code>
            </>
          )
        }
      />
      <ErrorBanner error={me.error ?? usage.error ?? requests.error} />
      <div className="tiles">
        <Tile
          label="Spent this month"
          value={fmtUsd(m?.spent_this_month_usd ?? 0)}
          sub={
            budgetLeft === null
              ? "No monthly budget"
              : `${fmtUsd(budgetLeft)} left of ${fmtUsd(m!.monthly_budget_usd)}`
          }
        />
        <Tile label="Requests (30d)" value={fmtCompact(t.requests)} sub={`${fmtNum(t.errors)} errors`} />
        <Tile label="Tokens (30d)" value={fmtCompact(t.tokens)} />
        <Tile
          label="Rate limits (this key)"
          value={
            <span style={{ fontSize: 16 }}>
              {m?.rpm_limit ? `${fmtNum(m.rpm_limit)} req/min` : "No RPM limit"}
              <br />
              {m?.tpm_limit ? `${fmtNum(m.tpm_limit)} tok/min` : "No TPM limit"}
            </span>
          }
        />
      </div>
      {m && (
        <div className="card small">
          <strong>Models:</strong> {m.allowed_models?.join(", ") ?? "all"}
          {"  ·  "}
          <strong>Key expires:</strong> {fmtDate(m.expires_at)}
        </div>
      )}
      <div className="card">
        <h2>Daily cost, last 30 days</h2>
        <CostChart data={dailyTotals(usage.data ?? [])} />
      </div>
      <div className="card">
        <h2>Daily usage</h2>
        <UsageTable rows={usage.data} />
      </div>
      <div className="card">
        <h2>Recent requests</h2>
        <RequestsTable rows={requests.data} />
      </div>
    </div>
  );
}
