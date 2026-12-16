"""Agent helpers: live web search (free, via DuckDuckGo), the current-events detector, the Architect
blueprint stage, and the Critic verification pass."""
import asyncio
import json
import re
import time
from pathlib import Path

from ddgs import DDGS

from app import db, tools
from app.providers import call_model, classify_error, filter_ready, run_with_failover
from app.registry import ModelSpec

CURRENT_EVENT_PATTERNS = [
    r"\btoday\b", r"\blatest\b", r"\bnews\b", r"\bcurrent(ly)?\b", r"\bthis (week|month|year)\b",
    r"\bright now\b", r"\bweather\b", r"\bstock price\b", r"\bprice of\b", r"\bwho (won|is the)\b",
    r"\b20(2[5-9]|3\d)\b", r"\brecent(ly)?\b", r"\bexchange rate\b",
]


def needs_web(task: str) -> bool:
    """Auto-detect questions about current events or facts that change over time."""
    lowered = task.lower()
    return any(re.search(p, lowered) for p in CURRENT_EVENT_PATTERNS)


SEARCH_BACKENDS = ["google", "brave", "yandex", "auto"]  # tried in order; DuckDuckGo's endpoint is unreliable


def web_search(query: str, max_results: int = 4) -> list[dict]:
    """Top web results through ddgs (free, no API key). Returns [] if every backend fails."""
    for backend in SEARCH_BACKENDS:
        try:
            raw = list(DDGS(timeout=10).text(query, max_results=max_results, backend=backend))
        except Exception:
            continue
        results = [
            {"title": r.get("title", "")[:150], "href": r.get("href", ""), "body": r.get("body", "")[:400]}
            for r in raw
            if str(r.get("href", "")).startswith(("http://", "https://"))
        ]
        if results:
            return results[:max_results]
    return []


def grounding_block(sources: list[dict]) -> str:
    lines = [f"[{i}] {s['title']} ({s['href']})\n{s['body']}" for i, s in enumerate(sources, 1)]
    return (
        "Web search results for this question. Use them, cite them as [1], [2] and so on, "
        "and say when the sources do not settle the answer:\n\n" + "\n\n".join(lines)
    )


ARCHITECT_INSTRUCTIONS = (
    "You are the Architect in a two-agent team. Write a concise, structured technical blueprint for the "
    "user's request: the key requirements, the design or step-by-step plan, important edge cases, and the "
    "checks the final answer must pass. Do not write the final answer or the full code. Keep it under 300 words."
)


PROJECT_PLAN_INSTRUCTIONS = (
    "You are the Principal Architect in a multi-agent engineering team. Output a strict JSON Engineering Spec & Project Contract for the user's request. "
    "You MUST include ALL of these fields before `files`:\n"
    "1. `project_name`: kebab-case-name\n"
    "2. `stack`: concise stack description\n"
    "3. `technical_strategy`: string explaining why the chosen library/algorithm/architecture is the right real-world choice and what naive approach to avoid\n"
    "4. `state_machine`: object with `states` (list of explicit states e.g. ['CALIBRATING','PLAYING','LOCKED','RESULTS']), `transitions` (list of allowed transitions), and `listener_gates` (mapping each state to which input/sensor/keyboard listeners are active ONLY in that state)\n"
    "5. `failure_modes_to_prevent`: list of 4-6 concrete domain-specific bugs the Executor MUST prevent (e.g., sensor jitter/dwell-time, camera/API permission fallback, clean timer/listener reset on restart, race conditions)\n"
    "6. `ux_standards`: list of specific interactive feedback elements required (e.g., live progress/dwell indicators, non-blocking inline error banners, responsive layout, rich realistic data >= 10 items)\n"
    "7. `api_contract`: exact HTTP routes, methods, and JSON request/response shapes (or 'static-frontend' if none)\n"
    "8. `files`: 2-{max_files} relative file paths with `purpose` and `action` ('create' or 'update'). "
    "IMPORTANT: NEVER include third-party vendor `.min.js` or `.min.css` files in `files` — use official CDN `<script>`/`<link>` tags or native browser APIs (`PointerEvent`, `KeyboardEvent`, `getUserMedia` + Canvas).\n"
    "{extra_rules}"
    "Reply with ONLY valid JSON and nothing else:\n"
    '{{"project_name": "kebab-case-name", "stack": "...", "technical_strategy": "...", '
    '"state_machine": {{"states": ["..."], "transitions": ["..."], "listener_gates": {{"STATE": ["..."]}}}}, '
    '"failure_modes_to_prevent": ["..."], "ux_standards": ["..."], '
    '"api_contract": {{...}}, "files": [{{"path": "relative/path.ext", "purpose": "...", "action": "create"}}]}}'
)

