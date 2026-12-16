import { lazy, Suspense, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { isImage } from "../files.js";
import AgentActivity from "./AgentActivity.jsx";
import LocalEditCards from "./LocalEditCard.jsx";
import ProjectArtifacts from "./ProjectArtifacts.jsx";
import SourcePills, { SourceStrip } from "./SourcePills.jsx";

const CodeHighlight = lazy(() => import("./CodeHighlight.jsx"));

function CodeBlock({ className, children }) {
  const [copied, setCopied] = useState(false);
  const raw = String(children);
  const isInline = !className && !raw.includes("\n");
  const code = raw.replace(/\n$/, "");
  const language = /language-(\w+)/.exec(className || "")?.[1];

  if (isInline) {
    return (
      <code
        style={{ backgroundColor: "var(--bg-hover)", color: "var(--text-primary)" }}
        className="rounded-md px-1.5 py-0.5 text-[0.87em]"
      >
        {children}
      </code>
    );
  }

  async function copy() {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div
      style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--code-bg)" }}
      className="my-3.5 overflow-hidden rounded-xl border"
    >
      <div
        style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
        className="flex items-center justify-between border-b px-3.5 py-1.5 text-xs"
      >
        <span className="font-mono">{language || "code"}</span>
        <button
          onClick={copy}
          className="rounded-md px-2 py-0.5 transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
        >
          {copied ? "✓ Copied" : "Copy"}
        </button>
      </div>
      <Suspense
        fallback={
          <pre className="m-0 overflow-x-auto p-4 text-[0.84rem]" style={{ color: "var(--text-primary)" }}>
            <code>{code}</code>
          </pre>
        }
      >
        <CodeHighlight language={language || "text"} code={code} />
      </Suspense>
    </div>
  );
}

function AttachmentChips({ attachments }) {
  if (!attachments?.length) return null;
  return (
    <div className="mb-2 flex flex-wrap justify-end gap-2">
      {attachments.map((a, i) =>
        isImage(a.type) && a.data ? (
          <img
            key={i}
            src={a.data}
            alt={a.name}
            style={{ borderColor: "var(--border-subtle)" }}
            className="max-h-40 rounded-2xl border"
          />
        ) : (
          <span
            key={i}
            style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
            className="rounded-full border px-3 py-1 text-xs"
          >
            📄 {a.name}
          </span>
        ),
      )}
    </div>
  );
}

