// Friendly, grouped model picker. Provider tags say what each model is for.
const GROUP_LABELS = {
  gemini: "Google Gemini",
  groq: "Groq · very fast",
  nvidia_nim: "NVIDIA",
  openrouter: "OpenRouter · free",
  cerebras: "Cerebras",
  ollama: "Local · Ollama (private, offline)",
};

const HINTS = {
  "nim-riva-translate-4b": "Translation",
  "nim-nemotron-3-ultra-550b": "Heavy reasoning, 550B",
  "nim-nemotron-3.5-super-vl-120b": "Vision + reasoning",
  "gemini-3.1-flash-lite": "Vision, fast",
  "groq-gpt-oss-120b": "General, fast",
  "groq-gpt-oss-20b": "Quick answers",
  "ollama-deepseek-r1-7b": "Step-by-step reasoning",
  "ollama-qwen2.5-coder-7b": "Coding",
  "ollama-gemma3-4b": "Vision, offline",
};

export default function ModelSelect({ models, value, onChange, className }) {
  const groups = {};
  for (const m of models) {
    const key = m.id.includes("riva") ? "nvidia_nim" : m.provider;
    (groups[key] ||= []).push(m);
  }

  return (
    <select className={className} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="auto">✨ Auto (Smart Mediator)</option>
      {Object.entries(groups).map(([key, list]) => (
        <optgroup key={key} label={GROUP_LABELS[key] || key}>
          {list.map((m) => (
            <option key={m.id} value={m.id} disabled={!m.available}>
              {m.name}
              {HINTS[m.id] ? ` — ${HINTS[m.id]}` : ""}
              {m.available ? "" : " (no key)"}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}
