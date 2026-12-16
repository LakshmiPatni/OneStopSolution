import { useMemo, useState } from "react";

function groupChats(conversations) {
  const now = Date.now();
  const oneDay = 24 * 60 * 60 * 1000;
  const sevenDays = 7 * oneDay;
  const groups = { Today: [], "Previous 7 days": [], Older: [] };

  for (const c of conversations) {
    const raw = c.updated_at || c.created_at;
    const ts = raw ? new Date(typeof raw === "number" ? raw * 1000 : raw).getTime() : now;
    const age = Number.isNaN(ts) ? 0 : Math.max(0, now - ts);
    if (age < oneDay) groups.Today.push(c);
    else if (age < sevenDays) groups["Previous 7 days"].push(c);
    else groups.Older.push(c);
  }
  return Object.entries(groups).filter(([, items]) => items.length > 0);
}

export default function Sidebar({
  open, conversations, activeId, query, onQuery, onSelect, onNew, onRename, onDelete,
  theme, onToggleTheme, onClose, availableModels = 0, onOpenHealth, onOpenLibrary,
}) {
  const [editingId, setEditingId] = useState(null);
  const [draft, setDraft] = useState("");
  const grouped = useMemo(() => groupChats(conversations), [conversations]);

  function commitRename(id) {
    const title = draft.trim();
    setEditingId(null);
    if (title) onRename(id, title);
  }

  return (
    <>
      <div
        onClick={onClose}
        className={`fixed inset-0 z-30 bg-black/40 backdrop-blur-[1px] transition-opacity duration-200 md:hidden ${
          open ? "opacity-100" : "pointer-events-none opacity-0"
        }`}
      />
      <aside
        style={{ backgroundColor: "var(--bg-sidebar)", borderColor: "var(--border-subtle)" }}
        className={`fixed inset-y-0 left-0 z-40 flex w-[260px] flex-col border-r transition-all duration-200 md:static md:z-auto ${
          open ? "translate-x-0 md:w-[260px]" : "-translate-x-full md:w-0 md:overflow-hidden md:border-r-0"
        }`}
      >
        <div className="flex items-center justify-between gap-2 px-3 pt-3.5 pb-2">
          <button
            onClick={onNew}
            className="flex flex-1 items-center gap-2 rounded-xl border px-3 py-2 text-sm font-medium transition duration-150 hover:bg-[var(--bg-hover)]"
            style={{ borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
            title="New chat (Ctrl+K)"
          >
            <span
              className="flex h-5 w-5 items-center justify-center rounded-full text-xs font-semibold text-white"
              style={{ backgroundColor: "var(--accent)" }}
            >
              +
            </span>
            <span>New chat</span>
          </button>
          <button
            onClick={onClose}
            className="rounded-lg p-2 text-sm transition duration-150 hover:bg-[var(--bg-hover)]"
            style={{ color: "var(--text-muted)" }}
            title="Collapse sidebar"
          >
            ◧
          </button>
        </div>

        <div className="px-3 pb-2.5">
          <input
            value={query}
            onChange={(e) => onQuery(e.target.value)}
            placeholder="Search chats…"
            style={{
              backgroundColor: "var(--bg-hover)",
              borderColor: "var(--border-subtle)",
              color: "var(--text-primary)",
            }}
            className="w-full rounded-xl border px-3 py-1.5 text-xs placeholder-[var(--text-muted)] focus:outline-none"
          />
        </div>

        <nav className="flex-1 overflow-y-auto px-2 pb-4">
          {conversations.length === 0 && (
            <p className="px-3 py-6 text-center text-xs" style={{ color: "var(--text-muted)" }}>
              No conversations yet
            </p>
          )}
          {grouped.map(([label, items]) => (
            <div key={label} className="mb-3">
              <p className="px-2.5 pb-1 text-[11px] font-medium uppercase tracking-wider" style={{ color: "var(--text-muted)" }}>
                {label}
              </p>
              {items.map((c) => (
                <div
                  key={c.id}
                  style={{
                    backgroundColor: c.id === activeId ? "var(--bg-hover)" : "transparent",
                    color: c.id === activeId ? "var(--text-primary)" : "var(--text-muted)",
                  }}
                  className="group mb-0.5 flex items-center gap-1 rounded-xl px-2.5 py-1.5 text-[13px] transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                >
                  {editingId === c.id ? (
                    <input
                      autoFocus
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                      onBlur={() => commitRename(c.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") commitRename(c.id);
                        if (e.key === "Escape") setEditingId(null);
                      }}
                      style={{ backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
                      className="w-full rounded px-1.5 py-0.5 text-[13px] focus:outline-none"
                    />
                  ) : (
                    <>
                      <button onClick={() => onSelect(c.id)} className="flex-1 truncate text-left">
                        {c.title}
                      </button>
                      <button
                        onClick={() => { setEditingId(c.id); setDraft(c.title); }}
                        className="rounded p-0.5 text-xs opacity-100 transition hover:text-[var(--text-primary)] sm:opacity-0 sm:group-hover:opacity-100"
                        title="Rename"
                      >
                        ✎
                      </button>
                      <button
                        onClick={() => onDelete(c.id)}
                        className="rounded p-0.5 text-xs opacity-100 transition hover:text-red-400 sm:opacity-0 sm:group-hover:opacity-100"
                        title="Delete"
                      >
                        ✕
                      </button>
                    </>
                  )}
                </div>
              ))}
            </div>
          ))}
        </nav>

        <div
          className="flex items-center justify-between border-t px-3 py-2.5 text-xs"
          style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
        >
          <button
            onClick={onOpenHealth}
            className="flex items-center gap-2 rounded-lg px-2 py-1 transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            title="Provider health & routing telemetry"
          >
            <span className={`h-2 w-2 rounded-full ${availableModels > 0 ? "bg-emerald-500" : "bg-amber-500"}`} />
            <span>{availableModels > 0 ? `${availableModels} ready` : "Status"}</span>
          </button>
          <div className="flex items-center gap-1">
            <button
              onClick={onOpenLibrary}
              className="rounded-lg px-2 py-1 transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              title="Knowledge Packs & @Personas Library"
            >
              📚 Library
            </button>
            <button
              onClick={onToggleTheme}
              className="rounded-lg px-2 py-1 transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              title={theme === "dark" ? "Switch to Warm Light" : "Switch to Warm Dark"}
            >
              {theme === "dark" ? "☀" : "☾"}
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}
