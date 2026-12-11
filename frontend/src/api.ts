// Thin typed client for the gateway. Keys live in sessionStorage, so they
// are cleared when the tab closes.

export type Role = "admin" | "tenant";

const STORAGE: Record<Role, string> = {
  admin: "llmgw.adminKey",
  tenant: "llmgw.virtualKey",
};

export const session = {
  get: (role: Role) => sessionStorage.getItem(STORAGE[role]),
  set: (role: Role, key: string) => sessionStorage.setItem(STORAGE[role], key),
  clear: (role: Role) => sessionStorage.removeItem(STORAGE[role]),
};

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

function headers(role: Role, key?: string): Record<string, string> {
  const token = key ?? session.get(role) ?? "";
  return role === "admin"
    ? { "X-Admin-Key": token }
    : { Authorization: `Bearer ${token}` };
}

async function errorFrom(res: Response): Promise<ApiError> {
  let detail = res.statusText;
  try {
    const body = await res.json();
    detail =
      typeof body.detail === "string"
        ? body.detail
        : JSON.stringify(body.detail ?? body);
  } catch {
    /* not JSON */
  }
  if (res.status === 401) {
    window.dispatchEvent(new CustomEvent("llmgw:unauthorized"));
  }
  return new ApiError(res.status, detail);
}

export async function api<T>(
  role: Role,
  path: string,
  opts: { method?: string; body?: unknown; key?: string } = {},
): Promise<T> {
  const res = await fetch(path, {
    method: opts.method ?? "GET",
    headers: {
      ...headers(role, opts.key),
      ...(opts.body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) throw await errorFrom(res);
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const admin = <T>(path: string, opts?: Parameters<typeof api>[2]) =>
  api<T>("admin", `/api/v1${path}`, opts);
export const tenant = <T>(path: string, opts?: Parameters<typeof api>[2]) =>
  api<T>("tenant", `/v1${path}`, opts);

// ------------------------------------------------------------------ types
export interface Tier {
  id: number;
  name: string;
}
export interface Model {
  id: number;
  name: string;
  price_per_m_input_tokens: string;
  price_per_m_output_tokens: string;
  price_per_m_cached_tokens: string;
  price_per_m_cache_writes_tokens: string;
  context_window: number;
  tier: Tier;
}
export interface Vendor {
  id: number;
  name: string;
  is_active: boolean;
  tiers: Tier[];
  models: Model[];
}
export interface Tenant {
  id: number;
  name: string;
  is_active: boolean;
  monthly_budget_usd: string | null;
  created_at: string;
}
export interface VirtualKey {
  id: number;
  tenant_id: number;
  name: string;
  key_prefix: string;
  allowed_models: string[] | null;
  rpm_limit: number | null;
  tpm_limit: number | null;
  expires_at: string | null;
  is_active: boolean;
  created_at: string;
}
export interface UsageRow {
  day: string;
  tenant_id: number;
  virtual_key_id: number;
  model_name: string;
  requests: number;
  errors: number;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost_usd: string;
}
export interface RequestLog {
  request_id: string;
  trace_id: string | null;
  virtual_key_id: number;
  conversation_id: string | null;
  model_name: string;
  kind: string;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost_usd: string;
  latency_ms: number;
  status: string;
  error: string | null;
  created_at: string;
}
export interface Conversation {
  id: string;
  virtual_key_id: number;
  system_prompt: string | null;
  summary: string | null;
  message_count: number;
  total_tokens: number;
  created_at: string;
  updated_at: string;
}
export interface Message {
  seq: number;
  role: "user" | "assistant";
  content: string;
  model_name: string | null;
  tokens: number;
  request_id: string | null;
  created_at: string;
}
export interface Me {
  tenant_id: number;
  tenant_name: string;
  key_id: number;
  key_prefix: string;
  allowed_models: string[] | null;
  rpm_limit: number | null;
  tpm_limit: number | null;
  monthly_budget_usd: number | null;
  spent_this_month_usd: number;
  expires_at: string | null;
}
export interface ModelInfo {
  id: string;
  owned_by: string;
  context_window: number;
}
export interface TurnUsage {
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost_usd: number;
}
export interface ContextInfo {
  messages_sent: number;
  tokens: number;
  truncated: boolean;
  summary_used: boolean;
}

// -------------------------------------------------------- streaming chat
export type ChatEvent =
  | { type: "start"; conversation_id: string; request_id: string; context: ContextInfo }
  | { type: "delta"; text: string }
  | { type: "done"; finish_reason: string | null; usage: TurnUsage }
  | { type: "error"; message: string };

export interface ChatRequest {
  conversation_id?: string;
  model: string;
  message: string;
  system?: string;
  max_tokens?: number;
  temperature?: number;
}

/** POST /v1/chat with stream=true; calls onEvent for each SSE event. */
export async function streamChat(
  body: ChatRequest,
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch("/v1/chat", {
    method: "POST",
    headers: { ...headers("tenant"), "Content-Type": "application/json" },
    body: JSON.stringify({ ...body, stream: true }),
    signal,
  });
  if (!res.ok || !res.body) throw await errorFrom(res);

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let sep;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      for (const line of chunk.split("\n")) {
        if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)));
      }
    }
  }
}
