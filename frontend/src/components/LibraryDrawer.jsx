import { useEffect, useState } from "react";
import { api } from "../api.js";

export default function LibraryDrawer({ open, onClose, onChanged }) {
  const [tab, setTab] = useState("packs");
  const [packs, setPacks] = useState([]);
  const [personas, setPersonas] = useState([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // New pack form
  const [packName, setPackName] = useState("");
  const [packDesc, setPackDesc] = useState("");

  // New persona form
  const [handle, setHandle] = useState("");
  const [pName, setPName] = useState("");
  const [pPrompt, setPPrompt] = useState("");

  async function refresh() {
    try {
      const [pk, ps] = await Promise.all([api.knowledgePacks(), api.personas()]);
      setPacks(pk);
      setPersonas(ps);
      onChanged?.(pk, ps);
    } catch (e) {
      setError(e.message);
    }
  }

  useEffect(() => {
    if (open) refresh();
  }, [open]);

  async function handleCreatePack(e) {
    e.preventDefault();
    if (!packName.trim()) return;
    setBusy(true);
    setError("");
    try {
      await api.createKnowledgePack(packName.trim(), packDesc.trim());
      setPackName("");
      setPackDesc("");
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload(packId, file) {
    if (!file) return;
    setBusy(true);
    setError("");
    try {
      await api.uploadKnowledgeDoc(packId, file);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeletePack(id) {
    setBusy(true);
    try {
      await api.deleteKnowledgePack(id);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleCreatePersona(e) {
    e.preventDefault();
    if (!handle.trim() || !pName.trim() || !pPrompt.trim()) return;
    setBusy(true);
    setError("");
    try {
      await api.createPersona({ handle: handle.trim(), name: pName.trim(), system_prompt: pPrompt.trim(), preferred_mode: "auto" });
      setHandle("");
      setPName("");
      setPPrompt("");
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDeletePersona(id) {
    setBusy(true);
    try {
      await api.deletePersona(id);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div
        onClick={onClose}
        className={`fixed inset-0 z-40 bg-black/45 transition-opacity ${open ? "opacity-100" : "pointer-events-none opacity-0"}`}
      />
      <aside
        style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
        className={`fixed right-0 top-0 z-50 flex h-full w-[28rem] max-w-full flex-col border-l shadow-xl transition-transform duration-200 ${
          open ? "translate-x-0" : "translate-x-full"
        }`}
      >
        <div
          style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
          className="flex items-center justify-between border-b px-5 py-3.5"
        >
          <div className="flex items-center gap-2">
            <span className="text-sm font-semibold">Library</span>
            <div style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-app)" }} className="flex rounded-lg border p-0.5 text-xs">
              <button
                onClick={() => setTab("packs")}
                style={{
                  backgroundColor: tab === "packs" ? "var(--bg-surface)" : "transparent",
                  color: tab === "packs" ? "var(--text-primary)" : "var(--text-muted)",
                }}
                className="rounded-md px-2.5 py-1 font-medium"
              >
                Knowledge Packs
              </button>
              <button
                onClick={() => setTab("personas")}
                style={{
                  backgroundColor: tab === "personas" ? "var(--bg-surface)" : "transparent",
                  color: tab === "personas" ? "var(--text-primary)" : "var(--text-muted)",
                }}
                className="rounded-md px-2.5 py-1 font-medium"
              >
                @Personas
              </button>
            </div>
          </div>
          <button onClick={onClose} style={{ color: "var(--text-muted)" }} className="px-2 text-sm hover:text-[var(--text-primary)]">
            ✕
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {error && <p className="mb-3 text-xs text-red-400">{error}</p>}

          {tab === "packs" ? (
            <div className="space-y-4">
              <form
                onSubmit={handleCreatePack}
                style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                className="space-y-2 rounded-2xl border p-3.5"
              >
                <p className="text-xs font-medium">New Knowledge Pack (Offline FTS5)</p>
                <input
                  value={packName}
                  onChange={(e) => setPackName(e.target.value)}
                  placeholder="Pack name (e.g. FastAPI Docs)"
                  style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)" }}
                  className="w-full rounded-lg border px-3 py-1.5 text-xs focus:outline-none"
                />
                <input
                  value={packDesc}
                  onChange={(e) => setPackDesc(e.target.value)}
                  placeholder="Optional description"
                  style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)" }}
                  className="w-full rounded-lg border px-3 py-1.5 text-xs focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={busy || !packName.trim()}
                  style={{ backgroundColor: "var(--accent)" }}
                  className="rounded-lg px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40"
                >
                  Create Pack
                </button>
              </form>

              <div className="space-y-2.5">
                {packs.length === 0 && (
                  <p className="text-center text-xs" style={{ color: "var(--text-muted)" }}>
                    No Knowledge Packs yet. Create one and upload PDFs or code files.
                  </p>
                )}
                {packs.map((p) => (
                  <div
                    key={p.id}
                    style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                    className="rounded-2xl border p-3.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <p className="text-sm font-medium">{p.name}</p>
                        {p.description && <p className="text-xs" style={{ color: "var(--text-muted)" }}>{p.description}</p>}
                        <p className="mt-1 text-[11px]" style={{ color: "var(--text-muted)" }}>{p.doc_count} document(s) indexed</p>
                      </div>
                      <button
                        onClick={() => handleDeletePack(p.id)}
                        className="text-xs text-red-400 hover:underline"
                        disabled={busy}
                      >
                        Delete
                      </button>
                    </div>
                    <label
                      style={{ borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
                      className="mt-2.5 inline-block cursor-pointer rounded-lg border px-2.5 py-1 text-xs hover:bg-[var(--bg-hover)]"
                    >
                      + Upload PDF / MD / Code
                      <input
                        type="file"
                        accept=".pdf,.md,.txt,.py,.js,.json,.csv"
                        className="hidden"
                        onChange={(e) => {
                          handleUpload(p.id, e.target.files?.[0]);
                          e.target.value = "";
                        }}
                      />
                    </label>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="space-y-4">
              <form
                onSubmit={handleCreatePersona}
                style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                className="space-y-2 rounded-2xl border p-3.5"
              >
                <p className="text-xs font-medium">Create Custom @Persona</p>
                <div className="flex gap-2">
                  <input
                    value={handle}
                    onChange={(e) => setHandle(e.target.value)}
                    placeholder="@handle"
                    style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)" }}
                    className="w-1/3 rounded-lg border px-3 py-1.5 font-mono text-xs focus:outline-none"
                  />
                  <input
                    value={pName}
                    onChange={(e) => setPName(e.target.value)}
                    placeholder="Display name"
                    style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)" }}
                    className="flex-1 rounded-lg border px-3 py-1.5 text-xs focus:outline-none"
                  />
                </div>
                <textarea
                  rows={3}
                  value={pPrompt}
                  onChange={(e) => setPPrompt(e.target.value)}
                  placeholder="System prompt instructions for this persona…"
                  style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)" }}
                  className="w-full resize-none rounded-lg border px-3 py-1.5 text-xs focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={busy || !handle.trim() || !pName.trim() || !pPrompt.trim()}
                  style={{ backgroundColor: "var(--accent)" }}
                  className="rounded-lg px-3 py-1.5 text-xs font-medium text-white disabled:opacity-40"
                >
                  Save Persona
                </button>
              </form>

              <div className="space-y-2">
                {personas.map((ps) => (
                  <div
                    key={ps.id}
                    style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
                    className="rounded-2xl border p-3"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-xs font-semibold" style={{ color: "var(--accent)" }}>{ps.handle}</span>
                        <span className="text-xs font-medium">{ps.name}</span>
                      </div>
                      {!ps.is_builtin && (
                        <button onClick={() => handleDeletePersona(ps.id)} className="text-xs text-red-400 hover:underline">
                          Delete
                        </button>
                      )}
                    </div>
                    <p className="mt-1 text-xs" style={{ color: "var(--text-muted)" }}>{ps.system_prompt}</p>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </aside>
    </>
  );
}
