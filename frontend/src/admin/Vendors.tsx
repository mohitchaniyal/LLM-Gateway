import { useState, type FormEvent } from "react";
import { admin, type Vendor } from "../api";
import {
  DataTable,
  ErrorBanner,
  PageHead,
  StatusBadge,
  useAction,
  useAsync,
} from "../components/ui";
import { fmtNum, fmtUsd } from "../format";

const PROVIDERS = ["openai", "anthropic", "nvidia", "groq", "cohere", "mock"];

const KEY_HINTS: Record<string, string> = {
  openai: "sk-…",
  anthropic: "sk-ant-…",
  nvidia: "nvapi-…",
  groq: "gsk_…",
  cohere: "Cohere API key",
  mock: "—",
};

export function Vendors() {
  const vendors = useAsync(() => admin<Vendor[]>("/config/vendors"));

  return (
    <div className="page">
      <PageHead
        title="Vendors & models"
        subtitle="A vendor's name picks its adapter: openai, anthropic, nvidia, groq, cohere or mock (echo, for testing). Prices are USD per million tokens."
      />
      <NewVendor onCreated={vendors.reload} existing={vendors.data ?? []} />
      <ErrorBanner error={vendors.error} />
      {vendors.data?.length === 0 && (
        <div className="card empty">No vendors yet. Add one above.</div>
      )}
      {vendors.data?.map((v) => (
        <VendorCard key={v.id} vendor={v} onChange={vendors.reload} />
      ))}
    </div>
  );
}

function NewVendor({
  onCreated,
  existing,
}: {
  onCreated: () => void;
  existing: Vendor[];
}) {
  const create = useAction();
  const free = PROVIDERS.filter((p) => !existing.some((v) => v.name === p));
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const chosen = name || free[0] || "";

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const ok = await create.run(() =>
      admin("/config/vendors", {
        method: "POST",
        body: { name: chosen, api_key: key || "unused", is_active: true },
      }),
    );
    if (ok) {
      setKey("");
      setName("");
      onCreated();
    }
  };

  if (free.length === 0) return null;
  return (
    <form className="card" onSubmit={submit}>
      <h2>New vendor</h2>
      <ErrorBanner error={create.error} />
      <div className="form-grid">
        <label className="field">
          Provider
          <select value={chosen} onChange={(e) => setName(e.target.value)}>
            {free.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </label>
        <label className="field" style={{ gridColumn: "span 2" }}>
          Provider API key {chosen === "mock" && "(not needed)"}
          <input
            type="password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder={KEY_HINTS[chosen] ?? "API key"}
            required={chosen !== "mock"}
            autoComplete="off"
          />
        </label>
        <button className="primary" disabled={create.busy}>
          Add vendor
        </button>
      </div>
      <div className="muted small" style={{ marginTop: 8 }}>
        The key is encrypted at rest and never returned by the API.
      </div>
    </form>
  );
}

function VendorCard({
  vendor,
  onChange,
}: {
  vendor: Vendor;
  onChange: () => void;
}) {
  const act = useAction();
  const [tierName, setTierName] = useState("");
  const [model, setModel] = useState({
    name: "",
    tier: "",
    input: "",
    output: "",
    cached: "",
    cacheWrite: "",
    context: "128000",
  });

  const addTier = async (e: FormEvent) => {
    e.preventDefault();
    if (
      await act.run(() =>
        admin(`/config/vendors/${vendor.id}/vendor-tiers`, {
          method: "POST",
          body: { name: tierName.trim() },
        }),
      )
    ) {
      setTierName("");
      onChange();
    }
  };

  const addModel = async (e: FormEvent) => {
    e.preventDefault();
    const tierId = model.tier || String(vendor.tiers[0]?.id ?? "");
    if (
      await act.run(() =>
        admin(`/config/vendors/${vendor.id}/vendor-tiers/${tierId}/models`, {
          method: "POST",
          body: {
            name: model.name.trim(),
            price_per_m_input_tokens: Number(model.input || 0),
            price_per_m_output_tokens: Number(model.output || 0),
            price_per_m_cached_tokens: Number(model.cached || 0),
            price_per_m_cache_writes_tokens: Number(model.cacheWrite || 0),
            context_window: Number(model.context || 128000),
          },
        }),
      )
    ) {
      setModel({ ...model, name: "", input: "", output: "", cached: "", cacheWrite: "" });
      onChange();
    }
  };

  const remove = () => {
    if (confirm(`Delete vendor ${vendor.name} with all its tiers and models?`))
      void act
        .run(() => admin(`/config/vendors/${vendor.id}`, { method: "DELETE" }))
        .then((ok) => ok && onChange());
  };

  const price = (field: keyof typeof model, label: string) => (
    <label className="field">
      {label}
      <input
        type="number"
        min="0"
        step="any"
        value={model[field]}
        onChange={(e) => setModel({ ...model, [field]: e.target.value })}
        placeholder="0"
      />
    </label>
  );

  return (
    <div className="card">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="row">
          <h2 style={{ margin: 0 }}>{vendor.name}</h2>
          <StatusBadge ok={vendor.is_active} />
          <span className="muted small">
            Tiers: {vendor.tiers.map((t) => t.name).join(", ") || "none"}
          </span>
        </div>
        <button className="danger" onClick={remove} disabled={act.busy}>
          Delete
        </button>
      </div>
      <ErrorBanner error={act.error} />
      <div style={{ margin: "12px 0" }}>
        <DataTable
          rows={vendor.models}
          rowKey={(m) => m.id}
          empty="No models yet."
          columns={[
            { header: "Model", cell: (m) => m.name },
            { header: "Tier", cell: (m) => m.tier.name },
            { header: "Input / M", num: true, cell: (m) => fmtUsd(m.price_per_m_input_tokens) },
            { header: "Output / M", num: true, cell: (m) => fmtUsd(m.price_per_m_output_tokens) },
            { header: "Cached / M", num: true, cell: (m) => fmtUsd(m.price_per_m_cached_tokens) },
            { header: "Cache write / M", num: true, cell: (m) => fmtUsd(m.price_per_m_cache_writes_tokens) },
            { header: "Context", num: true, cell: (m) => fmtNum(m.context_window) },
          ]}
        />
      </div>
      <form onSubmit={addTier} className="row" style={{ marginBottom: 12 }}>
        <input
          placeholder="New tier name, e.g. default"
          value={tierName}
          onChange={(e) => setTierName(e.target.value)}
        />
        <button disabled={!tierName.trim() || act.busy}>Add tier</button>
      </form>
      {vendor.tiers.length > 0 ? (
        <form onSubmit={addModel} className="form-grid">
          <label className="field">
            Model name
            <input
              value={model.name}
              onChange={(e) => setModel({ ...model, name: e.target.value })}
              placeholder="e.g. gpt-4o-mini"
              required
            />
          </label>
          <label className="field">
            Tier
            <select
              value={model.tier || String(vendor.tiers[0].id)}
              onChange={(e) => setModel({ ...model, tier: e.target.value })}
            >
              {vendor.tiers.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </label>
          {price("input", "Input $/M")}
          {price("output", "Output $/M")}
          {price("cached", "Cached $/M")}
          {price("cacheWrite", "Cache write $/M")}
          <label className="field">
            Context window
            <input
              type="number"
              min="1"
              value={model.context}
              onChange={(e) => setModel({ ...model, context: e.target.value })}
            />
          </label>
          <button className="primary" disabled={!model.name.trim() || act.busy}>
            Add model
          </button>
        </form>
      ) : (
        <div className="muted small">Add a tier first, then models.</div>
      )}
    </div>
  );
}
