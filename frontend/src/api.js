// Thin client for the FastAPI backend. Vite proxies /api to localhost:8000 in development.
const BASE = "/api";

async function request(path, { method = "GET", body, signal } = {}) {
  const res = await fetch(BASE + path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    signal,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data.detail;
    throw new Error(typeof detail === "string" ? detail : detail?.message || `Request failed (${res.status})`);
  }
  return data;
}

export const api = {
  health: () => request("/health"),
  models: () => request("/models"),
  telemetry: () => request("/telemetry"),
  refreshOllama: () => request("/ollama/refresh", { method: "POST" }),
  conversations: (q = "") => request(`/chats?q=${encodeURIComponent(q)}`),
  conversation: (id) => request(`/chats/${id}`),
  workspace: (id) => request(`/chats/${id}/workspace`),
  snapshots: (id) => request(`/chats/${id}/snapshots`),
  revertSnapshot: (id, sid) => request(`/chats/${id}/snapshots/${sid}/revert`, { method: "POST" }),
  runWorkspace: (id) => request(`/chats/${id}/run`, { method: "POST" }),
  stopWorkspace: (id) => request(`/chats/${id}/stop`, { method: "POST" }),
  runLogs: (id) => request(`/chats/${id}/run/logs`),
  knowledgePacks: () => request("/knowledge"),
  createKnowledgePack: (name, description = "") => request("/knowledge", { method: "POST", body: { name, description } }),
  deleteKnowledgePack: (id) => request(`/knowledge/${id}`, { method: "DELETE" }),
  uploadKnowledgeDoc: async (packId, file) => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch(`${BASE}/knowledge/${packId}/upload`, { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Upload failed (${res.status})`);
    return data;
  },
  personas: () => request("/personas"),
  createPersona: (payload) => request("/personas", { method: "POST", body: payload }),
  deletePersona: (id) => request(`/personas/${id}`, { method: "DELETE" }),
  linkLocalFolder: (id, folder_path) => request(`/chats/${id}/local-folder`, { method: "POST", body: { folder_path } }),
  approveLocalEdit: (editId) => request(`/local-edits/${editId}/approve`, { method: "POST" }),
  rejectLocalEdit: (editId) => request(`/local-edits/${editId}/reject`, { method: "POST" }),
  rename: (id, title) => request(`/chats/${id}`, { method: "PATCH", body: { title } }),
  remove: (id) => request(`/chats/${id}`, { method: "DELETE" }),
};

/**
 * Stream a chat turn over Server-Sent Events.
 * handlers: { route(data), token(data), done(data), error(data), failover(data) }
 */
export async function streamChat(payload, handlers, signal) {
  const res = await fetch(BASE + "/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let sep;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);

      let event = "message";
      let data = null;
      for (const line of frame.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data = JSON.parse(line.slice(6));
      }
      if (data !== null) handlers[event]?.(data);
    }
  }
}

// Save a message that was not stored by the stream (for example a reply that was stopped early).
export function appendMessage(cid, role, content, meta) {
  return request(`/conversations/${cid}/messages`, { method: "POST", body: { role, content, meta } });
}

export async function exportZip(projectName, files) {
  const res = await fetch(BASE + "/export-zip", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project_name: projectName || "project", files }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(typeof data.detail === "string" ? data.detail : `Export failed (${res.status})`);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${(projectName || "project").replace(/[^a-zA-Z0-9._-]+/g, "-") || "project"}.zip`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
