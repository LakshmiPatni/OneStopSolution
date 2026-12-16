function getHost(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

// Compact horizontal strip of clickable source cards shown above a Deep Research reply.
export function SourceStrip({ sources }) {
  if (!sources?.length) return null;
  return (
    <div className="mb-3 flex gap-2 overflow-x-auto pb-1">
      {sources.map((s, i) => {
        const url = s.url || s.href || "";
        const idx = s.index ?? i + 1;
        const host = getHost(url);
        return (
          <a
            key={i}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            title={s.title || url}
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
            className="flex min-w-[11rem] max-w-[14rem] shrink-0 flex-col justify-between rounded-xl border p-2.5 text-left transition duration-150 hover:bg-[var(--bg-hover)]"
          >
            <div className="flex items-center gap-1.5 text-[11px]" style={{ color: "var(--text-muted)" }}>
              <span
                className="flex h-4 min-w-[1rem] items-center justify-center rounded px-1 font-mono text-[10px] font-semibold text-white"
                style={{ backgroundColor: "var(--accent)" }}
              >
                {idx}
              </span>
              <span className="truncate">{host}</span>
            </div>
            <p className="mt-1 line-clamp-2 text-xs font-medium" style={{ color: "var(--text-primary)" }}>
              {s.title || host}
            </p>
          </a>
        );
      })}
    </div>
  );
}

// Clickable web sources shown under a grounded answer.
export default function SourcePills({ sources }) {
  if (!sources?.length) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-1.5">
      {sources.map((s, i) => {
        const url = s.url || s.href || "";
        const host = getHost(url);
        const idx = s.index ?? i + 1;
        return (
          <a
            key={i}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            title={s.title || url}
            style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
            className="max-w-[16rem] truncate rounded-full border px-2.5 py-0.5 text-xs transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            [{idx}] {s.title ? `${s.title.slice(0, 32)} · ${host}` : host}
          </a>
        );
      })}
    </div>
  );
}
