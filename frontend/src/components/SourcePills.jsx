// Clickable web sources shown under a grounded answer.
export default function SourcePills({ sources }) {
  if (!sources?.length) return null;
  return (
    <div className="mt-3 flex flex-wrap gap-1.5">
      {sources.map((s, i) => {
        const url = s.url || s.href || "";
        let host = url;
        try {
          host = new URL(url).hostname.replace(/^www\./, "");
        } catch {
          /* keep the raw link text */
        }
        return (
          <a
            key={i}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            title={s.title || url}
            className="max-w-[16rem] truncate rounded-full border border-zinc-700 px-2.5 py-0.5 text-xs text-zinc-300 hover:border-zinc-500 hover:text-zinc-100"
          >
            [{i + 1}] {s.title ? `${s.title.slice(0, 32)} · ${host}` : host}
          </a>
        );
      })}
    </div>
  );
}
