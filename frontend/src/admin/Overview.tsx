import { useNavigate } from "react-router-dom";
import { admin, type Tenant, type UsageRow } from "../api";
import { CostChart } from "../components/CostChart";
import { DataTable, ErrorBanner, PageHead, Tile, useAsync } from "../components/ui";
import { dailyTotals, fmtCompact, fmtNum, fmtUsd, sumUsage } from "../format";

export function Overview() {
  const navigate = useNavigate();
  const usage = useAsync(() => admin<UsageRow[]>("/admin/usage"));
  const tenants = useAsync(() => admin<Tenant[]>("/admin/tenants"));

  const rows = usage.data ?? [];
  const totals = sumUsage(rows);
  const byTenant = (tenants.data ?? []).map((t) => ({
    tenant: t,
    ...sumUsage(rows.filter((r) => r.tenant_id === t.id)),
  }));
  byTenant.sort((a, b) => b.cost - a.cost);

  return (
    <div className="page">
      <PageHead title="Overview" subtitle="All tenants, last 30 days" />
      <ErrorBanner error={usage.error ?? tenants.error} />
      <div className="tiles">
        <Tile label="Requests" value={fmtCompact(totals.requests)} sub={`${fmtNum(totals.errors)} errors`} />
        <Tile label="Tokens" value={fmtCompact(totals.tokens)} />
        <Tile label="Cost" value={fmtUsd(totals.cost)} />
        <Tile
          label="Tenants"
          value={fmtNum(tenants.data?.filter((t) => t.is_active).length ?? 0)}
          sub={`of ${fmtNum(tenants.data?.length ?? 0)} active`}
        />
      </div>
      <div className="card">
        <h2>Daily cost</h2>
        <CostChart data={dailyTotals(rows)} />
      </div>
      <div className="card">
        <h2>By tenant</h2>
        <DataTable
          rows={tenants.data ? byTenant : undefined}
          rowKey={(r) => r.tenant.id}
          onRowClick={(r) => navigate(`/admin/tenants/${r.tenant.id}`)}
          empty="No tenants yet."
          columns={[
            { header: "Tenant", cell: (r) => r.tenant.name },
            { header: "Requests", num: true, cell: (r) => fmtNum(r.requests) },
            { header: "Errors", num: true, cell: (r) => fmtNum(r.errors) },
            { header: "Tokens", num: true, cell: (r) => fmtNum(r.tokens) },
            { header: "Cost", num: true, cell: (r) => fmtUsd(r.cost) },
            {
              header: "Budget / month",
              num: true,
              cell: (r) => fmtUsd(r.tenant.monthly_budget_usd),
            },
          ]}
        />
      </div>
    </div>
  );
}