PROJECT_FILE_INSTRUCTIONS = (
    "You are generating ONE complete, production-craft file of a multi-file project.\n"
    "Project: {project_name} ({stack})\n"
    "Technical Strategy:\n{technical_strategy}\n\n"
    "State Machine & Listener Gates:\n{state_machine}\n\n"
    "Failure Modes You MUST Prevent:\n{failure_modes_to_prevent}\n\n"
    "UX Standards Required:\n{ux_standards}\n\n"
    "Project Contract (API routes & JSON shapes):\n{api_contract}\n\n"
    "All planned files:\n{manifest}\n\n"
    "Already generated interfaces:\n{prior_interfaces}\n\n"
    "{existing_block}"
    "Target file to write NOW: {path}\n"
    "Purpose: {purpose}\n\n"
    "Product Craft Rubric (STRICT — zero toy shortcuts):\n"
    "- NEVER use `window.alert()`, `window.confirm()`, or `window.prompt()` — always use clean non-blocking inline toast/banner UI.\n"
    "- NEVER attach unguarded global event/sensor/webcam/keyboard listeners — ALWAYS gate every handler by explicit app state (`if (state !== 'PLAYING') return;`) and cleanly reset timers/RAF/streams on state change & restart.\n"
    "- NEVER ship barebones 3-item mock data or raw Arial/dashed-box styling — enforce modern CSS variables (`--bg`, `--surface`, `--text`, `--accent`), clean typography, smooth micro-interactions, >= 10 rich realistic items where applicable, and real loading/empty/error/fallback states.\n"
    "- Output ONLY the complete, runnable contents of `{path}` inside a single fenced code block (no extra prose, no placeholders, no `...` or `// rest of code`).\n"
    "- Ensure all routes, JSON keys, imports, CSS links, script src paths, and DOM IDs match the Project Contract and prior interfaces."
)


EDIT_FOLLOWUP_INSTRUCTIONS = (
    "You are editing an existing project workspace. Do NOT rewrite entire files when a targeted edit works.\n"
    "Repo Map:\n{repo_map}\n\n"
    "Relevant File Contents:\n{relevant_files}\n\n"
    "User Request:\n{user_request}\n\n"
    "Rules:\n"
    "- For existing files, output ONLY compact SEARCH/REPLACE blocks using this exact format:\n"
    "### Edit: relative/path/to/file.ext\n"
    "<<<<<<< SEARCH\n"
    "exact existing lines\n"
    "=======\n"
    "replacement lines\n"
    ">>>>>>> REPLACE\n"
    "- Only use `### File: relative/path/to/file.ext` followed by a fenced code block if creating a brand-new file.\n"
    "- Keep explanations minimal."
)


