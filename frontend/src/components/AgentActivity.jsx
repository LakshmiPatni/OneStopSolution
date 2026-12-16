import { useEffect, useState } from "react";

const ICON = {
  running: <span className="inline-block h-2 w-2 animate-pulse rounded-full" style={{ backgroundColor: "var(--accent)" }} />,
  done: <span className="text-emerald-400">✓</span>,
  warn: <span className="text-amber-400">!</span>,
};

function fmt(ms) {
  if (ms == null) return null;
  return ms >= 1000 ? `${Math.round(ms / 1000)}s` : `${ms}ms`;
}

function StepRow({ step }) {
  const [showContent, setShowContent] = useState(false);
  return (
    <li className="flex gap-2.5">
      <div className="mt-1 flex h-3.5 w-3.5 shrink-0 items-center justify-center text-[11px]">{ICON[step.status] || "·"}</div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
          <span className="font-medium" style={{ color: "var(--text-primary)" }}>{step.title}</span>
          {step.model_used && <span style={{ color: "var(--text-muted)" }}>· {step.model_used}</span>}
          {step.duration_ms != null && <span style={{ color: "var(--text-muted)" }}>· {fmt(step.duration_ms)}</span>}
        </div>
        {step.detail && <p className="mt-0.5 text-xs" style={{ color: "var(--text-muted)" }}>{step.detail}</p>}
        {step.content && (
          <div className="mt-1">
            <button
              onClick={() => setShowContent((v) => !v)}
              className="text-[11px] transition hover:underline"
              style={{ color: "var(--accent)" }}
            >
              {step.step_id === "council"
                ? (showContent ? "▾ Hide Council Drafts" : "▸ View Council Drafts")
                : (showContent ? "▾ Hide blueprint" : "▸ Show blueprint")}
            </button>
            {showContent && (
              <pre
                style={{ backgroundColor: "var(--code-bg)", borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
                className="mt-1.5 max-h-64 overflow-auto whitespace-pre-wrap rounded-lg border p-2.5 text-[11px]"
              >
                {step.content}
              </pre>
            )}
          </div>
        )}
      </div>
    </li>
  );
}

export default function AgentActivity({ steps, meta, streaming }) {
  const [open, setOpen] = useState(false);
  const [showTech, setShowTech] = useState(false);

  useEffect(() => {
    if (streaming) setOpen(true);
    else setOpen(false);
  }, [streaming]);

  if (!steps || steps.length === 0) return null;

  const totalMs = meta?.latency_ms ?? steps.reduce((sum, s) => sum + (s.duration_ms || 0), 0);
  const attempts = meta?.attempts || meta?.failover_attempts || [];
  const label = streaming
    ? "Thinking…"
    : `Thought for ${fmt(totalMs) || "1s"} · ${steps.length} ${steps.length === 1 ? "step" : "steps"}`;

  return (
    <div
      style={{
        backgroundColor: open ? "var(--bg-surface)" : "transparent",
        borderColor: "var(--border-subtle)",
      }}
      className={`mb-3 transition duration-150 ${open ? "rounded-2xl border p-3.5" : ""}`}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        style={{ color: "var(--text-muted)", borderColor: "var(--border-subtle)" }}
        className={`flex items-center gap-2 text-xs transition duration-150 hover:text-[var(--text-primary)] ${
          open ? "w-full justify-between pb-2" : "rounded-full border px-3 py-1 hover:bg-[var(--bg-hover)]"
        }`}
      >
        <span className="flex items-center gap-2">
          {streaming ? (
            <span className="inline-block h-2 w-2 animate-pulse rounded-full" style={{ backgroundColor: "var(--accent)" }} />
          ) : (
            <span style={{ color: "var(--accent)" }}>✦</span>
          )}
          <span>{label}</span>
        </span>
        <span className="text-[11px]">{open ? "▾" : "▸"}</span>
      </button>

      {open && (
        <div className="mt-1 space-y-3 border-t pt-2.5" style={{ borderColor: "var(--border-subtle)" }}>
          <ol className="space-y-2.5 border-l pl-3" style={{ borderColor: "var(--border-subtle)" }}>
            {steps.map((s) => (
              <StepRow key={s.step_id} step={s} />
            ))}
          </ol>

          {(meta?.model_name || attempts.length > 0) && (
            <div className="border-t pt-2" style={{ borderColor: "var(--border-subtle)" }}>
              <button
                onClick={() => setShowTech((v) => !v)}
                className="text-[11px] transition hover:underline"
                style={{ color: "var(--text-muted)" }}
              >
                {showTech ? "▾ Hide technical details" : "▸ Technical details"}
              </button>
              {showTech && (
                <div className="mt-2 space-y-1 text-[11px]" style={{ color: "var(--text-muted)" }}>
                  {meta?.model_name && (
                    <p>Model: <span style={{ color: "var(--text-primary)" }}>{meta.model_name}</span> · Effort: {meta.effort}</p>
                  )}
                  {meta?.reason && <p>Routing: {meta.reason}</p>}
                  {attempts.length > 0 && (
                    <ul className="ml-3 list-disc space-y-0.5">
                      {attempts.map((a, i) => (
                        <li key={i}>
                          {a.model}: {a.status}
                          {a.latency_ms != null ? ` (${fmt(a.latency_ms)})` : ""}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
