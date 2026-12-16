export const STARTER_PILLS = [
  {
    icon: "🌐",
    label: "Build a web app",
    prompt: "Build a clean, interactive Pomodoro timer web app using HTML, CSS, and JavaScript. Output each file with ### File: headers.",
  },
  {
    icon: "🐛",
    label: "Debug Python code",
    prompt: "Find the bug in this Python and explain the fix:\n\ndef average(nums):\n    return sum(nums) / len(nums) + 1",
  },
  {
    icon: "📄",
    label: "Analyze a PDF",
    prompt: "How can I attach a PDF document here, and how will you break down requirements, edge cases, and architecture?",
  },
  {
    icon: "🧠",
    label: "Explain an algorithm",
    prompt: "Explain Dijkstra's shortest-path algorithm step by step with time complexity and a runnable Python example.",
  },
];

function timeGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

export default function Welcome({ onPick, children }) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center px-4 pb-10">
      <div className="mb-7 flex items-center gap-3 text-center">
        <span
          className="flex h-8 w-8 items-center justify-center rounded-full text-sm font-semibold text-white shadow-sm"
          style={{ backgroundColor: "var(--accent)" }}
        >
          ✦
        </span>
        <h1 className="font-serif-display text-3xl font-normal tracking-tight sm:text-4xl" style={{ color: "var(--text-primary)" }}>
          {timeGreeting()}, Lakshmi
        </h1>
      </div>

      <div className="w-full max-w-3xl">{children}</div>

      <div className="mt-5 flex max-w-2xl flex-wrap items-center justify-center gap-2">
        {STARTER_PILLS.map((pill) => (
          <button
            key={pill.label}
            onClick={() => onPick(pill.prompt)}
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-subtle)",
              color: "var(--text-muted)",
            }}
            className="flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-xs font-medium transition duration-150 hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <span>{pill.icon}</span>
            <span>{pill.label}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