def pick_relevant_files(user_text: str, existing_files: list[dict], limit: int = 2) -> list[dict]:
    """Select the 1-2 most relevant workspace files for a follow-up edit."""
    lower = (user_text or "").lower()
    scored: list[tuple[int, dict]] = []
    for f in existing_files:
        p = f["path"].lower()
        base = p.rsplit("/", 1)[-1]
        s = 0
        if p in lower or base in lower:
            s += 10
        if any(k in lower for k in ("css", "style", "color", "theme", "dark")) and p.endswith(".css"):
            s += 5
        if any(k in lower for k in ("html", "ui", "button", "page", "form")) and p.endswith(".html"):
            s += 5
        if any(k in lower for k in ("api", "route", "endpoint", "logic", "bug", "fix", "python")) and p.endswith(".py") and "test_" not in p:
            s += 5
        if "test" in lower and "test_" in p:
            s += 5
        if p.endswith(".py") and "test_" not in p:
            s += 1
        scored.append((s, f))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [f for _, f in scored[:limit]]


def is_core_file(path: str) -> bool:
    """Core backend logic AND HTML templates run sequentially first so JS/CSS/tests see exact routes and DOM IDs."""
    p = path.lower()
    if p.endswith((".css", ".md", ".txt", ".json", ".js")) or "test_" in p or p.startswith((".env", "tests/", "static/js/")):
        return False
    return p.endswith((".py", ".html", ".htm"))


async def generate_one_project_file(
    executors: list[ModelSpec],
    history: list[dict],
    file_prompt: str,
    fpath: str,
    rotate_idx: int = 0,
) -> tuple[ModelSpec, str, list[dict]]:
    """Generate one file, rotating across fast ready cloud providers and respecting MODEL_COOLDOWNS."""
    ready = filter_ready(executors) or executors
    fast_pref = {
        "groq-gpt-oss-120b": 0,
        "groq-qwen3.8-27b": 1,
        "gemini-3.5-flash-lite": 2,
        "nim-qwen4-35b-a3b": 3,
        "nim-minimax-m3.1-flash": 4,
    }
    fast_cloud = sorted(
        [m for m in ready if m.provider != "ollama" and m.speed != "slow" and m.id in fast_pref],
        key=lambda m: fast_pref[m.id],
    )
    rest = [m for m in ready if m not in fast_cloud]
    if fast_cloud:
        shift = rotate_idx % len(fast_cloud)
        ready = fast_cloud[shift:] + fast_cloud[:shift] + rest
    file_msgs = [*text_only(history), {"role": "user", "content": file_prompt}]
    return await run_with_failover(ready, file_msgs, "medium")


def summarize_file_interface(path: str, code: str) -> str:
    """Extract a compact interface summary (defs, classes, routes, DOM ids) for subsequent files."""
    sigs = []
    for line in code.splitlines():
        s = line.strip()
        if s.startswith(("def ", "async def ", "class ", "@app.", "@router.", "export ", "function ")):
            sigs.append(s[:100])
    ids = re.findall(r'id=["\']([a-zA-Z0-9_-]+)["\']', code)
    parts = []
    if sigs:
        parts.append("symbols: " + "; ".join(sigs[:10]))
    if ids:
        parts.append("DOM ids: " + ", ".join(dict.fromkeys(ids[:12])))
    return f"- {path}: " + (" | ".join(parts) if parts else f"{len(code)} chars")