function AssistantActions({ onCopy, onRegenerate, disabled }) {
  const [menu, setMenu] = useState(false);
  const [copied, setCopied] = useState(false);
  const ref = useRef(null);

  useEffect(() => {
    if (!menu) return;
    const close = (e) => {
      if (!ref.current?.contains(e.target)) setMenu(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [menu]);

  const btn = "rounded-lg px-2 py-1 text-xs transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-30";
  return (
    <div
      style={{ color: "var(--text-muted)" }}
      className="mt-2.5 flex items-center gap-1 opacity-100 transition duration-150 sm:opacity-0 sm:group-hover:opacity-100"
    >
      <button
        onClick={() => { onCopy(); setCopied(true); setTimeout(() => setCopied(false), 1400); }}
        className={btn}
        title="Copy response"
      >
        {copied ? "✓ Copied" : "⧉ Copy"}
      </button>
      <div className="relative" ref={ref}>
        <button onClick={() => setMenu((v) => !v)} disabled={disabled} className={btn} title="Regenerate">
          ↻ Regenerate ▾
        </button>
        {menu && (
          <div
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)", color: "var(--text-primary)" }}
            className="absolute left-0 top-full z-20 mt-1 w-52 overflow-hidden rounded-xl border py-1 shadow-xl"
          >
            <button className="block w-full px-3 py-2 text-left text-xs hover:bg-[var(--bg-hover)]" onClick={() => { setMenu(false); onRegenerate({}); }}>
              ↻ Regenerate
            </button>
            <button className="block w-full px-3 py-2 text-left text-xs hover:bg-[var(--bg-hover)]" onClick={() => { setMenu(false); onRegenerate({ auto: true }); }}>
              ✦ Retry with Auto
            </button>
            <button className="block w-full px-3 py-2 text-left text-xs hover:bg-[var(--bg-hover)]" onClick={() => { setMenu(false); onRegenerate({ escalate: true }); }}>
              🧠 Escalate to High Effort
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

function MediaBlock({ media }) {
  if (!media?.url) return null;
  return (
    <figure
      style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)" }}
      className="mb-3 overflow-hidden rounded-2xl border"
    >
      {media.type === "video" ? (
        <video src={media.url} controls playsInline loop className="block max-h-[28rem] w-full bg-black" />
      ) : (
        <img src={media.url} alt={media.prompt || "Generated image"} className="block max-h-[32rem] w-full object-contain" />
      )}
      <figcaption className="flex items-center justify-between gap-2 px-3.5 py-2 text-xs" style={{ color: "var(--text-muted)" }}>
        <span className="truncate">{media.model}</span>
        <a href={media.url} download className="shrink-0 rounded-lg px-2 py-1 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]">
          Download
        </a>
      </figcaption>
    </figure>
  );
}

function linkifyCitations(md, sources) {
  if (!md || !sources?.length) return md;
  // Replace inline [N] citations (not followed by '(') with markdown links to cite:N
  return md.replace(/\[(\d+)\](?!\()/g, (full, numStr) => {
    const n = Number(numStr);
    if (n >= 1 && n <= sources.length) return `[${numStr}](cite:${numStr})`;
    return full;
  });
}

export default function Message({ message, index, busy, onCopy, onRegenerate, onEdit, onOpenCanvas }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");

  if (message.role === "user") {
    if (editing) {
      return (
        <div className="flex justify-end">
          <div
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-subtle)" }}
            className="w-full max-w-[82%] rounded-2xl border p-3.5"
          >
            <textarea
              autoFocus
              rows={3}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              style={{ color: "var(--text-primary)" }}
              className="w-full resize-none bg-transparent text-sm focus:outline-none"
            />
            <div className="mt-2 flex justify-end gap-2 text-xs">
              <button
                onClick={() => setEditing(false)}
                className="rounded-lg px-3 py-1.5 hover:bg-[var(--bg-hover)]"
                style={{ color: "var(--text-muted)" }}
              >
                Cancel
              </button>
              <button
                disabled={!draft.trim()}
                onClick={() => { setEditing(false); onEdit(index, draft.trim()); }}
                style={{ backgroundColor: "var(--accent)" }}
                className="rounded-lg px-3 py-1.5 font-medium text-white disabled:opacity-40"
              >
                Save & re-run
              </button>
            </div>
          </div>
        </div>
      );
    }
    return (
      <div className="group flex flex-col items-end">
        <AttachmentChips attachments={message.attachments} />
        <div
          style={{ backgroundColor: "var(--bg-user-bubble)", color: "var(--text-primary)" }}
          className="max-w-[82%] whitespace-pre-wrap rounded-2xl px-4 py-2.5 text-[15px] leading-relaxed"
        >
          {message.content}
        </div>
        <button
          onClick={() => { setDraft(message.content); setEditing(true); }}
          disabled={busy}
          style={{ color: "var(--text-muted)" }}
          className="mt-1 rounded-md px-2 py-0.5 text-xs opacity-100 transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-30 sm:opacity-0 sm:group-hover:opacity-100"
          title="Edit and re-run"
        >
          ✎ Edit
        </button>
      </div>
    );
  }

  const sources = message.meta?.sources || [];
  const isResearch = Boolean(message.meta?.is_research || sources[0]?.index != null);
  const renderedMd = linkifyCitations(message.content, sources);

  return (
    <div className="group w-full">
      <AgentActivity steps={message.meta?.steps} meta={message.meta} streaming={message.streaming} />
      {isResearch && <SourceStrip sources={sources} />}
      <MediaBlock media={message.meta?.media} />
      {message.content ? (
        <>
          <ProjectArtifacts
            content={message.content}
            project={message.meta?.project}
            steps={message.meta?.steps}
            onOpenCanvas={onOpenCanvas}
          />
          <LocalEditCards edits={message.meta?.proposed_edits} />
          <div className="prose max-w-none text-[15px] leading-[1.65] prose-pre:p-0 prose-code:before:content-none prose-code:after:content-none">
            <ReactMarkdown
              remarkPlugins={[remarkGfm]}
              components={{
                code: CodeBlock,
                a({ href, children, ...props }) {
                  if (href?.startsWith("cite:")) {
                    const idx = Number(href.slice(5));
                    const src = sources[idx - 1];
                    if (src) {
                      const url = src.url || src.href || "#";
                      return (
                        <sup className="mx-0.5">
                          <a
                            href={url}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={src.title || url}
                            style={{ backgroundColor: "rgba(217, 119, 87, 0.16)", color: "var(--accent)" }}
                            className="inline-flex h-4 min-w-[1rem] items-center justify-center rounded px-1 font-mono text-[10px] font-semibold no-underline hover:underline"
                          >
                            {idx}
                          </a>
                        </sup>
                      );
                    }
                  }
                  return (
                    <a href={href} target="_blank" rel="noopener noreferrer" {...props}>
                      {children}
                    </a>
                  );
                },
              }}
            >
              {renderedMd}
            </ReactMarkdown>
          </div>
        </>
      ) : (
        message.streaming && (
          <p className="text-sm" style={{ color: "var(--text-muted)" }}>
            Thinking…
          </p>
        )
      )}
      <SourcePills sources={message.meta?.sources} />
      {!message.streaming && message.content && (
        <AssistantActions onCopy={() => onCopy(message.content)} onRegenerate={(opts) => onRegenerate(index, opts)} disabled={busy} />
      )}
    </div>
  );
}
