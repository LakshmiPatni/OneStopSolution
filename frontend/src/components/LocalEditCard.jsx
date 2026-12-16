import { useMemo, useState } from "react";
import { api } from "../api.js";

function computeLineDiff(before = "", after = "") {
  const a = before.split("\n");
  const b = after.split("\n");
  const n = a.length;
  const m = b.length;
  if (n * m > 120_000) {
    return [
      ...a.slice(0, 40).map((t) => ({ type: "del", text: t })),
      ...b.slice(0, 40).map((t) => ({ type: "add", text: t })),
    ];
  }
  const dp = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const rows = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      rows.push({ type: "same", text: a[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ type: "del", text: a[i++] });
    } else {
      rows.push({ type: "add", text: b[j++] });
    }
  }
  while (i < n) rows.push({ type: "del", text: a[i++] });
  while (j < m) rows.push({ type: "add", text: b[j++] });
  return rows;
}

function SingleLocalEditCard({ edit }) {
  const [status, setStatus] = useState(edit.status || "pending");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState(false);

  const rows = useMemo(
    () => computeLineDiff(edit.before_content || "", edit.after_content || ""),
    [edit.before_content, edit.after_content],
  );
  const changedCount = rows.filter((r) => r.type !== "same").length;
  const visibleRows = expanded ? rows : rows.slice(0, 45);

  async function handleApprove() {
    setBusy(true);
    setError("");
    try {
      await api.approveLocalEdit(edit.id);
      setStatus("approved");
    } catch (e) {
      setError(e.message || "Failed to apply edit");
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    setBusy(true);
    setError("");
    try {
      await api.rejectLocalEdit(edit.id);
      setStatus("rejected");
    } catch (e) {
      setError(e.message || "Failed to reject edit");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)" }}
      className="my-3 overflow-hidden rounded-2xl border"
    >
      <div
        style={{ borderColor: "var(--border-subtle)" }}
        className="flex flex-wrap items-center justify-between gap-2 border-b px-3.5 py-2.5"
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="text-sm">📝</span>
          <span className="truncate font-mono text-xs font-medium" style={{ color: "var(--text-primary)" }}>
            {edit.rel_path}
          </span>
          <span className="text-[11px]" style={{ color: "var(--text-muted)" }}>
            {changedCount} changed line{changedCount === 1 ? "" : "s"}
          </span>
        </div>

        <div className="flex items-center gap-2">
          {status === "pending" ? (
            <>
              <button
                type="button"
                disabled={busy}
                onClick={handleReject}
                style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
                className="rounded-lg border px-2.5 py-1 text-xs font-medium transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-40"
              >
                Reject
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={handleApprove}
                style={{ backgroundColor: "var(--accent)" }}
                className="rounded-lg px-3 py-1 text-xs font-medium text-white transition hover:opacity-90 disabled:opacity-40"
              >
                {busy ? "Applying…" : "Approve & Write"}
              </button>
            </>
          ) : status === "approved" ? (
            <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-400">
              ✓ Applied to disk
            </span>
          ) : (
            <span
              style={{ backgroundColor: "var(--bg-hover)", color: "var(--text-muted)" }}
              className="rounded-full px-2.5 py-0.5 text-[11px] font-medium"
            >
              ✕ Rejected
            </span>
          )}
        </div>
      </div>

      {error && (
        <div className="border-b border-red-500/20 bg-red-500/10 px-3.5 py-1.5 text-xs text-red-400">
          {error}
        </div>
      )}

      <div style={{ backgroundColor: "var(--code-bg)" }} className="max-h-72 overflow-auto font-mono text-[12px] leading-5">
        {visibleRows.map((r, idx) => (
          <div
            key={idx}
            className="whitespace-pre px-3.5"
            style={{
              backgroundColor:
                r.type === "add"
                  ? "rgba(16, 185, 129, 0.14)"
                  : r.type === "del"
                    ? "rgba(239, 68, 68, 0.14)"
                    : "transparent",
              color:
                r.type === "add"
                  ? "#34d399"
                  : r.type === "del"
                    ? "#f87171"
                    : "var(--text-muted)",
            }}
          >
            <span className="mr-2 select-none opacity-60">{r.type === "add" ? "+" : r.type === "del" ? "-" : " "}</span>
            {r.text}
          </div>
        ))}
        {rows.length > 45 && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            style={{ color: "var(--accent)", borderColor: "var(--border-subtle)" }}
            className="w-full border-t px-3.5 py-1.5 text-left text-[11px] hover:bg-[var(--bg-hover)]"
          >
            {expanded ? "Show fewer lines" : `Show all ${rows.length} lines`}
          </button>
        )}
      </div>
    </div>
  );
}

export default function LocalEditCards({ edits }) {
  if (!edits || edits.length === 0) return null;
  return (
    <div className="my-2">
      {edits.map((e) => (
        <SingleLocalEditCard key={e.id} edit={e} />
      ))}
    </div>
  );
}