async def project_plan(
    candidates: list[ModelSpec],
    history: list[dict],
    existing_files: list[dict] | None = None,
    hackathon: bool = False,
) -> tuple[ModelSpec, dict, list[dict]]:
    """Ask the Architect for a strict-JSON Engineering Spec & Project Contract."""
    # Route 3a. Architect to strongest reasoning models first.
    pref = {
        "step-5-preview": 0,
        "kimi-k3.1-pro": 1,
        "glm-5.3-flash": 2,
        "groq-gpt-oss-120b": 3,
        "nim-minimax-m3.1-flash": 4,
        "gemini-3.5-flash-lite": 5,
        "nim-qwen4-35b-a3b": 6,
        "nim-nemotron-3.5-super-vl-120b": 7,
    }
    ordered = sorted(candidates, key=lambda m: pref.get(m.id, 9))
    max_files = 12 if hackathon else 7
    extra_rules = ""
    if hackathon:
        extra_rules += (
            "HACKATHON MODE: Plan a complete, deployable full-stack or web app in dependency order "
            "(core deterministic logic -> backend/API -> frontend UI -> unit tests in tests/test_core.py using stdlib unittest -> .env.example). "
        )
    if existing_files:
        existing_list = ", ".join(f["path"] for f in existing_files[:25])
        extra_rules += (
            f"EXISTING WORKSPACE FILES: [{existing_list}]. "
            "Only include files in `files` that must be CREATED or UPDATED for this follow-up request. "
        )

    history = text_only(history)
    sys_prompt = PROJECT_PLAN_INSTRUCTIONS.format(max_files=max_files, extra_rules=extra_rules)
    messages = [*history[:-1], {"role": "user", "content": f"{sys_prompt}\n\nRequest:\n{_text_of(history[-1])}"}]
    spec, raw, attempts = await run_with_failover(ordered, messages, "medium")
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise ValueError("Architect did not return JSON project contract")
    data = json.loads(match.group(0))
    files = [
        {
            "path": str(f["path"]).strip(),
            "purpose": str(f.get("purpose", "")).strip(),
            "action": str(f.get("action", "create")).strip(),
        }
        for f in (data.get("files") or [])[:max_files]
        if isinstance(f, dict) and str(f.get("path", "")).strip()
    ]
    if not files:
        raise ValueError("Architect returned an empty file list")
    project_name = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(data.get("project_name", "project")).strip()).strip(".-") or "project"
    failure_modes = data.get("failure_modes_to_prevent") or data.get("edge_cases") or []
    return spec, {
        "project_name": project_name,
        "stack": str(data.get("stack", "web")).strip(),
        "technical_strategy": str(data.get("technical_strategy", "")).strip(),
        "state_machine": data.get("state_machine") or {},
        "failure_modes_to_prevent": failure_modes,
        "ux_standards": data.get("ux_standards") or [],
        "api_contract": data.get("api_contract", "none"),
        "edge_cases": failure_modes,
        "files": files,
    }, attempts


SEMANTIC_AUDIT_PROMPT = (
    "You are an Adversarial Senior Staff Engineer auditing a newly generated multi-file project.\n"
    "Hunt aggressively for REAL logic, state-machine, UX, and cross-file contract bugs:\n"
    "1. State-machine bugs: global keyboard/mouse/webcam/sensor listeners firing on hidden or inactive screens, broken restart/reset lifecycles, leaked timers/RAF loops.\n"
    "2. Real-world UX/domain flaws: missing input smoothing/debounce/dwell-time, `window.alert()`/`prompt()`, unhandled camera/API permission errors, < 10 items when rich content is expected.\n"
    "3. Cross-file contract mismatches: wrong DOM IDs between HTML and JS, mismatched API routes or JSON keys between frontend and backend.\n\n"
    "User Request:\n{user_request}\n\n"
    "Architect State Machine & Failure Modes:\n{spec_summary}\n\n"
    "Generated Workspace Files:\n{files_block}\n\n"
    "Reply with ONLY valid JSON and nothing else:\n"
    '{{"verdict": "pass | needs_fix", "critical_bugs": [{{"file": "relative/path.ext", "issue": "concise bug description", "fix_instruction": "exact fix to apply"}}]}}'
)


