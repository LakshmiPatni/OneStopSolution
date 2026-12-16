import { useEffect, useRef, useState } from "react";
import { ACCEPT, isImage } from "../files.js";
import ModelSelect from "./ModelSelect.jsx";

export default function Composer({
  pending, onRemove, onAddFiles, onSend, onStop, streaming, disabled, focusKey,
  webMode, onWebMode, agentMode, onAgentMode, models, modelChoice, onModelChoice,
  centered = false,
}) {
  const [text, setText] = useState("");
  const fileInput = useRef(null);
  const textareaRef = useRef(null);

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
        <div
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-subtle)",
          }}
          className="rounded-[20px] border px-4 py-3 shadow-sm transition duration-150"
        >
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
            onChange={(e) => setText(e.target.value)}
            onPaste={onPaste}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) submit(e);
            }}
            placeholder="How can I help you today?"
            style={{ color: "var(--text-primary)" }}
            className="max-h-44 min-h-[38px] w-full resize-none bg-transparent text-[15px] leading-relaxed placeholder-[var(--text-muted)] focus:outline-none"
          />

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
