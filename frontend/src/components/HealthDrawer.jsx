import { useEffect, useState } from "react";
import { api } from "../api.js";

const STATUS_STYLE = {
  Active: "bg-emerald-500",
  "Rate-Limited": "bg-amber-400",
  Offline: "bg-red-500",
  "Not configured": "bg-zinc-600",
};

export default function HealthDrawer({ open, onClose }) {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setBusy(true);
    setError("");
    try {
      setData(await api.telemetry());
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function refreshOllama() {
    setBusy(true);
    try {
      await api.refreshOllama();
      await load();
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  }

  useEffect(() => {
    if (open) load();
  }, [open]);

  return (
    <>
      <div
        onClick={onClose}
        className={`fixed inset-0 z-40 bg-black/50 transition-opacity ${open ? "opacity-100" : "pointer-events-none opacity-0"}`}
      />
      <aside
        className={`fixed right-0 top-0 z-50 flex h-full w-[28rem] max-w-full flex-col border-l border-zinc-800 bg-zinc-950 shadow-xl transition-transform ${
          open ? "translate-x-0" : "translate-x-full"
        }`}
      >
        <div className="flex items-center justify-between border-b border-zinc-800 px-5 py-4">
          <h2 className="font-semibold">Provider health</h2>
          <div className="flex gap-2">
            <button onClick={load} disabled={busy} className="rounded-lg border border-zinc-700 px-3 py-1 text-sm hover:bg-zinc-800 disabled:opacity-50">
              Refresh
            </button>
            <button onClick={refreshOllama} disabled={busy} className="rounded-lg border border-zinc-700 px-3 py-1 text-sm hover:bg-zinc-800 disabled:opacity-50">
              Refresh Ollama
            </button>
            <button onClick={onClose} className="px-2 text-zinc-400 hover:text-zinc-100">✕</button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
          {data && (
            <>
              <ul className="space-y-2">
                {data.providers.map((p) => (
                  <li key={p.name} className="flex items-start gap-3 rounded-lg border border-zinc-800 px-3 py-2">
                    <span className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${STATUS_STYLE[p.status] || "bg-zinc-600"}`} />
                    <div className="min-w-0 flex-1">
                      <div className="flex justify-between text-sm">
                        <span className="font-medium">{p.name}</span>
                        <span className="text-zinc-400">{p.status}</span>
                      </div>
                      <p className="truncate text-xs text-zinc-500">{p.detail}</p>
                    </div>
                  </li>
                ))}
              </ul>

              <h3 className="mb-2 mt-6 text-xs font-semibold uppercase tracking-wide text-zinc-500">Models</h3>
              <table className="w-full text-left text-xs">
                <thead className="text-zinc-500">
                  <tr>
                    <th className="py-1 font-normal">Model</th>
                    <th className="font-normal">Req</th>
                    <th className="font-normal">OK</th>
                    <th className="font-normal">429</th>
                    <th className="font-normal">Avg</th>
                  </tr>
                </thead>
                <tbody>
                  {data.models
                    .filter((m) => m.available)
                    .map((m) => (
                      <tr key={m.id} className="border-t border-zinc-900">
                        <td className="py-1.5 pr-2 text-zinc-300">{m.name}</td>
                        <td>{m.requests}</td>
                        <td>{m.ok}</td>
                        <td>{m.rate_limited}</td>
                        <td>{m.avg_latency_ms != null ? `${(m.avg_latency_ms / 1000).toFixed(1)}s` : "–"}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </>
          )}
        </div>
      </aside>
    </>
  );
}
