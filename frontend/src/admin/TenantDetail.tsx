import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import {
  admin,
  type Conversation,
  type Message,
  type RequestLog,
  type Tenant,
  type UsageRow,
  type Vendor,
  type VirtualKey,
} from "../api";
import { CostChart } from "../components/CostChart";
import { RequestsTable, UsageTable } from "../components/tables";
import {
  CopyButton,
  DataTable,
  ErrorBanner,
  PageHead,
  StatusBadge,
  Tile,
  useAction,
  useAsync,
} from "../components/ui";
import { dailyTotals, fmtCompact, fmtDate, fmtNum, fmtUsd, sumUsage } from "../format";

type Tab = "keys" | "usage" | "requests" | "conversations";

export function TenantDetail() {
  const id = Number(useParams().id);
  const [tab, setTab] = useState<Tab>("keys");
  const tenant = useAsync(() => admin<Tenant>(`/admin/tenants/${id}`), [id]);

  return (
    <div className="page">
      <PageHead
        title={tenant.data?.name ?? "Tenant"}
        subtitle={<Link to="/admin/tenants">← All tenants</Link>}
        actions={tenant.data && <StatusBadge ok={tenant.data.is_active} />}
      />
      <ErrorBanner error={tenant.error} />
      {tenant.data && (
        <TenantSettings tenant={tenant.data} onSaved={tenant.setData} />
      )}
      <div className="tabs">
        {(["keys", "usage", "requests", "conversations"] as Tab[]).map((t) => (
          <button
            key={t}
            className={tab === t ? "active" : undefined}
            onClick={() => setTab(t)}
          >
            {t[0].toUpperCase() + t.slice(1)}
          </button>
        ))}
      </div>
      {tab === "keys" && <Keys tenantId={id} />}
      {tab === "usage" && <Usage tenantId={id} />}
      {tab === "requests" && <Requests tenantId={id} />}
      {tab === "conversations" && <Conversations tenantId={id} />}
    </div>
  );
}

function TenantSettings({
  tenant,
  onSaved,
}: {
  tenant: Tenant;
  onSaved: (t: Tenant) => void;
}) {
  const save = useAction();
  const [budget, setBudget] = useState(tenant.monthly_budget_usd ?? "");

  const patch = (body: Partial<Tenant> | Record<string, unknown>) =>
    save.run(async () =>
      onSaved(
        await admin<Tenant>(`/admin/tenants/${tenant.id}`, {
          method: "PATCH",
          body,
        }),
      ),
    );

  return (
    <div className="card">
      <ErrorBanner error={save.error} />
      <div className="form-grid">
        <label className="field">
          Monthly budget (USD)
          <input
            type="number"
            min="0"
            step="0.01"
            value={budget}
            placeholder="No limit"
            onChange={(e) => setBudget(e.target.value)}
          />
        </label>
        <button
          disabled={save.busy}
          onClick={() =>
            patch({ monthly_budget_usd: budget === "" ? null : Number(budget) })
          }
        >
          Save budget
        </button>
        <button
          className={tenant.is_active ? "danger" : "primary"}
          disabled={save.busy}
          onClick={() => {
            if (
              !tenant.is_active ||
              confirm(`Deactivate ${tenant.name}? All of its keys stop working.`)
            )
              void patch({ is_active: !tenant.is_active });
          }}
        >
          {tenant.is_active ? "Deactivate tenant" : "Activate tenant"}
        </button>
      </div>
    </div>
  );
}

