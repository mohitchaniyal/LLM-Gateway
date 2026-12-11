import { BrowserRouter, Link, Navigate, Route, Routes } from "react-router-dom";
import { admin, tenant } from "./api";
import { Overview } from "./admin/Overview";
import { TenantDetail } from "./admin/TenantDetail";
import { Tenants } from "./admin/Tenants";
import { Vendors } from "./admin/Vendors";
import { LoginPage, RequireKey, Shell } from "./components/Layout";
import { Chat } from "./tenant/Chat";
import { TenantUsage } from "./tenant/Usage";

function Home() {
  return (
    <div className="center">
      <div className="stack" style={{ alignItems: "center", gap: 20 }}>
        <div className="brand" style={{ fontSize: 18 }}>
          <img src="/ui/favicon.svg" alt="" /> LLM Gateway
        </div>
        <div className="choices">
          <Link to="/admin" className="card choice">
            <h2>Admin panel</h2>
            <div className="muted">
              Vendors and models, tenants, virtual keys, usage and logs.
            </div>
          </Link>
          <Link to="/tenant" className="card choice">
            <h2>Tenant panel</h2>
            <div className="muted">
              Chat playground, conversations and your usage.
            </div>
          </Link>
        </div>
        <a href="/docs" className="small">
          API docs
        </a>
      </div>
    </div>
  );
}

export function App() {
  return (
    <BrowserRouter basename="/ui">
      <Routes>
        <Route path="/" element={<Home />} />

        <Route
          path="/admin/login"
          element={
            <LoginPage
              role="admin"
              title="Admin sign in"
              hint={<>Use the gateway's <code>ADMIN_API_KEY</code>.</>}
              placeholder="Admin key"
              verify={(key) => admin("/admin/tenants", { key })}
            />
          }
        />
        <Route
          path="/admin"
          element={
            <RequireKey role="admin">
              <Shell
                role="admin"
                title="Admin"
                links={[
                  { to: "/admin", label: "Overview", end: true },
                  { to: "/admin/tenants", label: "Tenants" },
                  { to: "/admin/vendors", label: "Vendors & models" },
                ]}
              />
            </RequireKey>
          }
        >
          <Route index element={<Overview />} />
          <Route path="tenants" element={<Tenants />} />
          <Route path="tenants/:id" element={<TenantDetail />} />
          <Route path="vendors" element={<Vendors />} />
        </Route>

        <Route
          path="/tenant/login"
          element={
            <LoginPage
              role="tenant"
              title="Tenant sign in"
              hint={<>Use a virtual key (<code>vk-…</code>) from your admin.</>}
              placeholder="vk-…"
              verify={(key) => tenant("/me", { key })}
            />
          }
        />
        <Route
          path="/tenant"
          element={
            <RequireKey role="tenant">
              <Shell
                role="tenant"
                title="Tenant"
                links={[
                  { to: "/tenant", label: "Chat", end: false },
                  { to: "/tenant/usage", label: "Usage & key" },
                ]}
              />
            </RequireKey>
          }
        >
          <Route index element={<Chat />} />
          <Route path="c/:id" element={<Chat />} />
          <Route path="usage" element={<TenantUsage />} />
        </Route>

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
