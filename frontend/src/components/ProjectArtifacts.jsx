import { useMemo } from "react";

/**
 * Parse `### File: relative/path/to/file.ext` headers followed by a fenced code block.
 * Deduplicates by path (keeping the latest block if a file is revised in the same message).
 */
export function parseProjectFiles(markdown) {
  if (!markdown) return [];
  const lines = markdown.split(/\r?\n/);
  const byPath = new Map();

  for (let i = 0; i < lines.length; i += 1) {
    const header = lines[i].match(/^###\s+File:\s*`?([^\r\n`]+?)`?\s*$/i);
    if (!header) continue;
    const path = header[1].trim();
    if (!path) continue;

    let j = i + 1;
    while (j < lines.length && lines[j].trim() === "" && j <= i + 2) j += 1;
    if (j >= lines.length) continue;

    const open = lines[j].match(/^(`{3,})([^\r\n]*)$/);
    if (!open) continue;
    const fence = open[1];
    const lang = open[2].trim().split(/\s+/)[0] || "";

    const body = [];
    let closed = false;
    let k = j + 1;
    for (; k < lines.length; k += 1) {
      if (lines[k].trim() === fence) {
        closed = true;
        break;
      }
      body.push(lines[k]);
    }
    if (!closed) continue;

    byPath.set(path, { path, language: lang, content: body.join("\n") });
    i = k;
  }

  return Array.from(byPath.values());
}

function findMatchingAsset(files, ref, ext) {
  const clean = ref.replace(/^\.\//, "").replace(/^\//, "");
  const base = clean.split("/").pop();
  return (
    files.find((f) => f.path === clean && f.path.toLowerCase().endsWith(ext)) ||
    files.find((f) => f.path.split("/").pop() === base && f.path.toLowerCase().endsWith(ext))
  );
}

/**
 * Build a self-contained HTML document for `<iframe sandbox="allow-scripts" srcDoc={...} />`,
 * inlining any local CSS and JS files present in the same project response.
 */
export function buildPreviewHtml(files) {
  const htmlFile =
    files.find((f) => f.path.toLowerCase() === "index.html") ||
    files.find((f) => /\.html?$/i.test(f.path));
  if (!htmlFile) return null;

  let html = htmlFile.content;
  const inlinedCss = new Set();
  const inlinedJs = new Set();

  html = html.replace(/<link\b[^>]*href=["']([^"']+)["'][^>]*>/gi, (tag, href) => {
    if (!/rel=["']stylesheet["']/i.test(tag) && !href.toLowerCase().endsWith(".css")) return tag;
    const match = findMatchingAsset(files, href, ".css");
    if (!match) return tag;
    inlinedCss.add(match.path);
    return `<style>\n/* ${match.path} */\n${match.content}\n</style>`;
  });

  html = html.replace(/<script\b[^>]*src=["']([^"']+)["'][^>]*>\s*<\/script>/gi, (tag, src) => {
    const match = findMatchingAsset(files, src, ".js");
    if (!match) return tag;
    inlinedJs.add(match.path);
    return `<script>\n// ${match.path}\n${match.content}\n</script>`;
  });

  const extraCss = files.filter((f) => /\.css$/i.test(f.path) && !inlinedCss.has(f.path));
  if (extraCss.length) {
    const block = extraCss.map((f) => `<style>\n/* ${f.path} */\n${f.content}\n</style>`).join("\n");
    html = /<\/head>/i.test(html) ? html.replace(/<\/head>/i, `${block}\n</head>`) : `${block}\n${html}`;
  }

  const extraJs = files.filter((f) => /\.js$/i.test(f.path) && !inlinedJs.has(f.path));
  if (extraJs.length) {
    const block = extraJs.map((f) => `<script>\n// ${f.path}\n${f.content}\n</script>`).join("\n");
    html = /<\/body>/i.test(html) ? html.replace(/<\/body>/i, `${block}\n</body>`) : `${html}\n${block}`;
  }

  return html;
}

export default function ProjectArtifacts({ content, project, steps, onOpenCanvas }) {
  const parsed = useMemo(() => parseProjectFiles(content), [content]);
  const files = project?.files?.length ? project.files : parsed;
  const previewHtml = useMemo(() => buildPreviewHtml(files), [files]);

  if (files.length === 0) return null;

  const projectName = project?.project_name || (files[0].path.includes("/") ? files[0].path.split("/")[0] : "project");
  const changedFiles = project?.changed_files || [];
  const verifyStep = steps?.find((s) => s.step_id === "project-verify" || s.step_id === "sandbox");
  const verifiedOk = verifyStep?.status === "done";
  const defaultTab = changedFiles.length > 0 ? "diff" : (previewHtml ? "preview" : "code");

  return (
    <button
      type="button"
      onClick={() => onOpenCanvas?.({ project_name: projectName, files, changed_files: changedFiles, verified: verifiedOk, initialTab: defaultTab })}
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-subtle)",
      }}
      className="my-3.5 flex w-full items-center justify-between gap-3 rounded-2xl border px-4 py-3 text-left transition duration-150 hover:bg-[var(--bg-hover)]"
    >
      <div className="flex min-w-0 items-center gap-3">
        <span
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-base"
          style={{ backgroundColor: "rgba(217, 119, 87, 0.14)", color: "var(--accent)" }}
        >
          ◫
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="truncate text-sm font-medium" style={{ color: "var(--text-primary)" }}>
              {projectName}
            </span>
            <span
              style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
              className="rounded-full border px-2 py-0.5 text-[11px]"
            >
              {files.length} {files.length === 1 ? "file" : "files"}
            </span>
            {changedFiles.length > 0 && (
              <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-400">
                {changedFiles.length} edited
              </span>
            )}
            {verifiedOk && (
              <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-400">
                ✓ Verified
              </span>
            )}
          </div>
          <p className="mt-0.5 truncate text-xs" style={{ color: "var(--text-muted)" }}>
            Click to open in Artifacts panel
          </p>
        </div>
      </div>

      <span className="shrink-0 text-xs font-medium" style={{ color: "var(--accent)" }}>
        Open →
      </span>
    </button>
  );
}
