import { useEffect, useRef, useState } from "react";
import { ACCEPT, isImage } from "../files.js";
import ModelSelect from "./ModelSelect.jsx";

export default function Composer({
  pending, onRemove, onAddFiles, onSend, onStop, streaming, disabled, focusKey,
  webMode, onWebMode, agentMode, onAgentMode, models, modelChoice, onModelChoice,
  centered = false, personas = [], knowledgePacks = [],
  selectedPersona = null, onSelectPersona, selectedPacks = [], onTogglePack,
  localFolder = "", onLocalFolderChange,
}) {
  const [text, setText] = useState("");
  const [mentionQuery, setMentionQuery] = useState(null);
  const [folderOpen, setFolderOpen] = useState(false);
  const [folderDraft, setFolderDraft] = useState(localFolder);
  const fileInput = useRef(null);
  const textareaRef = useRef(null);

  useEffect(() => {
    setFolderDraft(localFolder || "");
  }, [localFolder]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [text, focusKey]);

  function submit(e) {
    e?.preventDefault();
    const content = text.trim();
    if ((!content && pending.length === 0) || streaming || disabled) return;
    onSend(content);
    setText("");
  }

  function onPaste(e) {
    const files = Array.from(e.clipboardData?.files || []).filter((f) => ACCEPT.split(",").includes(f.type));
    if (files.length) {
      e.preventDefault();
      onAddFiles(files);
    }
  }

  const canSend = !disabled && (text.trim() || pending.length > 0);
  const qLower = (mentionQuery ?? "").toLowerCase();
  const matchingPersonas = mentionQuery === null ? [] : personas.filter((p) => p.handle.toLowerCase().includes(qLower) || p.name.toLowerCase().includes(qLower));
  const matchingPacks = mentionQuery === null ? [] : knowledgePacks.filter((k) => k.name.toLowerCase().includes(qLower));

  function handleTextChange(val) {
    setText(val);
    const m = val.match(/(?:^|\s)@([^\s@]*)$/);
    setMentionQuery(m ? m[1] : null);
  }

  function pickMention(kind, item) {
    setText((prev) => prev.replace(/(?:^|\s)@([^\s@]*)$/, (full) => (full.startsWith(" ") ? " " : "")));
    setMentionQuery(null);
    if (kind === "persona") onSelectPersona?.(item);
    else onTogglePack?.(item);
    textareaRef.current?.focus();
  }
  const pillSelect =
    "min-w-0 max-w-[9.5rem] rounded-lg border bg-transparent px-2 py-1 text-xs transition duration-150 focus:outline-none";

  const wrapperClass = centered
    ? "w-full"
    : "relative z-10 px-3 pb-4 pt-6 sm:px-4";

  const wrapperStyle = centered
    ? undefined
    : { background: "linear-gradient(to top, var(--bg-app) 76%, transparent)" };

  return (
    <form onSubmit={submit} className={wrapperClass} style={wrapperStyle}>
      <div className="mx-auto max-w-3xl">
        {mentionQuery !== null && (matchingPersonas.length > 0 || matchingPacks.length > 0) && (
          <div
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
            className="mb-2 max-h-56 overflow-y-auto rounded-2xl border p-2 shadow-xl"
          >
            {matchingPersonas.length > 0 && (
              <div className="mb-1.5">
                <p className="px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-muted)" }}>
                  Personas
                </p>
                {matchingPersonas.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => pickMention("persona", p)}
                    className="flex w-full items-center justify-between rounded-xl px-2.5 py-1.5 text-left text-xs hover:bg-[var(--bg-hover)]"
                  >
                    <span>
                      <span className="font-mono font-semibold" style={{ color: "var(--accent)" }}>{p.handle}</span>
                      <span className="ml-2">{p.name}</span>
                    </span>
                    <span className="truncate max-w-[14rem]" style={{ color: "var(--text-muted)" }}>{p.system_prompt}</span>
                  </button>
                ))}
              </div>
            )}
            {matchingPacks.length > 0 && (
              <div>
                <p className="px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider" style={{ color: "var(--text-muted)" }}>
                  Knowledge Packs
                </p>
                {matchingPacks.map((k) => (
                  <button
                    key={k.id}
                    type="button"
                    onClick={() => pickMention("pack", k)}
                    className="flex w-full items-center justify-between rounded-xl px-2.5 py-1.5 text-left text-xs hover:bg-[var(--bg-hover)]"
                  >
                    <span>📚 {k.name}</span>
                    <span style={{ color: "var(--text-muted)" }}>{k.doc_count} docs</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        <div
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-subtle)",
          }}
          className="rounded-[20px] border px-4 py-3 shadow-sm transition duration-150"
        >
          {(selectedPersona || selectedPacks.length > 0) && (
            <div className="mb-2 flex flex-wrap gap-1.5">
              {selectedPersona && (
                <span
                  style={{ borderColor: "var(--accent)", backgroundColor: "rgba(217, 119, 87, 0.14)", color: "var(--accent)" }}
                  className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-mono text-xs"
                >
                  {selectedPersona.handle}
                  <button type="button" onClick={() => onSelectPersona?.(null)} className="hover:opacity-75">×</button>
                </span>
              )}
              {selectedPacks.map((pk) => (
                <span
                  key={pk.id}
                  style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-hover)", color: "var(--text-primary)" }}
                  className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs"
                >
                  📚 {pk.name}
                  <button type="button" onClick={() => onTogglePack?.(pk)} className="hover:opacity-75">×</button>
                </span>
              ))}
            </div>
          )}
          {pending.length > 0 && (
            <div className="mb-2.5 flex flex-wrap gap-2">
              {pending.map((a, i) => (
                <div
                  key={i}
                  style={{ backgroundColor: "var(--bg-hover)", borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
                  className="relative flex items-center gap-2 rounded-xl border p-1.5 pr-7 text-xs"
                >
                  {isImage(a.type) ? (
                    <img src={a.data} alt={a.name} className="h-9 w-9 rounded-lg object-cover" />
                  ) : (
                    <span className="flex h-9 w-9 items-center justify-center rounded-lg text-base" style={{ backgroundColor: "var(--bg-app)" }}>
                      📄
                    </span>
                  )}
                  <span className="max-w-[10rem] truncate">{a.name}</span>
                  <button
                    type="button"
                    onClick={() => onRemove(i)}
                    className="absolute right-1.5 top-1.5 flex h-4 w-4 items-center justify-center rounded-full text-[11px] hover:bg-[var(--bg-hover)]"
                    style={{ color: "var(--text-muted)" }}
                    aria-label={`Remove ${a.name}`}
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          )}

          <textarea
            ref={textareaRef}
            key={focusKey}
            rows={centered ? 2 : 1}
            value={text}
            onChange={(e) => handleTextChange(e.target.value)}
            onPaste={onPaste}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
            }}
            placeholder="How can I help you today?"
            style={{ color: "var(--text-primary)" }}
            className="max-h-44 min-h-[38px] w-full resize-none bg-transparent text-[15px] leading-relaxed placeholder-[var(--text-muted)] focus:outline-none"
          />

          {folderOpen && (
            <div
              style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)" }}
              className="mt-2 flex items-center gap-2 rounded-xl border px-3 py-1.5"
            >
              <input
                type="text"
                value={folderDraft}
                onChange={(e) => setFolderDraft(e.target.value)}
                placeholder="Paste local folder path (e.g. C:\path\to\repo)"
                style={{ color: "var(--text-primary)" }}
                className="min-w-0 flex-1 bg-transparent font-mono text-xs placeholder-[var(--text-muted)] focus:outline-none"
              />
              <button
                type="button"
                onClick={() => { onLocalFolderChange?.(folderDraft.trim()); setFolderOpen(false); }}
                style={{ backgroundColor: "var(--accent)" }}
                className="rounded-lg px-2.5 py-1 text-xs font-medium text-white"
              >
                Link
              </button>
              {localFolder && (
                <button
                  type="button"
                  onClick={() => { setFolderDraft(""); onLocalFolderChange?.(""); setFolderOpen(false); }}
                  style={{ color: "var(--text-muted)" }}
                  className="rounded-lg px-2 py-1 text-xs hover:bg-[var(--bg-hover)]"
                >
                  Clear
                </button>
              )}
            </div>
          )}
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 pt-1">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => fileInput.current?.click()}
                style={{ color: "var(--text-muted)", borderColor: "var(--border-subtle)" }}
                className="flex h-8 w-8 items-center justify-center rounded-lg border text-base transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                title="Attach PDF, image, or code file"
              >
                +
              </button>
              <input
                ref={fileInput}
                type="file"
                accept={ACCEPT}
                multiple
                className="hidden"
                onChange={(e) => {
                  onAddFiles(Array.from(e.target.files || []));
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                onClick={() => setMentionQuery((q) => (q === null ? "" : null))}
                style={{ borderColor: "var(--border-subtle)", color: mentionQuery !== null ? "var(--accent)" : "var(--text-muted)" }}
                className="flex h-8 w-8 items-center justify-center rounded-lg border font-mono text-xs transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                title="Mention @Persona or Knowledge Pack"
              >
                @
              </button>
              <button
                type="button"
                onClick={() => onWebMode(webMode === "off" ? "auto" : webMode === "auto" ? "always" : "off")}
                style={{
                  borderColor: webMode === "always" ? "var(--accent)" : "var(--border-subtle)",
                  color: webMode === "always" ? "var(--accent)" : webMode === "off" ? "var(--text-muted)" : "var(--text-primary)",
                  backgroundColor: webMode === "always" ? "rgba(217, 119, 87, 0.12)" : "transparent",
                }}
                className="flex h-8 items-center gap-1 rounded-lg border px-2.5 text-xs transition duration-150 hover:bg-[var(--bg-hover)]"
                title="Web Search: Auto / Always On / Off"
              >
                <span>🌐</span>
                <span className="hidden sm:inline">{webMode === "always" ? "Web On" : webMode === "off" ? "Web Off" : "Web Auto"}</span>
              </button>
              <button
                type="button"
                onClick={() => setFolderOpen((v) => !v)}
                style={{
                  borderColor: localFolder ? "var(--accent)" : "var(--border-subtle)",
                  color: localFolder ? "var(--accent)" : "var(--text-muted)",
                  backgroundColor: localFolder ? "rgba(217, 119, 87, 0.12)" : "transparent",
                }}
                className="flex h-8 items-center gap-1 rounded-lg border px-2.5 text-xs transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                title={localFolder ? `Linked folder: ${localFolder}` : "Link local folder (HITL edits)"}
              >
                <span>📁</span>
                <span className="hidden sm:inline">{localFolder ? "Folder Linked" : "Folder"}</span>
              </button>
            </div>

            <div className="flex items-center gap-2">
              <select
                value={agentMode}
                onChange={(e) => onAgentMode(e.target.value)}
                style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
                className={pillSelect}
                title="Execution mode"
              >
                <option value="auto">Auto</option>
                <option value="research">🔬 Research</option>
                <option value="multi">Multi-Agent</option>
                <option value="hackathon">Hackathon</option>
                <option value="council">Council</option>
                <option value="project">Build Project</option>
                <option value="offline">Offline</option>
                <option value="single">Single</option>
              </select>

              <ModelSelect
                models={models}
                value={modelChoice}
                onChange={onModelChoice}
                className={pillSelect}
                style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
              />

              {streaming ? (
                <button
                  type="button"
                  onClick={onStop}
                  style={{ backgroundColor: "var(--accent)" }}
                  className="flex h-8 w-8 items-center justify-center rounded-full text-xs text-white transition duration-150 hover:opacity-90"
                  title="Stop generating"
                >
                  ■
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!canSend}
                  style={{ backgroundColor: "var(--accent)" }}
                  className="flex h-8 w-8 items-center justify-center rounded-full text-sm font-semibold text-white transition duration-150 hover:opacity-90 disabled:opacity-35"
                  title="Send (Enter)"
                >
                  ↑
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </form>
  );
}