function Keys({ tenantId }: { tenantId: number }) {
  const keys = useAsync(
    () => admin<VirtualKey[]>(`/admin/tenants/${tenantId}/keys`),
    [tenantId],
  );
  const vendors = useAsync(() => admin<Vendor[]>("/config/vendors"));
  const modelNames = [
    ...new Set((vendors.data ?? []).flatMap((v) => v.models.map((m) => m.name))),
  ].sort();

  const create = useAction();
  const action = useAction();
  const [newKey, setNewKey] = useState<string>();
  const [form, setForm] = useState({
    name: "",
    rpm: "",
    tpm: "",
    expires: "",
    models: [] as string[],
  });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    await create.run(async () => {
      const created = await admin<VirtualKey & { key: string }>(
        `/admin/tenants/${tenantId}/keys`,
        {
          method: "POST",
          body: {
            name: form.name.trim(),
            rpm_limit: form.rpm ? Number(form.rpm) : null,
            tpm_limit: form.tpm ? Number(form.tpm) : null,
            expires_at: form.expires ? new Date(form.expires).toISOString() : null,
            allowed_models: form.models.length ? form.models : null,
          },
        },
      );
      setNewKey(created.key);
      setForm({ name: "", rpm: "", tpm: "", expires: "", models: [] });
      await keys.reload();
    });
  };

  const setActive = (k: VirtualKey, active: boolean) =>
    action.run(async () => {
      if (active) {
        await admin(`/admin/keys/${k.id}`, {
          method: "PATCH",
          body: { is_active: true },
        });
      } else {
        await admin(`/admin/keys/${k.id}`, { method: "DELETE" });
      }
      await keys.reload();
    });

  return (
    <>
      {newKey && (
        <div className="card banner warn stack">
          <strong>Copy this key now. It will not be shown again.</strong>
          <div className="secret">
            <span style={{ flex: 1 }}>{newKey}</span>
            <CopyButton text={newKey} />
          </div>
          <div className="row">
            <button onClick={() => setNewKey(undefined)}>I've saved it</button>
          </div>
        </div>
      )}
      <form className="card" onSubmit={submit}>
        <h2>New virtual key</h2>
        <ErrorBanner error={create.error} />
        <div className="form-grid">
          <label className="field">
            Name
            <input
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              required
            />
          </label>
          <label className="field">
            Requests / min
            <input
              type="number"
              min="1"
              placeholder="Unlimited"
              value={form.rpm}
              onChange={(e) => setForm({ ...form, rpm: e.target.value })}
            />
          </label>
          <label className="field">
            Tokens / min
            <input
              type="number"
              min="1"
              placeholder="Unlimited"
              value={form.tpm}
              onChange={(e) => setForm({ ...form, tpm: e.target.value })}
            />
          </label>
          <label className="field">
            Expires
            <input
              type="datetime-local"
              value={form.expires}
              onChange={(e) => setForm({ ...form, expires: e.target.value })}
            />
          </label>
        </div>
        <div className="stack" style={{ marginTop: 12 }}>
          <div className="muted small">
            Allowed models (none selected = all models)
          </div>
          <div className="row">
            {modelNames.length === 0 && (
              <span className="muted small">
                No models yet: add them under <Link to="/admin/vendors">Vendors & models</Link>.
              </span>
            )}
            {modelNames.map((m) => (
              <label key={m} className="row small" style={{ gap: 4 }}>
                <input
                  type="checkbox"
                  checked={form.models.includes(m)}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      models: e.target.checked
                        ? [...form.models, m]
                        : form.models.filter((x) => x !== m),
                    })
                  }
                />
                {m}
              </label>
            ))}
          </div>
          <div>
            <button className="primary" disabled={!form.name.trim() || create.busy}>
              Create key
            </button>
          </div>
        </div>
      </form>
      <div className="card">
        <ErrorBanner error={keys.error ?? action.error} />
        <DataTable
          rows={keys.data}
          rowKey={(k) => k.id}
          empty="No keys yet."
          columns={[
            { header: "Name", cell: (k) => k.name },
            { header: "Key", cell: (k) => <code>{k.key_prefix}…</code> },
            { header: "Status", cell: (k) => <StatusBadge ok={k.is_active} yes="Active" no="Revoked" /> },
            { header: "Models", cell: (k) => k.allowed_models?.join(", ") ?? "All" },
            { header: "RPM", num: true, cell: (k) => fmtNum(k.rpm_limit) },
            { header: "TPM", num: true, cell: (k) => fmtNum(k.tpm_limit) },
            { header: "Expires", cell: (k) => fmtDate(k.expires_at) },
            {
              header: "",
              cell: (k) =>
                k.is_active ? (
                  <button
                    className="danger"
                    disabled={action.busy}
                    onClick={() => {
                      if (confirm(`Revoke key "${k.name}"? It stops working immediately.`))
                        void setActive(k, false);
                    }}
                  >
                    Revoke
                  </button>
                ) : (
                  <button disabled={action.busy} onClick={() => void setActive(k, true)}>
                    Reactivate
                  </button>
                ),
            },
          ]}
        />
      </div>
    </>
  );
}

