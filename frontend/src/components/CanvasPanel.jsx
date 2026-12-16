import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { exportZip } from "../api.js";
import { buildPreviewHtml } from "./ProjectArtifacts.jsx";

const CodeHighlight = lazy(() => import("./CodeHighlight.jsx"));

function guessLang(path, explicit) {
  if (explicit) return explicit;
  const ext = path.split(".").pop()?.toLowerCase();
  return { js: "javascript", jsx: "jsx", ts: "typescript", tsx: "tsx", py: "python", css: "css", html: "html", json: "json", md: "markdown" }[ext] || "text";
}

function computeLineDiff(before = "", after = "") {
  const a = before.split(/\r?\n/);
  const b = after.split(/\r?\n/);
  const m = a.length;
  const n = b.length;
  // Standard LCS DP for clean line-by-line diff
  const dp = Array.from({ length: m + 1 }, () => new Array(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const out = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      out.push({ type: "ctx", text: a[i] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ type: "del", text: a[i] });
      i += 1;
    } else {
      out.push({ type: "add", text: b[j] });
      j += 1;
    }
  }
  while (i < m) out.push({ type: "del", text: a[i++] });
  while (j < n) out.push({ type: "add", text: b[j++] });
  return out;
}

export default function CanvasPanel({ project, onClose }) {
  const [files, setFiles] = useState(project?.files || []);
  const changedFiles = project?.changed_files || [];
  const projectName = project?.project_name || "project";
  const previewHtml = useMemo(() => buildPreviewHtml(files), [files]);

  const [tab, setTab] = useState(
    project?.initialTab === "diff" && changedFiles.length > 0
      ? "diff"
      : project?.initialTab === "preview" && previewHtml
        ? "preview"
        : "code",
  );
  const [selectedPath, setSelectedPath] = useState(files[0]?.path || null);
  const [editingCode, setEditingCode] = useState(false);
  const [copied, setCopied] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [downloadErr, setDownloadErr] = useState("");

  useEffect(() => {
    const nextFiles = project?.files || [];
    const nextChanged = project?.changed_files || [];
    setFiles(nextFiles);
    const hasHtml = Boolean(buildPreviewHtml(nextFiles));
    if (project?.initialTab === "diff" && nextChanged.length > 0) setTab("diff");
    else if (project?.initialTab === "preview" && hasHtml) setTab("preview");
    else setTab("code");
    setSelectedPath(nextFiles[0]?.path || null);
    setEditingCode(false);
  }, [project]);

  if (!project || files.length === 0) return null;

  const activeFile = files.find((f) => f.path === selectedPath) || files[0];

  function updateActiveContent(nextContent) {
    setFiles((prev) => prev.map((f) => (f.path === activeFile.path ? { ...f, content: nextContent } : f)));
  }

  async function copyFile() {
    await navigator.clipboard.writeText(activeFile.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  async function handleDownload() {
    setDownloading(true);
    setDownloadErr("");
    try {
      await exportZip(projectName, files.map(({ path, content }) => ({ path, content })));
    } catch (e) {
      setDownloadErr(e.message || "Download failed");
    } finally {
      setDownloading(false);
    }
  }

  return (
    <aside
      style={{ backgroundColor: "var(--bg-app)", borderColor: "var(--border-subtle)" }}
      className="fixed inset-0 z-40 flex h-[100dvh] w-full flex-col border-l transition-all duration-200 md:static md:z-auto md:w-[50%]"
    >
      <div
        style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
        className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-2.5"
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-sm font-medium" style={{ color: "var(--text-primary)" }}>
            {projectName}
          </span>
          {project.verified && (
            <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-400">
              ✓ Verified
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          {(previewHtml || changedFiles.length > 0) && (
            <div
              style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-app)" }}
              className="flex rounded-lg border p-0.5 text-xs"
            >
              {previewHtml && (
                <button
                  onClick={() => setTab("preview")}
                  style={{
                    backgroundColor: tab === "preview" ? "var(--bg-surface)" : "transparent",
                    color: tab === "preview" ? "var(--text-primary)" : "var(--text-muted)",
                  }}
                  className="rounded-md px-2.5 py-1 font-medium transition"
                >
                  Preview
                </button>
              )}
              <button
                onClick={() => setTab("code")}
                style={{
                  backgroundColor: tab === "code" ? "var(--bg-surface)" : "transparent",
                  color: tab === "code" ? "var(--text-primary)" : "var(--text-muted)",
                }}
                className="rounded-md px-2.5 py-1 font-medium transition"
              >
                Code
              </button>
              {changedFiles.length > 0 && (
                <button
                  onClick={() => setTab("diff")}
                  style={{
                    backgroundColor: tab === "diff" ? "var(--bg-surface)" : "transparent",
                    color: tab === "diff" ? "var(--accent)" : "var(--text-muted)",
                  }}
                  className="rounded-md px-2.5 py-1 font-medium transition"
                >
                  Diff
                </button>
              )}
            </div>
          )}
          <button
            onClick={copyFile}
            style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
            className="rounded-lg border px-2.5 py-1 text-xs transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            {copied ? "✓ Copied" : "Copy"}
          </button>
          <button
            onClick={handleDownload}
            disabled={downloading}
            style={{ backgroundColor: "var(--accent)" }}
            className="rounded-lg px-2.5 py-1 text-xs font-medium text-white transition hover:opacity-90 disabled:opacity-50"
          >
            {downloading ? "Zipping…" : "Download .zip"}
          </button>
          <button
            onClick={onClose}
            style={{ color: "var(--text-muted)" }}
            className="rounded-lg px-2 py-1 text-sm transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            title="Close panel"
          >
            ✕
          </button>
        </div>
      </div>

      {downloadErr && (
        <div className="border-b border-red-900/40 bg-red-950/30 px-4 py-1.5 text-xs text-red-300">{downloadErr}</div>
      )}

      {tab === "diff" && changedFiles.length > 0 ? (
        <div className="min-h-0 flex-1 space-y-4 overflow-auto p-4" style={{ backgroundColor: "var(--code-bg)" }}>
          {changedFiles.map((cf) => {
            const rows = computeLineDiff(cf.before, cf.after);
            return (
              <div
                key={cf.path}
                style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)" }}
                className="overflow-hidden rounded-xl border"
              >
                <div
                  style={{ borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
                  className="border-b px-3.5 py-2 font-mono text-xs font-medium"
                >
                  {cf.path}
                </div>
                <pre className="m-0 overflow-x-auto py-2 font-mono text-[12px] leading-relaxed">
                  {rows.map((r, idx) => (
                    <div
                      key={idx}
                      className={
                        r.type === "add"
                          ? "bg-emerald-500/15 px-3.5 text-emerald-300"
                          : r.type === "del"
                            ? "bg-red-500/15 px-3.5 text-red-300"
                            : "px-3.5 text-[var(--text-muted)]"
                      }
                    >
                      <span className="mr-2 select-none opacity-70">
                        {r.type === "add" ? "+" : r.type === "del" ? "-" : " "}
                      </span>
                      {r.text}
                    </div>
                  ))}
                </pre>
              </div>
            );
          })}
        </div>
      ) : tab === "preview" && previewHtml ? (
        <iframe
          sandbox="allow-scripts"
          srcDoc={previewHtml}
          title="Artifacts Live Preview"
          className="w-full flex-1 bg-white"
        />
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">
          <div
            style={{ backgroundColor: "var(--bg-sidebar)", borderColor: "var(--border-subtle)" }}
            className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-1.5"
          >
            <div className="flex flex-wrap gap-1">
              {files.map((f) => {
                const active = f.path === activeFile.path;
                return (
                  <button
                    key={f.path}
                    onClick={() => setSelectedPath(f.path)}
                    style={{
                      backgroundColor: active ? "var(--bg-surface)" : "transparent",
                      color: active ? "var(--text-primary)" : "var(--text-muted)",
                    }}
                    className="rounded-md px-2.5 py-1 font-mono text-xs transition hover:text-[var(--text-primary)]"
                  >
                    {f.path}
                  </button>
                );
              })}
            </div>
            <button
              onClick={() => setEditingCode((v) => !v)}
              style={{ borderColor: "var(--border-subtle)", color: editingCode ? "var(--accent)" : "var(--text-muted)" }}
              className="rounded-md border px-2 py-0.5 text-[11px] transition hover:bg-[var(--bg-hover)]"
            >
              {editingCode ? "Done editing" : "Edit"}
            </button>
          </div>

          <div className="min-h-0 flex-1 overflow-auto" style={{ backgroundColor: "var(--code-bg)" }}>
            {editingCode ? (
              <textarea
                value={activeFile.content}
                onChange={(e) => updateActiveContent(e.target.value)}
                spellCheck={false}
                style={{ color: "var(--text-primary)" }}
                className="h-full w-full resize-none bg-transparent p-4 font-mono text-[13px] leading-relaxed focus:outline-none"
              />
            ) : (
              <Suspense
                fallback={
                  <pre className="m-0 p-4 text-[13px]" style={{ color: "var(--text-primary)" }}>
                    <code>{activeFile.content}</code>
                  </pre>
                }
              >
                <CodeHighlight language={guessLang(activeFile.path, activeFile.language)} code={activeFile.content} />
              </Suspense>
            )}
          </div>
        </div>
      )}
    </aside>
  );
}
