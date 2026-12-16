# Model Orchestrator

A personal AI workspace that puts free cloud models, NVIDIA NIM, and local Ollama models behind one chat UI.
A **Mediator** decides which model answers each message and how much effort it gets. If a model fails
(rate limit, timeout, offline, bad key), the request fails over to the next best candidate. The UI streams
replies token by token, keeps conversation history in SQLite, and shows provider health.

## System architecture

```mermaid
flowchart LR
    subgraph Browser["React + Tailwind (localhost:5173)"]
        UI[Chat UI<br/>sidebar · composer · health drawer]
    end

    subgraph Backend["FastAPI (localhost:8000)"]
        API[/api/chat/stream · /api/conversations · /api/telemetry/]
        PREP[Attachments<br/>image → vision route<br/>PDF → text]
        MED{{Mediator}}
        FO[Failover + effort settings<br/>LiteLLM]
        DB[(chat_history.db<br/>conversations · messages · usage)]
    end

    subgraph Routing["Decision chain"]
        D1[1. Perplexity Decider v1.3<br/>NVIDIA /v1/decisions]
        D2[2. Fast LLM mediator<br/>Groq GPT-OSS 20B → Llama 3.2 3B]
        D3[3. Rule-based router]
        D1 -. down .-> D2 -. down .-> D3
    end

    subgraph Models["Candidate models (ranked, then failover)"]
        LOC[Ollama local<br/>Llama 3.2/3.1 · Qwen Coder · DeepSeek R1 · Gemma 3]
        NIM[NVIDIA NIM<br/>Nemotron 550B · Nemotron VL · Riva Translate]
        CLOUD[Groq · OpenRouter free · Gemini 3.8 Flash · Cerebras]
    end

    UI -- "POST (SSE)" --> API
    API --> PREP --> MED
    MED --> D1
    MED -. flag on .-> D2
    D1 --> FO
    D2 --> FO
    D3 --> FO
    FO --> LOC
    FO --> NIM
    FO --> CLOUD
    FO -- "route · token · done" --> UI
    API <--> DB
    FO --> DB
```

## How routing works

| Stage | What happens | Output used by the app |
|---|---|---|
| **Perplexity Decider v1.3** | Receives the user's text and two structured questions: `target_model` (choice over every available model's description and strengths) and `effort_level` (score over three criteria). Returns probabilities. | Model, effort level, and a confidence value shown in the badge |
| **Fallback chain** | If the decider times out, returns 429, is offline, or gives an unreadable answer: a fast LLM mediator reads the same model descriptions and replies with JSON. Then local rules if that also fails. | Same fields. The badge shows the fallback reason |
| **Attachment hints** | An image restricts candidates to vision-capable models (Nemotron 3.5 Super VL, Gemini 3.8 Flash, local Gemma 3). A PDF adds a long-context preference. | Narrowed candidate list |
| **Effort scaling** | `low`: temperature 0.2, 1,024 max tokens, direct answers. `medium`: 0.4, 4,096 tokens, balanced depth. `high`: 0.6, 8,192 tokens, and `reasoning_effort="high"` where the provider supports it. Otherwise a step-by-step verification instruction is added. | Sampling and output limits per request |
| **Multi-provider failover** | Tries candidates in rank order. Errors (429, timeout, offline, bad key) move to the next model. Failover happens only before the first token, so a reply is never duplicated. | `attempts` list in the badge and telemetry |
| **Telemetry** | Every attempt is written to SQLite with its status and latency. The health drawer reads it. | Requests, successes, 429 counts, average latency, and provider status |

Each cloud model reads its own API key (`api_key_env` in `models.yaml`). For example, Riva Translate uses
`NVIDIA_RIVA_API_KEY` and the Nemotron models use `NVIDIA_NIM_API_KEY`.

## Streaming protocol

`POST /api/chat/stream` returns `text/event-stream`:

| Event | Payload | When |
|---|---|---|
| `route` | model, effort, confidence, reason, category, `failover_attempts` | Before each model attempt. Repeats if failover switches models |
| `token` | `text` | Each text delta from the model |
| `done` | `latency_ms`, `ttft_ms` (time to first token), attempts | After the reply is saved |
| `error` | `message`, attempts | No model could answer, or a stream broke after output started |

## Features

- **Streaming chat** with a routing badge at the top of each reply, updated as the request routes and fails over.
- **Conversation history** in `backend/chat_history.db`. Create, list, search (titles and message text), rename, and delete.
- **Markdown and code**: syntax-highlighted code blocks with a Copy button.
- **Attachments**: images and PDFs (up to 10 MB each). Images go to vision models; PDF text is extracted and included.
- **Provider health drawer**: Active, Rate-Limited, Offline, or Not configured per provider, with per-model request, success, 429, and latency stats. "Refresh Ollama" re-reads installed models.

## Setup

### One click (Windows)

Double-click `start.bat` in the project root. It creates the Python virtual environment and installs the
frontend packages on first run, copies `backend/.env.example` to `backend/.env` if it is missing, starts
the backend and frontend in their own windows, and opens http://localhost:5173.

### Manual

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env          # then add your API keys
uvicorn app.main:app --reload --port 8000
```

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173.

### API keys

Put keys in `backend/.env`. That file is gitignored. Leave a key blank to disable its provider.
`backend/.env.example` lists every variable.

| Variable | Used by |
|---|---|
| `NVIDIA_DECIDER_API_KEY` | Perplexity Decider v1.3 (routing) |
| `NVIDIA_NIM_API_KEY` | Nemotron 3 Ultra 550B, Nemotron 3.5 Super VL |
| `NVIDIA_RIVA_API_KEY` | Riva Translate 4B |
| `GROQ_API_KEY` | GPT-OSS 20B / 120B, Qwen 3.8 27B |
| `OPENROUTER_API_KEY` | Free Nemotron 550B, Gemma 4 31B |
| `GEMINI_API_KEY` | Gemini 3.8 Flash |
| `CEREBRAS_API_KEY` | Llama 3.3 70B on Cerebras |

### Local models (optional)

Install [Ollama](https://ollama.com), then pull the models you want, for example:

```powershell
ollama pull llama3.2:3b
ollama pull gemma3:4b
```

Any Ollama model you pull appears automatically in the model list and the health drawer.

## Configuration

- `backend/models.yaml`: the model registry. Each entry has a description, strengths, speed, quality, the
  env var for its key, and an optional `timeout` in seconds.
- `backend/.env`: `USE_LLM_MEDIATOR`, `MEDIATOR_CHAIN`, `DECIDER_TIMEOUT`, `MEDIATOR_MODEL_ID`.

## Project layout

```
my_own_ai/
├── start.bat                 one-click launcher
├── README.md
├── backend/
│   ├── models.yaml           model registry
│   ├── requirements.txt
│   └── app/
│       ├── main.py           API: chat, SSE stream, conversations, telemetry
│       ├── mediator.py       decider → LLM fallback chain → rules
│       ├── providers.py      LiteLLM calls, effort settings, streaming, failover
│       ├── registry.py       model specs and live Ollama discovery
│       ├── attachments.py    image and PDF handling
│       ├── db.py             SQLite schema and queries
│       └── config.py         env and settings
└── frontend/
    └── src/
        ├── App.jsx           layout and streaming state
        ├── api.js            REST and SSE client
        └── components/       Sidebar, Message, Composer, HealthDrawer
```

## Roadmap

- Phase 4: per-user accounts and deployment, for the portfolio write-up.
- Benchmark mode that updates model quality scores from the telemetry data.