function Usage({ tenantId }: { tenantId: number }) {
  const usage = useAsync(
    () => admin<UsageRow[]>(`/admin/tenants/${tenantId}/usage`),
    [tenantId],
  );
  const t = sumUsage(usage.data ?? []);
  return (
    <>
      <ErrorBanner error={usage.error} />
      <div className="tiles">
        <Tile label="Requests (30d)" value={fmtCompact(t.requests)} sub={`${fmtNum(t.errors)} errors`} />
        <Tile label="Tokens (30d)" value={fmtCompact(t.tokens)} />
        <Tile label="Cost (30d)" value={fmtUsd(t.cost)} />
      </div>
      <div className="card">
        <h2>Daily cost</h2>
        <CostChart data={dailyTotals(usage.data ?? [])} />
      </div>
      <div className="card">
        <h2>Daily usage by key and model</h2>
        <UsageTable rows={usage.data} />
      </div>
    </>
  );
}

function Requests({ tenantId }: { tenantId: number }) {
  const logs = useAsync(
    () => admin<RequestLog[]>(`/admin/tenants/${tenantId}/requests?limit=100`),
    [tenantId],
  );
  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
        <h2 style={{ margin: 0 }}>Last 100 requests</h2>
        <button onClick={() => void logs.reload()}>Refresh</button>
      </div>
      <ErrorBanner error={logs.error} />
      <RequestsTable rows={logs.data} />
    </div>
  );
}

function Conversations({ tenantId }: { tenantId: number }) {
  const convs = useAsync(
    () => admin<Conversation[]>(`/admin/tenants/${tenantId}/conversations`),
    [tenantId],
  );
  const [open, setOpen] = useState<Conversation>();
  const messages = useAsync(
    async () =>
      open
        ? admin<Message[]>(`/admin/conversations/${open.id}/messages`)
        : [],
    [open?.id],
  );

  return (
    <div className="grid-2">
      <div className="card">
        <h2>Conversations</h2>
        <ErrorBanner error={convs.error} />
        <DataTable
          rows={convs.data}
          rowKey={(c) => c.id}
          onRowClick={setOpen}
          empty="No conversations yet."
          columns={[
            { header: "Updated", cell: (c) => fmtDate(c.updated_at) },
            { header: "Messages", num: true, cell: (c) => fmtNum(c.message_count) },
            { header: "Tokens", num: true, cell: (c) => fmtNum(c.total_tokens) },
            { header: "Summary", cell: (c) => (c.summary ? "Yes" : "—") },
          ]}
        />
      </div>
      <div className="card">
        {!open ? (
          <div className="empty">Select a conversation to read it.</div>
        ) : (
          <div className="stack">
            <h2 style={{ margin: 0 }}>
              <code>{open.id}</code>
            </h2>
            {open.system_prompt && (
              <div className="small">
                <strong>System:</strong> {open.system_prompt}
              </div>
            )}
            {open.summary && (
              <div className="banner warn small">
                <strong>Summary:</strong> {open.summary}
              </div>
            )}
            <ErrorBanner error={messages.error} />
            {messages.data?.map((m) => (
              <div key={m.seq} className={`msg ${m.role}`}>
                <div className="bubble">{m.content}</div>
                <div className="meta">
                  #{m.seq} · {m.role}
                  {m.model_name ? ` · ${m.model_name}` : ""} · {fmtNum(m.tokens)} tok
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
