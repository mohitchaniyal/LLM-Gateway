import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useNavigate, useParams } from "react-router-dom";
import {
  streamChat,
  tenant,
  type ContextInfo,
  type Conversation,
  type Message,
  type ModelInfo,
  type TurnUsage,
} from "../api";
import { ErrorBanner, useAsync } from "../components/ui";
import { fmtDate, fmtNum, fmtUsd } from "../format";

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  model?: string | null;
  usage?: TurnUsage;
  context?: ContextInfo;
  pending?: boolean;
}

function title(c: Conversation) {
  return `${fmtDate(c.updated_at)} · ${c.message_count} msgs`;
}

export function Chat() {
  const { id } = useParams();
  const navigate = useNavigate();
  const conversations = useAsync(() => tenant<Conversation[]>("/conversations?limit=100"));
  const models = useAsync(() => tenant<{ data: ModelInfo[] }>("/models"));

  const [model, setModel] = useState("");
  const [system, setSystem] = useState("");
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [error, setError] = useState<string>();
  const [sending, setSending] = useState(false);
  const skipLoad = useRef<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const modelList = models.data?.data ?? [];
  useEffect(() => {
    if (!model && modelList.length) setModel(modelList[0].id);
  }, [model, modelList]);

  // Load history when opening a conversation (not right after creating it).
  useEffect(() => {
    setError(undefined);
    if (!id) {
      setMessages([]);
      return;
    }
    if (skipLoad.current === id) return;
    tenant<Message[]>(`/conversations/${id}/messages`)
      .then((rows) => {
        setMessages(
          rows.map((m) => ({ role: m.role, content: m.content, model: m.model_name })),
        );
        const last = [...rows].reverse().find((m) => m.model_name);
        if (last?.model_name) setModel(last.model_name);
      })
      .catch((e) => setError(e.message));
  }, [id]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const updateLast = (fn: (m: ChatMessage) => ChatMessage) =>
    setMessages((ms) => [...ms.slice(0, -1), fn(ms[ms.length - 1])]);

  const send = async () => {
    const text = input.trim();
    if (!text || !model || sending) return;
    setError(undefined);
    setSending(true);
    setInput("");
    const before = messages;
    setMessages([
      ...messages,
      { role: "user", content: text },
      { role: "assistant", content: "", model, pending: true },
    ]);

    let context: ContextInfo | undefined;
    try {
      await streamChat(
        {
          conversation_id: id,
          model,
          message: text,
          system: !id && system.trim() ? system.trim() : undefined,
        },
        (e) => {
          if (e.type === "start") {
            context = e.context;
            if (!id) {
              skipLoad.current = e.conversation_id;
              navigate(`/tenant/c/${e.conversation_id}`, { replace: true });
            }
          } else if (e.type === "delta") {
            updateLast((m) => ({ ...m, content: m.content + e.text }));
          } else if (e.type === "done") {
            updateLast((m) => ({ ...m, pending: false, usage: e.usage, context }));
          } else if (e.type === "error") {
            throw new Error(e.message);
          }
        },
      );
      void conversations.reload();
    } catch (e) {
      // The gateway saves nothing for a failed turn: put the text back.
      setMessages(before);
      setInput(text);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSending(false);
    }
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  };

  const remove = async () => {
    if (!id || !confirm("Delete this conversation?")) return;
    try {
      await tenant(`/conversations/${id}`, { method: "DELETE" });
      await conversations.reload();
      navigate("/tenant");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <div className="chat">
      <aside className="chat-list">
        <button
          className="primary"
          style={{ width: "100%", marginBottom: 10 }}
          onClick={() => {
            skipLoad.current = null;
            navigate("/tenant");
          }}
        >
          + New chat
        </button>
        {conversations.data?.length === 0 && (
          <div className="muted small" style={{ padding: 8 }}>
            No conversations yet.
          </div>
        )}
        {conversations.data?.map((c) => (
          <button
            key={c.id}
            className={`item${c.id === id ? " active" : ""}`}
            onClick={() => {
              skipLoad.current = null;
              navigate(`/tenant/c/${c.id}`);
            }}
          >
            <div className="small">{title(c)}</div>
            <div className="muted small mono">{c.id.slice(0, 8)}</div>
          </button>
        ))}
      </aside>

      <section className="chat-main">
        <div className="chat-head row" style={{ justifyContent: "space-between" }}>
          <div className="row">
            <strong>{id ? "Conversation" : "New conversation"}</strong>
            {id && <code className="muted">{id}</code>}
          </div>
          <div className="row">
            <select
              value={model}
              onChange={(e) => setModel(e.target.value)}
              aria-label="Model"
            >
              {modelList.length === 0 && <option value="">No models available</option>}
              {modelList.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.id} ({m.owned_by})
                </option>
              ))}
            </select>
            {id && (
              <button className="danger" onClick={remove}>
                Delete
              </button>
            )}
          </div>
        </div>

        <div className="messages">
          <ErrorBanner error={error ?? models.error} />
          {!id && (
            <label className="field" style={{ maxWidth: 760 }}>
              System prompt (optional, saved with the conversation)
              <textarea
                rows={2}
                value={system}
                onChange={(e) => setSystem(e.target.value)}
                placeholder="You are a helpful assistant."
              />
            </label>
          )}
          {messages.length === 0 && (
            <div className="empty">
              Send a message to start. Each turn only sends your new message;
              the gateway keeps the history.
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`msg ${m.role}`}>
              <div className="bubble">
                {m.content || (m.pending ? "…" : "")}
              </div>
              <Meta m={m} />
            </div>
          ))}
          <div ref={bottom} />
        </div>

        <div className="composer">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKey}
            placeholder="Message (Enter to send, Shift+Enter for a new line)"
            disabled={sending}
          />
          <button className="primary" onClick={() => void send()} disabled={!input.trim() || !model || sending}>
            {sending ? "…" : "Send"}
          </button>
        </div>
      </section>
    </div>
  );
}

function Meta({ m }: { m: ChatMessage }) {
  if (m.role !== "assistant" || m.pending) return null;
  const parts: string[] = [];
  if (m.model) parts.push(m.model);
  if (m.usage) {
    parts.push(
      `${fmtNum(m.usage.input_tokens + m.usage.cached_tokens)} in / ${fmtNum(m.usage.output_tokens)} out`,
      fmtUsd(m.usage.cost_usd),
    );
  }
  if (m.context) {
    parts.push(`${m.context.messages_sent} history msgs sent`);
    if (m.context.truncated) parts.push("older history trimmed");
    if (m.context.summary_used) parts.push("summary used");
  }
  return parts.length ? <div className="meta">{parts.join(" · ")}</div> : null;
}