async def semantic_audit_project(
    candidates: list[ModelSpec],
    user_request: str,
    plan: dict,
    files: list[dict],
    executor_model_id: str | None = None,
) -> tuple[ModelSpec | None, dict, list[dict]]:
    """Run an adversarial cross-model audit on the generated workspace."""
    ready = filter_ready(candidates) or candidates
    # Prefer a DIFFERENT strong model than the Executor that wrote the files.
    other = [m for m in ready if m.id != executor_model_id]
    ordered = other or ready
    pref = {
        "groq-gpt-oss-120b": 0,
        "groq-qwen3.8-27b": 1,
        "gemini-3.5-flash-lite": 2,
        "nim-qwen4-35b-a3b": 3,
        "nim-minimax-m3.1-flash": 4,
    }
    ordered = sorted(ordered, key=lambda m: pref.get(m.id, 9))

    spec_summary = json.dumps(
        {
            "state_machine": plan.get("state_machine", {}),
            "failure_modes_to_prevent": plan.get("failure_modes_to_prevent", []),
        },
        ensure_ascii=False,
    )[:2500]

    code_files = [f for f in files if f["path"].lower().endswith((".py", ".js", ".ts", ".html", ".css"))]
    chunks: list[str] = []
    budget = 16000
    for f in code_files:
        snippet = f"### {f['path']}\n```{f.get('language', '')}\n{f['content'][:5500]}\n```"
        if len("\n\n".join(chunks)) + len(snippet) > budget:
            break
        chunks.append(snippet)

    prompt = SEMANTIC_AUDIT_PROMPT.format(
        user_request=user_request[:1000],
        spec_summary=spec_summary,
        files_block="\n\n".join(chunks),
    )
    try:
        spec, raw, atts = await run_with_failover(ordered, [{"role": "user", "content": prompt}], "medium")
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return spec, {"verdict": "pass", "critical_bugs": []}, atts
        parsed = json.loads(m.group(0))
        bugs = [
            b for b in (parsed.get("critical_bugs") or [])
            if isinstance(b, dict) and b.get("file") and b.get("issue")
        ]
        verdict = "needs_fix" if (parsed.get("verdict") == "needs_fix" and bugs) else "pass"
        return spec, {"verdict": verdict, "critical_bugs": bugs[:6]}, atts
    except Exception:
        return None, {"verdict": "pass", "critical_bugs": []}, []


async def architect_blueprint(candidates: list[ModelSpec], history: list[dict]) -> tuple[ModelSpec, str, list[dict]]:
    """Stage 1: planner model produces a blueprint for the executor. The Architect is text-only."""
    history = text_only(history)
    messages = [*history[:-1], {"role": "user", "content": f"{ARCHITECT_INSTRUCTIONS}\n\nRequest:\n{_text_of(history[-1])}"}]
    return await run_with_failover(candidates, messages, "high")


def text_only(history: list[dict]) -> list[dict]:
    """Drop image parts from the last user message, for text-only agents such as the Architect."""
    last = history[-1]
    if isinstance(last["content"], list):
        text = " ".join(p.get("text", "") for p in last["content"] if p.get("type") == "text").strip()
        return [*history[:-1], {"role": "user", "content": text or "(the attached image)"}]
    return history


def append_to_last_user(history: list[dict], note: str) -> list[dict]:
    """Return history with `note` added to the last user message (text or multimodal content)."""
    last = history[-1]
    content = last["content"]
    if isinstance(content, list):
        content = [*content, {"type": "text", "text": note}]
    else:
        content = content + note
    return [*history[:-1], {"role": "user", "content": content}]


CODE_NOTE = (
    "\n\nCoding guidance: give complete, runnable code (not fragments). Handle edge cases and invalid input. "
    "Use ```python blocks only for valid, runnable Python (use ```text for pseudocode or signatures). "
    "This app DOES support downloadable .zip project folders and live HTML/CSS/JS previews—NEVER say you cannot generate a downloadable .zip file. "
    "Whenever the user asks for a project, multi-file app, or downloadable folder/zip, output every file using a consistent header right before its fenced code block: "
    "`### File: relative/path/to/file.ext` followed immediately by a standard fenced code block. "
    "Name the libraries and versions you assume. End with one short line that says how you checked the code."
)

