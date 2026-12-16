import { useCallback, useEffect, useRef, useState } from "react";
import { api, appendMessage, streamChat } from "./api.js";
import { toAttachments } from "./files.js";
import CanvasPanel from "./components/CanvasPanel.jsx";
import Composer from "./components/Composer.jsx";
import HealthDrawer from "./components/HealthDrawer.jsx";
import LibraryDrawer from "./components/LibraryDrawer.jsx";
import Message from "./components/Message.jsx";
import Sidebar from "./components/Sidebar.jsx";
import Toast from "./components/Toast.jsx";
import Welcome from "./components/Welcome.jsx";

const EFFORT_OPTIONS = [
  { value: "auto", label: "Effort: Auto" },
  { value: "low", label: "Quick (low)" },
  { value: "medium", label: "Balanced (medium)" },
  { value: "high", label: "Deep (high)" },
];

export default function App() {
  const [models, setModels] = useState([]);
  const [health, setHealth] = useState(null);
  const [conversations, setConversations] = useState([]);
  const [query, setQuery] = useState("");
  const [activeId, setActiveId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [modelChoice, setModelChoice] = useState("auto");
  const [agentMode, setAgentMode] = useState("auto");
  const [webMode, setWebMode] = useState("auto");
  const [effortChoice, setEffortChoice] = useState("auto");
  const [sidebarOpen, setSidebarOpen] = useState(() => window.innerWidth >= 768);
  const [theme, setTheme] = useState(() => localStorage.getItem("theme") || "dark");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState("");
  const [pending, setPending] = useState([]);
  const [dragging, setDragging] = useState(false);
  const [toast, setToast] = useState("");
  const [activeProject, setActiveProject] = useState(null);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [personas, setPersonas] = useState([]);
  const [knowledgePacks, setKnowledgePacks] = useState([]);
  const [selectedPersona, setSelectedPersona] = useState(null);
  const [selectedPacks, setSelectedPacks] = useState([]);
  const [localFolder, setLocalFolder] = useState("");
  const abortRef = useRef(null);
  const bottomRef = useRef(null);
  const dragDepth = useRef(0);

  // ----- loading

  const loadSidebar = useCallback(async (q = "") => {
    try {
      setConversations(await api.conversations(q));
    } catch (e) {
      setError(e.message);
    }
  }, []);

  const loadHealth = useCallback(async () => {
    try {
      setHealth(await api.health());
    } catch {
      setHealth(null);
    }
  }, []);

  useEffect(() => {
    api.models().then(setModels).catch(() => setError("Backend is not reachable."));
    api.personas().then(setPersonas).catch(() => {});
    api.knowledgePacks().then(setKnowledgePacks).catch(() => {});
    loadHealth();
    loadSidebar("");
  }, [loadHealth, loadSidebar]);

  useEffect(() => {
    const t = setTimeout(() => loadSidebar(query), 250);
    return () => clearTimeout(t);
  }, [query, loadSidebar]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, streaming]);

  useEffect(() => {
    document.documentElement.classList.toggle("light", theme === "light");
    localStorage.setItem("theme", theme);
  }, [theme]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 1600);
    return () => clearTimeout(t);
  }, [toast]);

  // ----- keyboard shortcuts and drag-and-drop

  const newChat = useCallback(() => {
    if (abortRef.current) return;
    setActiveId(null);
    setMessages([]);
    setPending([]);
    setActiveProject(null);
    setLocalFolder("");
    setError("");
  }, []);

  useEffect(() => {
    function onKey(e) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        newChat();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [newChat]);

  useEffect(() => {
    const hasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes("Files");
    const enter = (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth.current += 1;
      setDragging(true);
    };
    const leave = (e) => {
      if (!hasFiles(e)) return;
      dragDepth.current = Math.max(0, dragDepth.current - 1);
      if (dragDepth.current === 0) setDragging(false);
    };
    const over = (e) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const drop = async (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth.current = 0;
      setDragging(false);
      await addFiles(Array.from(e.dataTransfer.files));
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
    // addFiles only uses setState, so it is safe to capture once
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function addFiles(files) {
    const { attachments, error: err } = await toAttachments(files);
    if (attachments.length) setPending((prev) => [...prev, ...attachments]);
    setError(err);
  }

  // ----- conversation actions

  async function selectConversation(id) {
    if (abortRef.current) return;
    setError("");
    setActiveProject(null);
    try {
      const conv = await api.conversation(id);
      setActiveId(id);
      setLocalFolder(conv.local_folder_path || "");
      setMessages(conv.messages.map((m) => ({ role: m.role, content: m.content, meta: m.meta })));
      setPending([]);
      try {
        const ws = await api.workspace(id);
        if (ws?.files?.length) {
          const lastProj = [...conv.messages].reverse().find((m) => m.meta?.project)?.meta?.project;
          setActiveProject({ project_name: lastProj?.project_name || "workspace", files: ws.files, initialTab: "code" });
        }
      } catch {
        /* no workspace for this chat */
      }
      if (!sidebarOpen || window.innerWidth < 768) setSidebarOpen(window.innerWidth >= 768);
    } catch (e) {
      setError(e.message);
    }
  }

  async function renameChat(id, title) {
    try {
      await api.rename(id, title);
      loadSidebar(query);
    } catch (e) {
      setError(e.message);
    }
  }

  async function deleteChat(id) {
    if (!window.confirm("Delete this conversation? This cannot be undone.")) return;
    try {
      await api.remove(id);
      if (id === activeId) newChat();
      loadSidebar(query);
    } catch (e) {
      setError(e.message);
    }
  }

  function copyText(text) {
    navigator.clipboard.writeText(text).then(() => setToast("Copied to clipboard"));
  }

  // ----- sending, editing, regenerating, stopping

  // Runs one chat turn. `base` is the display history before this turn, `user` is the user message to send.
  // `keep` (edit / regenerate) truncates the stored conversation to that many messages first.
  async function runTurn({ base, user, keep = null, model, effort }) {
    setError("");
    const placeholder = { role: "assistant", content: "", meta: null, streaming: true };
    setMessages([...base, user, placeholder]);
    setStreaming(true);

    const controller = new AbortController();
    abortRef.current = controller;
    const acc = { cid: activeId, content: "", meta: null, steps: [], proposed_edits: [] };

    const patchLast = (fn) =>
      setMessages((prev) => {
        const next = [...prev];
        next[next.length - 1] = { ...next[next.length - 1], ...fn(next[next.length - 1]) };
        return next;
      });

    const payload = {
      messages: [...base, user].map(({ role, content }) => ({ role, content })),
      model: model || null,
      effort: effort || null,
      conversation_id: acc.cid,
      attachments: (user.attachments || []).map(({ name, data }) => ({ name, data })),
      has_attachment: (user.attachments || []).length > 0,
      keep_messages: keep,
      agent_mode: agentMode,
      web_mode: webMode,
      persona_id: selectedPersona?.id || null,
      knowledge_pack_ids: selectedPacks.map((p) => p.id),
      local_folder_path: localFolder || null,
    };

    try {
      await streamChat(
        payload,
        {
          route: (data) => {
            if (data.conversation_id) {
              acc.cid = data.conversation_id;
              if (data.conversation_id !== activeId) setActiveId(data.conversation_id);
            }
            acc.meta = { ...(acc.meta || {}), ...data };
            patchLast((last) => ({ meta: { ...(last.meta || {}), ...data } }));
          },
          step: (data) => {
            // Update a step in place (keeps timeline order), or append it the first time it appears.
            const exists = acc.steps.some((s) => s.step_id === data.step_id);
            acc.steps = exists
              ? acc.steps.map((s) => (s.step_id === data.step_id ? data : s))
              : [...acc.steps, data];
            patchLast((last) => ({ meta: { ...(last.meta || {}), steps: acc.steps } }));
          },
          media: (data) => {
            acc.meta = { ...(acc.meta || {}), media: data };
            patchLast((last) => ({ meta: { ...(last.meta || {}), media: data } }));
          },
          proposed_edit: (data) => {
            acc.proposed_edits = [...acc.proposed_edits, data];
            patchLast((last) => ({ meta: { ...(last.meta || {}), proposed_edits: acc.proposed_edits } }));
          },
          token: ({ text: delta }) => {
            acc.content += delta;
            patchLast((last) => ({ content: last.content + delta }));
          },
          done: (data) => {
            acc.meta = {
              ...acc.meta,
              latency_ms: data.latency_ms,
              ttft_ms: data.ttft_ms,
              attempts: data.attempts,
              chars: data.chars,
              sources: data.sources || [],
              is_research: Boolean(data.is_research),
              project: data.project || acc.meta?.project,
              proposed_edits: data.proposed_edits || acc.proposed_edits || [],
            };
            patchLast((last) => ({ streaming: false, meta: { ...last.meta, ...acc.meta } }));
          },
          error: (data) => {
            setError(data.message || "Request failed");
          },
        },
        controller.signal,
      );
    } catch (e) {
      if (e.name === "AbortError") {
        // Keep what was streamed so far and save it, so the conversation stays in sync.
        if (acc.content && acc.cid) {
          await appendMessage(acc.cid, "assistant", acc.content, { ...acc.meta, stopped: true }).catch(() => {});
          patchLast(() => ({ streaming: false, meta: { ...acc.meta, stopped: true } }));
        }
      } else {
        setError(e.message);
      }
    } finally {
      // Sync with the stored conversation if the reply never arrived (for example, every model failed).
      if (!acc.content && acc.cid) {
        try {
          const conv = await api.conversation(acc.cid);
          setMessages(conv.messages.map((m) => ({ role: m.role, content: m.content, meta: m.meta })));
        } catch {
          setMessages((prev) => prev.filter((m) => !m.streaming));
        }
      } else {
        patchLast(() => ({ streaming: false }));
      }
      setStreaming(false);
      abortRef.current = null;
      loadSidebar(query);
      loadHealth();
    }
  }

  const currentModel = () => (modelChoice === "auto" ? null : modelChoice);
  const currentEffort = () => (effortChoice === "auto" ? null : effortChoice);

  function sendText(text) {
    if (abortRef.current) return;
    const attachments = pending;
    if (!text && attachments.length === 0) return;
    setPending([]);
    const user = { role: "user", content: text || "(attachment)", attachments };
    runTurn({ base: messages, user, model: currentModel(), effort: currentEffort() });
  }

  function editMessage(index, newText) {
    if (abortRef.current) return;
    const original = messages[index];
    const user = { role: "user", content: newText, attachments: original.attachments };
    runTurn({ base: messages.slice(0, index), user, keep: index, model: currentModel(), effort: currentEffort() });
  }

  function regenerate(assistantIndex, opts = {}) {
    if (abortRef.current) return;
    const u = assistantIndex - 1;
    const user = messages[u];
    if (!user || user.role !== "user") return;
    const model = opts.auto ? null : currentModel();
    const effort = opts.escalate ? "high" : currentEffort();
    runTurn({ base: messages.slice(0, u), user, keep: u, model, effort });
  }

  function stop() {
    abortRef.current?.abort();
  }

  // ----- render

  const available = health?.models_available ?? 0;
  const showWelcome = messages.length === 0;
  const activeTitle = conversations.find((c) => c.id === activeId)?.title || "New chat";

  const composerProps = {
    pending,
    onRemove: (i) => setPending((prev) => prev.filter((_, j) => j !== i)),
    onAddFiles: addFiles,
    onSend: sendText,
    onStop: stop,
    webMode,
    onWebMode: setWebMode,
    agentMode,
    onAgentMode: setAgentMode,
    models,
    modelChoice,
    onModelChoice: setModelChoice,
    streaming,
    disabled: models.length === 0,
    personas,
    knowledgePacks,
    selectedPersona,
    onSelectPersona: setSelectedPersona,
    selectedPacks,
    onTogglePack: (pk) =>
      setSelectedPacks((prev) => (prev.some((x) => x.id === pk.id) ? prev.filter((x) => x.id !== pk.id) : [...prev, pk])),
    localFolder,
    onLocalFolderChange: async (folderPath) => {
      setLocalFolder(folderPath);
      if (activeId) {
        try {
          const res = await api.linkLocalFolder(activeId, folderPath);
          setLocalFolder(res.local_folder_path || "");
        } catch (e) {
          setError(e.message);
        }
      }
    },
  };

  return (
    <div className="flex h-[100dvh] overflow-hidden" style={{ backgroundColor: "var(--bg-app)", color: "var(--text-primary)" }}>
      <Sidebar
        open={sidebarOpen}
        conversations={conversations}
        activeId={activeId}
        query={query}
        onQuery={setQuery}
        onSelect={selectConversation}
        onNew={() => { newChat(); if (window.innerWidth < 768) setSidebarOpen(false); }}
        onRename={renameChat}
        onDelete={deleteChat}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
        onClose={() => setSidebarOpen(false)}
        availableModels={available}
        onOpenHealth={() => setDrawerOpen(true)}
        onOpenLibrary={() => setLibraryOpen(true)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <header
          style={{ borderColor: "var(--border-subtle)" }}
          className="flex items-center justify-between gap-2 px-4 py-2.5"
        >
          <div className="flex min-w-0 items-center gap-2.5">
            {!sidebarOpen && (
              <button
                onClick={() => setSidebarOpen(true)}
                style={{ color: "var(--text-muted)" }}
                className="rounded-lg p-1.5 text-sm transition hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                title="Open sidebar"
              >
                ◧
              </button>
            )}
            <span className="truncate text-sm font-medium" style={{ color: "var(--text-muted)" }}>
              {showWelcome ? "my_own_ai" : activeTitle}
            </span>
          </div>

          <div className="flex items-center gap-2">
            <select
              style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
              className="rounded-lg border bg-transparent px-2.5 py-1 text-xs focus:outline-none"
              value={effortChoice}
              onChange={(e) => setEffortChoice(e.target.value)}
              title="Reasoning effort"
            >
              {EFFORT_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          </div>
        </header>

        {showWelcome ? (
          <Welcome onPick={(prompt) => sendText(prompt)}>
            <Composer {...composerProps} centered />
            {error && <p className="mt-3 text-center text-xs text-amber-400">{error}</p>}
          </Welcome>
        ) : (
          <>
            <main className="flex-1 overflow-y-auto px-4 pt-4 pb-2">
              <div className="mx-auto flex max-w-3xl flex-col gap-6">
                {messages.map((m, i) => (
                  <Message
                    key={i}
                    message={m}
                    index={i}
                    busy={streaming}
                    onCopy={copyText}
                    onRegenerate={regenerate}
                    onEdit={editMessage}
                    onOpenCanvas={setActiveProject}
                  />
                ))}
                {error && <p className="text-xs text-amber-400">{error}</p>}
                <div ref={bottomRef} />
              </div>
            </main>
            <Composer {...composerProps} />
          </>
        )}
      </div>

      <CanvasPanel
        project={activeProject}
        conversationId={activeId}
        onUpdateProject={setActiveProject}
        onFixError={(prompt) => sendText(prompt)}
        onClose={() => setActiveProject(null)}
      />

      {dragging && (
        <div
          style={{ backgroundColor: "rgba(31, 30, 27, 0.82)", borderColor: "var(--accent)" }}
          className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center border-2 border-dashed"
        >
          <p className="font-serif-display text-xl" style={{ color: "var(--text-primary)" }}>
            Drop a PDF, image, or code file to attach
          </p>
        </div>
      )}

      <Toast message={toast} />
      <HealthDrawer open={drawerOpen} onClose={() => { setDrawerOpen(false); loadHealth(); }} />
      <LibraryDrawer
        open={libraryOpen}
        onClose={() => setLibraryOpen(false)}
        onChanged={(pk, ps) => { setKnowledgePacks(pk); setPersonas(ps); }}
      />
    </div>
  );
}
