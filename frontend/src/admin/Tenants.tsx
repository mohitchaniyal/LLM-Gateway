import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { admin, type Tenant } from "../api";
import {
  DataTable,
  ErrorBanner,
  PageHead,
  StatusBadge,
  useAction,
  useAsync,
} from "../components/ui";
import { fmtDate, fmtUsd } from "../format";

export function Tenants() {
  const navigate = useNavigate();
  const tenants = useAsync(() => admin<Tenant[]>("/admin/tenants"));
  const create = useAction();
  const [name, setName] = useState("");
  const [budget, setBudget] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const ok = await create.run(async () => {
      const t = await admin<Tenant>("/admin/tenants", {
        method: "POST",
        body: {
          name: name.trim(),
          monthly_budget_usd: budget ? Number(budget) : null,
        },
      });
      navigate(`/admin/tenants/${t.id}`);
    });
    if (ok) setName("");
  };

  return (
    <div className="page">
      <PageHead title="Tenants" subtitle="Each tenant gets its own virtual keys, limits and budget." />
      <form className="card" onSubmit={submit}>
        <h2>New tenant</h2>
        <ErrorBanner error={create.error} />
        <div className="form-grid">
          <label className="field">
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>
          <label className="field">
            Monthly budget (USD, optional)
            <input
              type="number"
              min="0"
              step="0.01"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
              placeholder="No limit"
            />
          </label>
          <button className="primary" disabled={!name.trim() || create.busy}>
            Create tenant
          </button>
        </div>
      </form>
      <div className="card">
        <ErrorBanner error={tenants.error} />
        <DataTable
          rows={tenants.data}
          rowKey={(t) => t.id}
          onRowClick={(t) => navigate(`/admin/tenants/${t.id}`)}
          empty="No tenants yet. Create one above."
          columns={[
            { header: "Name", cell: (t) => t.name },
            { header: "Status", cell: (t) => <StatusBadge ok={t.is_active} /> },
            { header: "Budget / month", num: true, cell: (t) => fmtUsd(t.monthly_budget_usd) },
            { header: "Created", cell: (t) => fmtDate(t.created_at) },
          ]}
        />
      </div>
    </div>
  );
}