PDF_ANALYSIS_NOTE = (
    "\n\nDocument analysis guidance: break down the attached PDF clearly and efficiently for the user:\n"
    "1. **Overview & Goal** (what is being asked, timeline/constraints, deliverables).\n"
    "2. **Core Requirements Breakdown** (grouped logically with concise bullets or a Markdown table).\n"
    "3. **Critical Edge Cases & Traps** (highlight tricky logic, concurrency, or scoring rules).\n"
    "4. **Recommended Architecture & Next Steps** (concrete, actionable plan tailored to the user's prompt).\n"
    "Cite `[Page N]` where relevant, stay concrete, and avoid generic filler."
)

REVISE_INSTRUCTIONS = (
    "A reviewer checked your answer and found this problem: {issues}. Rewrite the COMPLETE corrected answer. "
    "Fix only what the reviewer named, keep everything else. Output only the corrected answer, with no preface."
)


def blueprint_note(blueprint: str) -> str:
    return f"\n\nA technical blueprint from the Architect agent. Follow it closely:\n{blueprint}"


CRITIC_INSTRUCTIONS = (
    "You are a strict reviewer. Check the answer below for logic errors, wrong math, and syntax errors in any code. "
    'Reply with JSON only: {"verdict": "pass" or "fail", "issues": "one short sentence, or empty if none"}.'
)


async def critic_check(critic: ModelSpec, question: str, answer: str) -> dict:
    """Fast verification pass. Returns {'verdict': 'pass'|'fail'|'unknown', 'issues': str}."""
    prompt = f"{CRITIC_INSTRUCTIONS}\n\nQuestion:\n{question[:1500]}\n\nAnswer:\n{answer[:16000]}"
    raw = await call_model(critic, [{"role": "user", "content": prompt}], "medium")  # low truncated the verdict
    # Accept the verdict field even when the model wraps it in extra text.
    verdict = re.search(r'"verdict"\s*:\s*"(pass|fail)"', raw, re.I)
    issues = re.search(r'"issues"\s*:\s*"((?:[^"\\]|\\.)*)"', raw, re.S)
    if not verdict:
        return {"verdict": "unknown", "issues": ""}
    return {"verdict": verdict.group(1).lower(), "issues": (issues.group(1) if issues else "")[:300]}


def _text_of(message: dict) -> str:
    content = message["content"]
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if p.get("type") == "text")
    return content


TOOL_LOOP_IDS = ["groq-gpt-oss-120b", "groq-qwen3.8-27b", "openrouter-gemma-4-31b-free"]
MAX_TOOL_ITERATIONS = 5

TOOL_LOOP_INSTRUCTIONS = (
    "You are a ReAct coding and research agent with access to 5 tools:\n"
    "1. web_search(query: str) -> top 5 web results {title, url, snippet}\n"
    "2. read_url(url: str) -> cleaned webpage text (max 6000 chars)\n"
    "3. run_python(code: str) -> runs Python in a UTF-8 sandbox (8s timeout) and returns {ok, status, output, reason}\n"
    "4. workspace_write(path: str, content: str) -> writes a relative file in the chat workspace\n"
    "5. workspace_read(path: str) -> reads a relative file from the chat workspace\n\n"
    "At each step, reply with ONLY valid JSON in one of these two formats (no markdown fences around the JSON):\n"
    'Tool call: {"action": "tool", "tool": "<name>", "args": {...}, "thought": "<short 1-sentence reason>"}\n'
    'Final answer: {"action": "final", "answer": "<complete markdown answer for the user>"}\n\n'
    "Use tools to verify facts, read docs, and run Python code before giving your final answer."
)


