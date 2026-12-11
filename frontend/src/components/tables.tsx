import type { RequestLog, UsageRow } from "../api";
import { fmtDate, fmtNum, fmtUsd } from "../format";
import { DataTable } from "./ui";

export function UsageTable({ rows }: { rows: UsageRow[] | undefined }) {
  return (
    <DataTable
      rows={rows ? [...rows].reverse() : undefined}
      rowKey={(r) => `${r.day}-${r.virtual_key_id}-${r.model_name}`}
      empty="No usage yet. Usage rolls up every 5 minutes."
      columns={[
        { header: "Day", cell: (r) => r.day },
        { header: "Key", cell: (r) => `#${r.virtual_key_id}` },
        { header: "Model", cell: (r) => r.model_name },
        { header: "Requests", num: true, cell: (r) => fmtNum(r.requests) },
        { header: "Errors", num: true, cell: (r) => fmtNum(r.errors) },
        { header: "Input tok", num: true, cell: (r) => fmtNum(r.input_tokens) },
        { header: "Output tok", num: true, cell: (r) => fmtNum(r.output_tokens) },
        { header: "Cached tok", num: true, cell: (r) => fmtNum(r.cached_tokens) },
        { header: "Cost", num: true, cell: (r) => fmtUsd(r.cost_usd) },
      ]}
    />
  );
}

export function RequestsTable({
  rows,
  jaegerUrl = "http://localhost:16686",
}: {
  rows: RequestLog[] | undefined;
  jaegerUrl?: string;
}) {
  return (
    <DataTable
      rows={rows}
      rowKey={(r) => r.request_id}
      empty="No requests yet."
      columns={[
        { header: "Time", cell: (r) => fmtDate(r.created_at) },
        {
          header: "Status",
          cell: (r) => (
            <span
              className={`badge ${r.status === "success" ? "good" : "bad"}`}
              title={r.error ?? undefined}
            >
              {r.status}
            </span>
          ),
        },
        { header: "Kind", cell: (r) => r.kind },
        { header: "Model", cell: (r) => r.model_name },
        { header: "Key", cell: (r) => `#${r.virtual_key_id}` },
        { header: "In", num: true, cell: (r) => fmtNum(r.input_tokens) },
        { header: "Out", num: true, cell: (r) => fmtNum(r.output_tokens) },
        { header: "Cost", num: true, cell: (r) => fmtUsd(r.cost_usd) },
        { header: "Latency", num: true, cell: (r) => `${fmtNum(r.latency_ms)} ms` },
        {
          header: "Trace",
          cell: (r) =>
            r.trace_id ? (
              <a href={`${jaegerUrl}/trace/${r.trace_id}`} target="_blank" rel="noreferrer">
                {r.trace_id.slice(0, 8)}…
              </a>
            ) : (
              "—"
            ),
        },
      ]}
    />
  );
}
