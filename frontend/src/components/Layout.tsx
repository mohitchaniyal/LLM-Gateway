import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { ApiError, session, type Role } from "../api";
import { ErrorBanner } from "./ui";

export function Shell({
  role,
  title,
  links,
  footer,
}: {
  role: Role;
  title: string;
  links: { to: string; label: string; end?: boolean }[];
  footer?: ReactNode;
}) {
  const navigate = useNavigate();
  const logout = () => {
    session.clear(role);
    navigate(`/${role}/login`);
  };

  // Any 401 from the API (revoked/expired key) signs the user out.
  useEffect(() => {
    const onUnauthorized = () => logout();
    window.addEventListener("llmgw:unauthorized", onUnauthorized);
    return () =>
      window.removeEventListener("llmgw:unauthorized", onUnauthorized);
  });

  return (
    <div className="shell">
      <nav className="sidebar">
        <div className="brand">
          <img src="/ui/favicon.svg" alt="" /> LLM Gateway
        </div>
        <div className="role muted small">{title}</div>
        {links.map((l) => (
          <NavLink key={l.to} to={l.to} end={l.end} className="nav">
            {l.label}
          </NavLink>
        ))}
        <div className="spacer" />
        {footer}
        <button type="button" onClick={logout}>
          Sign out
        </button>
      </nav>
      <main className="main">
        <Outlet />
      </main>
    </div>
  );
}

/** Redirects to the login page when no key is stored for the role. */
export function RequireKey({
  role,
  children,
}: {
  role: Role;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  const has = !!session.get(role);
  useEffect(() => {
    if (!has) navigate(`/${role}/login`, { replace: true });
  }, [has, navigate, role]);
  return has ? <>{children}</> : null;
}

export function LoginPage({
  role,
  title,
  hint,
  placeholder,
  verify,
}: {
  role: Role;
  title: string;
  hint: ReactNode;
  placeholder: string;
  verify: (key: string) => Promise<unknown>;
}) {
  const navigate = useNavigate();
  const [key, setKey] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await verify(key.trim());
      session.set(role, key.trim());
      navigate(`/${role}`);
    } catch (err) {
      setError(
        err instanceof ApiError && err.status === 401
          ? "That key was not accepted."
          : String(err instanceof Error ? err.message : err),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="center">
      <form className="card login stack" onSubmit={submit}>
        <div className="brand" style={{ padding: 0 }}>
          <img src="/ui/favicon.svg" alt="" /> LLM Gateway
        </div>
        <h1>{title}</h1>
        <div className="muted small">{hint}</div>
        <ErrorBanner error={error} />
        <input
          type="password"
          autoFocus
          placeholder={placeholder}
          value={key}
          onChange={(e) => setKey(e.target.value)}
          autoComplete="off"
        />
        <button className="primary" disabled={!key.trim() || busy}>
          {busy ? "Checking…" : "Sign in"}
        </button>
        <NavLink to="/" className="small">
          ← Back
        </NavLink>
      </form>
    </div>
  );
}