def _parse_tool_json(raw: str) -> dict | None:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S).strip()
    match = re.search(r"\{.*\}", cleaned, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _summarize_args(tool_name: str, args: dict) -> str:
    if tool_name == "web_search":
        return str(args.get("query", ""))[:80]
    if tool_name == "read_url":
        return str(args.get("url", ""))[:80]
    if tool_name == "run_python":
        first = str(args.get("code", "")).strip().splitlines()[:1]
        return (first[0] if first else "python snippet")[:80]
    return str(args.get("path", ""))[:80]


async def _exec_tool(tool_name: str, args: dict, workspace_dir: Path) -> dict:
    if tool_name == "web_search":
        return await asyncio.to_thread(tools.tool_web_search, str(args.get("query", "")))
    if tool_name == "read_url":
        return await asyncio.to_thread(tools.tool_read_url, str(args.get("url", "")))
    if tool_name == "run_python":
        return await asyncio.to_thread(tools.tool_run_python, str(args.get("code", "")))
    if tool_name == "workspace_write":
        return await asyncio.to_thread(
            tools.tool_workspace_write, workspace_dir, str(args.get("path", "")), str(args.get("content", ""))
        )
    if tool_name == "workspace_read":
        return await asyncio.to_thread(tools.tool_workspace_read, workspace_dir, str(args.get("path", "")))
    return {"ok": False, "error": f"Unknown tool: {tool_name}"}


async def tool_loop(candidates: list[ModelSpec], history: list[dict], workspace_dir: Path):
    """Async generator for the ReAct tool loop (up to 5 iterations).

    Yields:
      ("step", step_id, status, title, detail, model_used, duration_ms)
      ("result", spec, answer, sources, attempts)
    """
    base_msgs = text_only(history)
    messages = [
        *base_msgs[:-1],
        {"role": "user", "content": f"{TOOL_LOOP_INSTRUCTIONS}\n\nUser request:\n{_text_of(base_msgs[-1])}"},
    ]
    sources_by_url: dict[str, dict] = {}
    attempts: list[dict] = []
    used_spec: ModelSpec | None = None
    final_answer: str | None = None

    for it in range(MAX_TOOL_ITERATIONS):
        spec, raw, step_atts = await run_with_failover(candidates, messages, "medium")
        used_spec = spec
        attempts.extend(step_atts)

        parsed = _parse_tool_json(raw)
        if not parsed or parsed.get("action") == "final":
            final_answer = str(parsed.get("answer", "")).strip() if parsed and parsed.get("action") == "final" else raw.strip()
            break

        if parsed.get("action") != "tool" or not parsed.get("tool"):
            final_answer = raw.strip()
            break

        tname = str(parsed["tool"]).strip()
        args = parsed.get("args") if isinstance(parsed.get("args"), dict) else {}
        summary = _summarize_args(tname, args)
        step_id = f"tool-{it}"
        yield ("step", step_id, "running", f"2.{it + 1} Tool: {tname}", summary, spec.name, None)

        tstart = time.monotonic()
        result = await _exec_tool(tname, args, workspace_dir)
        tms = round((time.monotonic() - tstart) * 1000)

        if tname == "web_search" and result.get("ok"):
            for r in result.get("results", []):
                u = r.get("url", "")
                if u and u not in sources_by_url:
                    sources_by_url[u] = {"title": r.get("title", u), "url": u, "href": u}
        elif tname == "read_url" and result.get("ok"):
            u = result.get("url", "")
            if u and u not in sources_by_url:
                sources_by_url[u] = {"title": u, "url": u, "href": u}

        ok = bool(result.get("ok"))
        status = "done" if ok else "warn"
        detail = f"{summary} ({'ok' if ok else result.get('error') or result.get('reason') or 'failed'})"
        yield ("step", step_id, status, f"2.{it + 1} Tool: {tname}", detail, spec.name, tms)

        messages.append({"role": "assistant", "content": raw})
        obs = json.dumps(result, ensure_ascii=False)[:6500]
        messages.append({"role": "user", "content": f"Tool `{tname}` observation:\n{obs}\n\nContinue with the next tool call or final JSON answer."})

    if final_answer is None:
        messages.append({"role": "user", "content": "Tool budget reached. Now provide the final markdown answer for the user (plain markdown, no JSON wrapper)."})
        spec, final_answer, step_atts = await run_with_failover(candidates, messages, "medium")
        used_spec = spec
        attempts.extend(step_atts)

    yield ("result", used_spec, final_answer, list(sources_by_url.values()), attempts)


COUNCIL_IDS = ["groq-gpt-oss-120b", "nim-qwen4-35b-a3b", "gemini-3.5-flash-lite"]
SYNTHESIZER_IDS = ["nim-qwen4-35b-a3b", "gemini-3.5-flash-lite", "groq-gpt-oss-120b", "nim-nemotron-3-ultra-550b"]

SYNTHESIZER_INSTRUCTIONS = (
    "You are the Council Synthesizer. Multiple AI models independently answered the user's prompt below. "
    "Compare their drafts, catch any edge-case bugs or race conditions where they disagreed, "
    "and merge the cleanest, most complete architecture and runnable code into ONE unified response."
)


async def _call_council_draft(spec: ModelSpec, messages: list[dict], effort: str) -> dict:
    started = time.monotonic()
    try:
        text = await call_model(spec, messages, effort)
        ms = round((time.monotonic() - started) * 1000)
        db.record_usage(spec.id, "ok", ms)
        return {"model_id": spec.id, "model_name": spec.name, "status": "ok", "latency_ms": ms, "text": text}
    except Exception as exc:
        ms = round((time.monotonic() - started) * 1000)
        status = classify_error(exc)
        db.record_usage(spec.id, status, None, str(exc))
        return {
            "model_id": spec.id,
            "model_name": spec.name,
            "status": status,
            "latency_ms": ms,
            "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            "text": "",
        }


async def council_synthesize(
    council_specs: list[ModelSpec],
    synth_specs: list[ModelSpec],
    history: list[dict],
    effort: str,
) -> tuple[ModelSpec, str, list[dict], list[dict]]:
    """Run cross-provider council models in parallel via asyncio.gather, then synthesize surviving drafts."""
    ready_council = filter_ready(council_specs) or council_specs
    ready_synth = filter_ready(synth_specs) or synth_specs
    drafts = await asyncio.gather(*[_call_council_draft(s, history, effort) for s in ready_council])
    survivors = [d for d in drafts if d["status"] == "ok" and d["text"].strip()]
    if not survivors:
        raise RuntimeError("All council models failed")

    attempts = [
        {
            "model": d["model_id"],
            "status": d["status"],
            **({"latency_ms": d["latency_ms"]} if d["status"] == "ok" else {"error": d.get("error", "")}),
        }
        for d in drafts
    ]

    if len(survivors) == 1:
        only = survivors[0]
        spec = next((s for s in council_specs if s.id == only["model_id"]), council_specs[0])
        return spec, only["text"], drafts, attempts

    draft_blocks = "\n\n".join(
        f"=== Draft from {d['model_name']} ({d['latency_ms']}ms) ===\n{d['text'][:3500]}"
        for d in survivors
    )
    user_q = _text_of(text_only(history)[-1])
    synth_msgs = [
        {"role": "user", "content": f"{SYNTHESIZER_INSTRUCTIONS}\n\nUser Prompt:\n{user_q}\n\n{draft_blocks}"}
    ]
    try:
        used_spec, unified, synth_atts = await run_with_failover(ready_synth, synth_msgs, effort)
        attempts.extend(synth_atts)
        return used_spec, unified, drafts, attempts
    except Exception as exc:
        # If Synthesizer fails (e.g. 429 TPM limit), return the strongest surviving draft instead of discarding them.
        best = survivors[0]
        spec = next((s for s in council_specs if s.id == best["model_id"]), council_specs[0])
        attempts.append({"model": "synthesizer", "status": "error", "error": f"{type(exc).__name__}: {str(exc)[:140]}"})
        return spec, best["text"], drafts, attempts
