"""FastAPI entry point: models, chat (plain and SSE streaming), conversations, and routing telemetry."""
import asyncio
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Literal

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app import agents, attachments, db, knowledge, local_repo, media, mediator, research, runner, sandbox, workspace
from app.attachments import AttachmentError, build_user_content
from app.providers import (
    EFFORT_SETTINGS,
    OLLAMA_BASE,
    AllModelsFailed,
    classify_error,
    fetch_ollama_tags,
    filter_ready,
    is_cooled_down,
    mark_cooldown,
    run_with_failover,
    stream_model,
)
from app.registry import ModelSpec, Registry

app = FastAPI(title="Model Orchestrator", version="0.4.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

base_registry = Registry.load()
MAX_HISTORY = 20


@app.on_event("startup")
def _startup():
    db.init_db()
    knowledge.init_tables()
    research.init_cache()


@app.on_event("shutdown")
def _shutdown():
    runner.stop_app()


_tags_cache: dict = {"at": float("-inf"), "tags": []}


async def live_registry() -> Registry:
    """models.yaml plus whatever Ollama reports as installed (cached for 20 s, so one request does not re-ask Ollama)."""
    if time.monotonic() - _tags_cache["at"] > 20:
        _tags_cache["tags"] = await fetch_ollama_tags()
        _tags_cache["at"] = time.monotonic()
    return base_registry.with_discovered(_tags_cache["tags"])


_PROJECT_RE = re.compile(
    r"\b(build|create|make|generate)\b.{0,40}\b(web\s*app|multi[- ]file|project|website|downloadable\s*(folder|zip|app))\b",
    re.I,
)


def is_project_request(text: str) -> bool:
    return bool(_PROJECT_RE.search(text or ""))
# Architect candidates, fastest first (Nemotron 550B is fallback).
PLANNER_IDS = ["groq-gpt-oss-120b", "nim-qwen4-35b-a3b", "gemini-3.8-flash", "nim-nemotron-3-ultra-550b", "ollama-deepseek-r1-7b"]


# ---------------------------------------------------------------- request models

class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class Attachment(BaseModel):
    name: str = "attachment"
    data: str  # base64 data URL: data:<mime>;base64,...


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1)
    model: str | None = None  # manual override: a registry id. Disables auto-routing and failover.
    effort: Literal["low", "medium", "high"] | None = None
    conversation_id: str | None = None
    attachments: list[Attachment] = Field(default_factory=list)
    has_attachment: bool = False  # hint for the Mediator; set automatically when attachments are present
    keep_messages: int | None = None  # edit / regenerate: keep the first N stored messages, then continue
    agent_mode: Literal["auto", "single", "multi", "offline", "project", "council", "hackathon", "research"] = "auto"
    web_mode: Literal["auto", "always", "off"] = "auto"  # live web search: detect, always, or never
    knowledge_pack_ids: list[str] = Field(default_factory=list)
    persona_id: str | None = None
    local_folder_path: str | None = None


class KnowledgePackCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)


class PersonaCreate(BaseModel):
    handle: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    system_prompt: str = Field(min_length=1, max_length=2000)
    preferred_mode: str = "auto"


class ChatResponse(BaseModel):
    content: str
    conversation_id: str
    model_id: str
    model_name: str
    provider: str
    category: str
    effort: str
    confidence: float | None
    reason: str
    attempts: list[dict]
    latency_ms: int


class RenameRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    local_folder_path: str | None = None


class LocalFolderRequest(BaseModel):
    folder_path: str = Field(default="", max_length=500)


class NewConversation(BaseModel):
    title: str = "New chat"


class StoredMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    meta: dict | None = None


class ExportFile(BaseModel):
    path: str = Field(min_length=1, max_length=300)
    content: str


class ExportZipRequest(BaseModel):
    project_name: str = Field(default="project", max_length=80)
    files: list[ExportFile] = Field(min_length=1, max_length=200)


# ---------------------------------------------------------------- shared preparation

async def prepare(req: ChatRequest) -> dict:
    """Build model input, pick the route, and return everything both chat endpoints need."""
    last_user_idx = next((i for i in range(len(req.messages) - 1, -1, -1) if req.messages[i].role == "user"), None)
    if last_user_idx is None:
        raise HTTPException(status_code=400, detail="No user message found")

    text = req.messages[last_user_idx].content
    try:
        attached = build_user_content(text, [a.model_dump() for a in req.attachments])
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    history = [{"role": m.role, "content": m.content} for m in req.messages]
    history[last_user_idx] = {"role": "user", "content": attached["content"]}
    history = history[-MAX_HISTORY:]

    plan_task = None
    plan_started = None
    planners: list = []
    has_hint = req.has_attachment or bool(req.attachments)
    has_image = attached["has_image"] if has_hint else False
    has_pdf = attached["has_pdf"] if has_hint else False
    pdf_chars = attached.get("pdf_chars", 0) if has_hint else 0

    registry = await live_registry()
    generation = mediator.detect_generation(text, has_image)
    if req.model and generation:
        raise HTTPException(
            status_code=400,
            detail="Pick Auto Smart in the model menu to generate images or videos. A chat model can only describe them.",
        )
    if req.model:
        # Manual override from the dropdown: the only request that skips the Decider, by the user's choice.
        spec = registry.get(req.model)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"Unknown model: {req.model}")
        if not spec.available:
            raise HTTPException(status_code=409, detail=f"{spec.name} is not configured (missing API key)")
        if has_image and "vision" not in spec.strengths:
            raise HTTPException(status_code=400, detail=f"{spec.name} cannot read images. Pick a vision model.")
        category = mediator.classify(text)
        effort_used = req.effort or mediator.estimate_effort(text, category)
        decision = mediator.Decision(
            category=category,
            effort=effort_used,
            ranked=[spec],  # manual choice: no failover to other models
            reason="Manually selected by user.",
            source="manual",
            tier="manual",
            trail=f"Manual selection by you → {spec.name} · Effort: {effort_used.capitalize()}",
            pool_size=1,
        )
    else:
        planners = pick_specs(registry, PLANNER_IDS)
        if has_pdf:
            planners = [s for s in planners if s.id != "groq-gpt-oss-120b"] or planners
        if req.agent_mode == "offline":
            planners = [s for s in planners if s.provider == "ollama"]
        guess = mediator.classify(text)
        wants_project = not generation and not has_image and req.agent_mode != "research" and (
            req.agent_mode in ("project", "hackathon") or (req.agent_mode == "auto" and is_project_request(text))
        )
        wants_plan = req.agent_mode not in ("offline", "council", "hackathon", "research") and not wants_project and (
            req.agent_mode == "multi" or (
                req.agent_mode == "auto" and guess in ("code", "reasoning") and mediator.estimate_effort(text, guess) == "high"
            )
        )
        if wants_plan and planners and not generation:
            # Speculative: the Architect runs while the Decider routes. It is discarded if the Decider says the request is easy.
            plan_task = asyncio.create_task(agents.architect_blueprint(planners, history))
            plan_started = time.monotonic()
        try:
            decision = await mediator.decide(
                text, registry, req.effort, has_image=has_image, has_pdf=has_pdf, pdf_chars=pdf_chars,
                generation=generation, offline_only=(req.agent_mode == "offline"),
                history=history, has_code_file=attached.get("has_code_file", False),
            )
        except Exception as exc:
            if plan_task is not None:
                plan_task.cancel()
            if isinstance(exc, mediator.NoCandidates):
                raise HTTPException(status_code=413 if has_pdf else 503, detail=str(exc))
            raise

    if not decision.ranked:
        raise HTTPException(status_code=503, detail="No models are configured. Add API keys to backend/.env")

    stored_text = text + (f"\n{attached['note']}" if attached["note"] else "")
    has_existing_ws = bool(req.conversation_id and workspace.list_files(req.conversation_id))
    wants_project = bool(not req.model and not generation and not has_image and req.agent_mode != "research" and (
        req.agent_mode in ("project", "hackathon") or (
            req.agent_mode == "auto" and (
                decision.strategy == "project_builder"
                or is_project_request(text)
                or (has_existing_ws and (decision.category == "code" or any(k in text.lower() for k in ("css", "html", "style", "edit", "update", "add ", "fix "))))
            )
        )
    ))
    return {"history": history, "decision": decision, "stored_text": stored_text, "text": text,
            "plan_task": plan_task, "plan_started": plan_started, "planners": planners,
            "wants_project": wants_project, "has_pdf": has_pdf, "is_hackathon": (req.agent_mode == "hackathon")}


def ensure_conversation(conversation_id: str | None, first_text: str) -> str:
    if conversation_id:
        if not db.conversation_exists(conversation_id):
            raise HTTPException(status_code=404, detail="Conversation not found")
        return conversation_id
    title = " ".join(first_text.split())[:60] or "New chat"
    return db.create_conversation(title)


def route_info(decision: mediator.Decision, spec, cid: str) -> dict:
    return {
        "conversation_id": cid,
        "model_id": spec.id,
        "model_name": spec.name,
        "provider": spec.provider,
        "category": decision.category,
        "effort": decision.effort,
        "confidence": decision.confidence,
        "reason": decision.reason,
        "source": decision.source,
        "temperature": EFFORT_SETTINGS[decision.effort]["temperature"],
        "max_tokens": EFFORT_SETTINGS[decision.effort]["max_tokens"],
    }


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------- health, models, telemetry

@app.post("/api/admin/shutdown")
async def admin_shutdown(request: Request):
    """Graceful stop for this server, used by start.bat to replace an old instance. Localhost only."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="Localhost only")
    asyncio.get_running_loop().call_later(0.5, signal.raise_signal, signal.SIGINT)
    return {"status": "stopping"}


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    """Extract text from uploaded PDF/text/code files or encode images as base64 data URLs."""
    raw = await file.read()
    try:
        return attachments.parse_uploaded_file(file.filename or "attachment", file.content_type or "", raw)
    except AttachmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/media/{name}")
def get_media(name: str):
    """Serves generated images and videos. Only names this server created are accepted."""
    if not media.MEDIA_NAME.match(name):
        raise HTTPException(status_code=404, detail="Not found")
    path = media.MEDIA_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path)


def _sanitize_zip_path(raw: str) -> str:
    """Normalize a relative project file path and reject traversal or absolute paths."""
    norm = raw.strip().replace("\\", "/")
    if not norm or norm.startswith("/") or re.match(r"^[a-zA-Z]:", norm) or PurePosixPath(norm).is_absolute():
        raise HTTPException(status_code=400, detail=f"Invalid file path: {raw}")
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise HTTPException(status_code=400, detail=f"Invalid file path: {raw}")
    return "/".join(parts)


@app.post("/api/export-zip")
def export_zip(req: ExportZipRequest):
    """Bundle project files in memory and return a downloadable .zip archive."""
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "-", req.project_name.strip()).strip(".-") or "project"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in req.files:
            clean_path = _sanitize_zip_path(f.path)
            zf.writestr(clean_path, f.content)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.zip"'},
    )


@app.get("/api/health")
async def health():
    reg = await live_registry()
    return {
        "status": "ok",
        "version": app.version,
        "models_total": len([m for m in reg.all() if m.kind == "chat"]),
        "models_available": len(reg.available()),
    }


@app.get("/api/models")
async def list_models():
    reg = await live_registry()
    return [m.to_public() for m in reg.all() if m.kind == "chat"]


GROUP_ORDER = ["Perplexity Decider", "NVIDIA NIM", "Riva", "Groq", "OpenRouter", "Gemini", "Cerebras", "Ollama"]


def provider_group(spec) -> str:
    if spec.id == mediator.DECIDER_USAGE_ID:
        return "Perplexity Decider"
    if spec.provider == "nvidia_nim":
        return "Riva" if "riva" in spec.id else "NVIDIA NIM"
    return {"groq": "Groq", "openrouter": "OpenRouter", "gemini": "Gemini",
            "cerebras": "Cerebras", "ollama": "Ollama"}.get(spec.provider, spec.provider)


async def ollama_status() -> dict:
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            res = await client.get(f"{OLLAMA_BASE}/api/tags")
            res.raise_for_status()
            names = [m["name"] for m in res.json().get("models", [])]
            return {"reachable": True, "installed": names}
    except Exception:
        return {"reachable": False, "installed": []}


@app.get("/api/telemetry")
async def telemetry():
    reg = await live_registry()
    stats = db.usage_stats()
    model_rows = []
    for spec in reg.all():
        s = stats.get(spec.id, {})
        last = db.last_usage(spec.id, within_minutes=15)
        model_rows.append({
            "id": spec.id,
            "name": spec.name,
            "group": provider_group(spec),
            "available": spec.available,
            "requests": s.get("requests", 0),
            "ok": s.get("ok", 0),
            "rate_limited": s.get("rate_limited", 0),
            "failed": s.get("failed", 0),
            "avg_latency_ms": s.get("avg_latency_ms"),
            "last_status": last["status"] if last else None,
            "last_error": last["error"] if last else None,
        })

    # The Perplexity decider is not a generative model, so it has no registry row. Add a row for its telemetry.
    decider_stats = stats.get(mediator.DECIDER_USAGE_ID, {})
    decider_last = db.last_usage(mediator.DECIDER_USAGE_ID, within_minutes=15)
    model_rows.append({
        "id": mediator.DECIDER_USAGE_ID,
        "name": "Perplexity Decider v1.3",
        "group": "Perplexity Decider",
        "available": bool(os.getenv("NVIDIA_DECIDER_API_KEY")),
        "requests": decider_stats.get("requests", 0),
        "ok": decider_stats.get("ok", 0),
        "rate_limited": decider_stats.get("rate_limited", 0),
        "failed": decider_stats.get("failed", 0),
        "avg_latency_ms": decider_stats.get("avg_latency_ms"),
        "last_status": decider_last["status"] if decider_last else None,
        "last_error": decider_last["error"] if decider_last else None,
    })

    ollama = await ollama_status()
    groups: dict[str, dict] = {}
    for row in model_rows:
        g = groups.setdefault(row["group"], {"name": row["group"], "configured": False, "members": []})
        g["members"].append(row)
        g["configured"] = g["configured"] or row["available"]

    providers = []
    for name in GROUP_ORDER:
        g = groups.get(name)
        if name == "Ollama":
            status = "Active" if ollama["reachable"] else "Offline"
            detail = f"{len(ollama['installed'])} models installed" if ollama["reachable"] else "Ollama not running"
        elif name == "Perplexity Decider":
            if mediator.DECIDER_BACKEND != "perplexity" or not g or not g["configured"]:
                status, detail = "Not configured", "Disabled (using Groq router)"
            else:
                statuses = [m["last_status"] for m in g["members"] if m["last_status"]]
                status, detail = _status_from(statuses)
        else:
            if not g or not g["configured"]:
                status, detail = "Not configured", "API key not set"
            else:
                # Ignore timeouts from slow 550B fallback models when other models in the same group are healthy.
                statuses = [
                    m["last_status"] for m in g["members"]
                    if m["last_status"] and not ("550b" in m["id"] and m["last_status"] == "timeout")
                ]
                status, detail = _status_from(statuses)
        providers.append({"name": name, "status": status, "detail": detail})

    return {"providers": providers, "models": model_rows, "ollama": ollama}


def _status_from(statuses: list[str]) -> tuple[str, str]:
    """Latest 15-minute status for a provider group. Any recent rate limit or outage shows as such."""
    if not statuses:
        return "Active", "No recent requests"
    if "rate_limited" in statuses:
        return "Rate-Limited", "Recent 429 from provider"
    if any(s in statuses for s in ("offline", "timeout")):
        return "Offline", "Recent connection failure or timeout"
    return "Active", "Last request succeeded"


@app.post("/api/ollama/refresh")
async def refresh_ollama():
    status = await ollama_status()
    return {"reachable": status["reachable"], "installed": status["installed"]}


# ---------------------------------------------------------------- conversations

@app.get("/api/conversations")
@app.get("/api/chats")
def list_conversations(q: str = ""):
    return db.list_conversations(q)


@app.post("/api/conversations")
@app.post("/api/chats")
def create_conversation(body: NewConversation):
    return {"id": db.create_conversation(body.title)}


@app.get("/api/conversations/{cid}")
@app.get("/api/chats/{cid}")
def get_conversation(cid: str):
    data = db.get_conversation(cid)
    if data is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return data


@app.post("/api/conversations/{cid}/messages")
@app.post("/api/chats/{cid}/messages")
def append_message(cid: str, body: StoredMessage):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    db.add_message(cid, body.role, body.content, body.meta)
    return {"ok": True}


@app.get("/api/conversations/{cid}/workspace")
@app.get("/api/chats/{cid}/workspace")
def get_chat_workspace(cid: str):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"files": workspace.list_files(cid)}


@app.get("/api/conversations/{cid}/snapshots")
@app.get("/api/chats/{cid}/snapshots")
def list_chat_snapshots(cid: str):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"snapshots": workspace.list_snapshots(cid)}


@app.post("/api/conversations/{cid}/snapshots/{snapshot_id}/revert")
@app.post("/api/chats/{cid}/snapshots/{snapshot_id}/revert")
def revert_chat_snapshot(cid: str, snapshot_id: str):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    try:
        files = workspace.revert_snapshot(cid, snapshot_id)
        return {"ok": True, "snapshot_id": snapshot_id, "files": files}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/conversations/{cid}/run")
@app.post("/api/chats/{cid}/run")
def run_chat_workspace(cid: str):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    try:
        return runner.start_app(cid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/conversations/{cid}/stop")
@app.post("/api/chats/{cid}/stop")
def stop_chat_workspace(cid: str):
    return runner.stop_app()


@app.get("/api/conversations/{cid}/run/logs")
@app.get("/api/chats/{cid}/run/logs")
def chat_workspace_logs(cid: str):
    return runner.get_status()


# ---------------------------------------------------------------- Knowledge Packs & Personas

@app.get("/api/knowledge")
def list_knowledge_packs():
    return knowledge.list_packs()


@app.post("/api/knowledge")
def create_knowledge_pack(body: KnowledgePackCreate):
    return knowledge.create_pack(body.name, body.description)


@app.delete("/api/knowledge/{pack_id}")
def delete_knowledge_pack(pack_id: str):
    if not knowledge.delete_pack(pack_id):
        raise HTTPException(status_code=404, detail="Knowledge pack not found")
    return {"ok": True}


@app.post("/api/knowledge/{pack_id}/upload")
async def upload_knowledge_doc(pack_id: str, file: UploadFile = File(...)):
    if not knowledge.pack_exists(pack_id):
        raise HTTPException(status_code=404, detail="Knowledge pack not found")
    raw = await file.read()
    if len(raw) > attachments.MAX_BYTES:
        raise HTTPException(status_code=400, detail="File exceeds 10 MB limit")
    return knowledge.add_document(pack_id, file.filename or "document.txt", raw, file.content_type or "")


@app.get("/api/personas")
def list_personas():
    return knowledge.list_personas()


@app.post("/api/personas")
def create_persona(body: PersonaCreate):
    try:
        return knowledge.create_persona(body.handle, body.name, body.system_prompt, body.preferred_mode)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/personas/{persona_id}")
def delete_persona(persona_id: str):
    if not knowledge.delete_persona(persona_id):
        raise HTTPException(status_code=404, detail="Custom persona not found (built-in personas cannot be deleted)")
    return {"ok": True}


@app.patch("/api/conversations/{cid}")
@app.patch("/api/chats/{cid}")
def rename_conversation(cid: str, body: RenameRequest):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    if body.title is not None:
        db.rename_conversation(cid, body.title)
    if body.local_folder_path is not None:
        if body.local_folder_path.strip():
            try:
                root = local_repo.validate_folder_path(body.local_folder_path)
                db.set_local_folder(cid, str(root))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        else:
            db.set_local_folder(cid, None)
    return {"ok": True, "local_folder_path": db.get_local_folder(cid)}


@app.post("/api/chats/{cid}/local-folder")
def link_local_folder(cid: str, body: LocalFolderRequest):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    if not body.folder_path.strip():
        db.set_local_folder(cid, None)
        return {"ok": True, "local_folder_path": None, "files": []}
    try:
        root = local_repo.validate_folder_path(body.folder_path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.set_local_folder(cid, str(root))
    files = local_repo.list_local_files(str(root))
    return {"ok": True, "local_folder_path": str(root), "files": [f["path"] for f in files]}


@app.get("/api/chats/{cid}/local-edits")
def list_local_edits(cid: str):
    if not db.conversation_exists(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return db.list_pending_edits(cid)


@app.post("/api/local-edits/{edit_id}/approve")
def approve_local_edit(edit_id: str):
    try:
        return local_repo.apply_approved_edit(edit_id)
    except ValueError as e:
        msg = str(e)
        code = 404 if "not found" in msg.lower() else (403 if "blocked" in msg.lower() or "escapes" in msg.lower() else 400)
        raise HTTPException(status_code=code, detail=msg)


@app.post("/api/local-edits/{edit_id}/reject")
def reject_local_edit(edit_id: str):
    try:
        return local_repo.reject_pending_edit(edit_id)
    except ValueError as e:
        code = 404 if "not found" in str(e).lower() else 400
        raise HTTPException(status_code=code, detail=str(e))


@app.delete("/api/conversations/{cid}")
@app.delete("/api/chats/{cid}")
def delete_conversation(cid: str):
    if not db.delete_conversation(cid):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"ok": True}


# ---------------------------------------------------------------- chat

@app.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    started = time.monotonic()
    prep = await prepare(req)
    decision = prep["decision"]
    cid = ensure_conversation(req.conversation_id, prep["stored_text"])
    if req.conversation_id and req.keep_messages is not None:
        db.truncate_messages(cid, req.keep_messages)
    db.add_message(cid, "user", prep["stored_text"])

    try:
        spec, text, attempts = await run_with_failover(decision.ranked, prep["history"], decision.effort)
    except AllModelsFailed as exc:
        raise HTTPException(status_code=503, detail={"message": "All models failed", "attempts": exc.attempts})

    latency = round((time.monotonic() - started) * 1000)
    info = route_info(decision, spec, cid)
    db.add_message(cid, "assistant", text, {**info, "attempts": attempts, "latency_ms": latency})
    return ChatResponse(
        content=text,
        conversation_id=cid,
        model_id=spec.id,
        model_name=spec.name,
        provider=spec.provider,
        category=decision.category,
        effort=decision.effort,
        confidence=decision.confidence,
        reason=decision.reason,
        attempts=attempts,
        latency_ms=latency,
    )


def pick_specs(registry: Registry, ids: list[str]) -> list[ModelSpec]:
    out = []
    for mid in ids:
        spec = registry.get(mid)
        if spec is not None and spec.available and not is_cooled_down(spec.id):
            out.append(spec)
    return out


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest):
    """Server-Sent Events: route, step, token, done, error.

    Steps make the agent activity visible: routing, web search, Architect and Executor stages,
    failover, and the Critic check. Failover only happens before the first token, so a reply is never
    duplicated. A broken stream ends with an error event.
    """

    async def events():
        t0 = time.monotonic()
        steps: list[dict] = []

        def step(step_id, status, title, detail="", model_used=None, duration_ms=None, content=None):
            s = {"step_id": step_id, "status": status, "title": title, "detail": detail,
                 "model_used": model_used, "duration_ms": duration_ms}
            if content:
                s["content"] = content
            for i, old in enumerate(steps):
                if old["step_id"] == step_id:
                    steps[i] = s
                    break
            else:
                steps.append(s)
            return sse("step", s)

        yield step("routing", "running", "1. Routing & Intent", "Asking the Perplexity Decider which model fits")
        try:
            prep = await prepare(req)
        except HTTPException as exc:
            yield step("routing", "warn", "1. Routing & Intent", str(exc.detail))
            yield sse("error", {"message": exc.detail if isinstance(exc.detail, str) else str(exc.detail)})
            return

        decision = prep["decision"]
        text = prep["text"]
        first = decision.ranked[0] if decision.ranked else None
        yield step("routing", "done", "1. Routing & Intent", decision.trail if first else "No model available",
                   model_used=first.name if first else None, duration_ms=round((time.monotonic() - t0) * 1000))

        try:
            cid = ensure_conversation(req.conversation_id, prep["stored_text"])
        except HTTPException as exc:
            yield sse("error", {"message": exc.detail})
            return
        if req.conversation_id and req.keep_messages is not None:
            db.truncate_messages(cid, req.keep_messages)
        db.add_message(cid, "user", prep["stored_text"])

        history = prep["history"]
        sources: list[dict] = []

        # ---- media generation (image, image edit, video): the Mediator chose a generator, not a chat model
        if decision.generation:
            image_att = next((a for a in req.attachments if a.data.startswith("data:image/")), None)
            image_bytes = media.decode_data_url(image_att.data) if image_att else None
            kind = decision.generation
            prompt_text = mediator.clean_media_prompt(text) if text.strip() else "Create media from the attached image."
            if image_bytes is not None and kind == "image":
                vision = pick_specs(await live_registry(), mediator.IMAGE_CANDIDATES)
                started = time.monotonic()
                yield step("describe", "running", "2a. Image to prompt", "A vision model is writing the generation prompt")
                try:
                    vspec, gen_prompt = await media.describe_for_generation(vision, history, text)
                    yield step("describe", "done", "2a. Image to prompt", f"{vspec.name} wrote the generation prompt",
                               model_used=vspec.name, duration_ms=round((time.monotonic() - started) * 1000),
                               content=gen_prompt)
                    prompt_text = gen_prompt
                except Exception as exc:
                    yield step("describe", "warn", "2a. Image to prompt", f"Vision prompt failed ({type(exc).__name__}); using your text")

            attempts: list[dict] = []
            result = None
            for idx, spec in enumerate(decision.ranked):
                yield sse("route", {**route_info(decision, spec, cid), "failover_attempts": list(attempts)})
                yield step("generate", "running", "2. Media Generation", f"{spec.name} is generating", model_used=spec.name)
                started = time.monotonic()
                try:
                    raw, ext = await media.generate(spec, prompt_text, image_bytes if spec.supports_image_input else None)
                    latency = round((time.monotonic() - started) * 1000)
                    if not "".join(pieces).strip():
                        raise RuntimeError("Model returned empty content")
                    db.record_usage(spec.id, "ok", latency)
                    attempts.append({"model": spec.id, "status": "ok", "latency_ms": latency})
                    result = (spec, media.save(raw, ext), ext)
                    break
                except Exception as exc:
                    db.record_usage(spec.id, "error", None, str(exc))
                    attempts.append({"model": spec.id, "status": "error", "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                    nxt = decision.ranked[idx + 1] if idx + 1 < len(decision.ranked) else None
                    tail = f", trying {nxt.name}" if nxt else ""
                    yield step(f"generate-fail-{idx}", "warn", "2. Media Generation",
                               f"{spec.name} failed: {str(exc)[:160]}{tail}", model_used=spec.name)

            if result is None:
                yield sse("error", {"message": "Every generator failed for this request", "attempts": attempts})
                return
            spec, name, ext = result
            total = round((time.monotonic() - t0) * 1000)
            yield step("generate", "done", "2. Media Generation", f"{spec.name} produced {'a video' if ext == 'mp4' else 'an image'}",
                       model_used=spec.name, duration_ms=total)
            media_meta = {"type": "video" if ext == "mp4" else "image", "url": f"/api/media/{name}",
                          "model": spec.name, "prompt": prompt_text}
            caption = f"Generated with {spec.name}.\n\nPrompt: {prompt_text}"
            yield sse("token", {"text": caption})
            info = route_info(decision, spec, cid)
            db.add_message(cid, "assistant", caption, {
                **info, "attempts": attempts, "latency_ms": total, "ttft_ms": total,
                "steps": list(steps), "media": media_meta,
            })
            yield sse("media", media_meta)
            yield sse("done", {"conversation_id": cid, "model_id": spec.id, "latency_ms": total, "ttft_ms": total,
                               "attempts": attempts, "chars": len(caption), "sources": [], "media": media_meta})
            return

        is_offline = (req.agent_mode == "offline") or (decision.source == "rules" and "offline" in decision.reason.lower())

        # ---- 1b. Persona & Offline Knowledge Pack (SQLite FTS5) injection
        active_persona = knowledge.get_persona(req.persona_id) if req.persona_id else None
        if active_persona:
            yield step("persona", "done", f"2a. Persona {active_persona['handle']}", active_persona["name"])
            history = agents.append_to_last_user(
                history,
                f"\n\n[ACTIVE PERSONA ({active_persona['handle']}) — FOLLOW STRICTLY: {active_persona['system_prompt']}]",
            )

        if req.knowledge_pack_ids:
            kchunks = knowledge.search_knowledge(req.knowledge_pack_ids, text, top_k=5)
            if kchunks:
                src_list = ", ".join(dict.fromkeys(f"{kc['doc_name']} ({kc['page_or_section']})" for kc in kchunks))
                yield step("knowledge", "done", "2a. Knowledge Pack (FTS5)",
                           f"Retrieved {len(kchunks)} chunks: {src_list[:140]}")
                kblock = "\n\n".join(
                    f"[Source: {kc['doc_name']}, {kc['page_or_section']}]\n{kc['content']}"
                    for kc in kchunks
                )
                history = agents.append_to_last_user(
                    history,
                    "\n\n[Offline Knowledge Pack Context — cite sources as [Source: filename, p.X] when answering]\n" + kblock,
                )
            else:
                yield step("knowledge", "warn", "2a. Knowledge Pack (FTS5)", "No matching chunks found in selected packs")

        # ---- 1c. Deep Research Mode (agent_mode == "research")
        if req.agent_mode == "research":
            if is_offline:
                notice = "Deep Research is unavailable offline — switch to an offline Knowledge Pack (`@pack` in Library) or disable Offline mode."
                yield step("research-offline", "warn", "2. Deep Research", notice)
                yield sse("token", {"text": notice})
                total = round((time.monotonic() - t0) * 1000)
                first_spec = decision.ranked[0]
                info = route_info(decision, first_spec, cid)
                db.add_message(cid, "assistant", notice, {**info, "latency_ms": total, "ttft_ms": total, "steps": list(steps), "sources": [], "is_research": True})
                yield sse("done", {"conversation_id": cid, "model_id": first_spec.id, "latency_ms": total, "ttft_ms": total, "attempts": [], "chars": len(notice), "sources": [], "is_research": True})
                return

            reg = await live_registry()
            all_atts: list[dict] = []
            yield step("research-plan", "running", "2a. Query Decomposition", "Breaking question into focused search queries")
            rstart = time.monotonic()
            dspec, queries, datts = await research.decompose_queries(reg, text)
            all_atts.extend(datts)
            yield step("research-plan", "done", "2a. Query Decomposition",
                       " · ".join(queries), model_used=dspec.name if dspec else None,
                       duration_ms=round((time.monotonic() - rstart) * 1000))

            yield step("research-fetch", "running", "2b. Parallel Search & Fetch", f"Searching {len(queries)} queries and reading top sources")
            fstart = time.monotonic()
            r_sources = await research.parallel_search_and_fetch(queries, max_sources=6)
            if not r_sources:
                notice = "No live web sources could be reached (you may be offline) — try selecting an offline Knowledge Pack (`@pack` in Library)."
                yield step("research-fetch", "warn", "2b. Parallel Search & Fetch", notice, duration_ms=round((time.monotonic() - fstart) * 1000))
                yield sse("token", {"text": notice})
                total = round((time.monotonic() - t0) * 1000)
                first_spec = decision.ranked[0]
                info = route_info(decision, first_spec, cid)
                db.add_message(cid, "assistant", notice, {**info, "latency_ms": total, "ttft_ms": total, "steps": list(steps), "sources": [], "is_research": True})
                yield sse("done", {"conversation_id": cid, "model_id": first_spec.id, "latency_ms": total, "ttft_ms": total, "attempts": all_atts, "chars": len(notice), "sources": [], "is_research": True})
                return

            cached_cnt = sum(1 for s in r_sources if s.get("cached"))
            yield step("research-fetch", "done", "2b. Parallel Search & Fetch",
                       f"Fetched {len(r_sources)} sources ({cached_cnt} cached)",
                       duration_ms=round((time.monotonic() - fstart) * 1000))

            yield step("research-synth", "running", "2c. Cited Synthesis", "Synthesizing cited research report")
            sstart = time.monotonic()
            sspec, report, satts = await research.synthesize_research(reg, text, r_sources)
            all_atts.extend(satts)
            yield step("research-synth", "done", "2c. Cited Synthesis",
                       f"Synthesized {len(report)} chars with inline citations",
                       model_used=sspec.name, duration_ms=round((time.monotonic() - sstart) * 1000))

            ttft_ms = round((time.monotonic() - t0) * 1000)
            yield sse("route", {**route_info(decision, sspec, cid), "failover_attempts": all_atts})
            yield sse("token", {"text": report})
            total = round((time.monotonic() - t0) * 1000)
            sources_out = [{"index": s["index"], "title": s["title"], "url": s["url"], "href": s["url"]} for s in r_sources]
            info = route_info(decision, sspec, cid)
            db.add_message(cid, "assistant", report, {
                **info, "attempts": all_atts, "latency_ms": total, "ttft_ms": ttft_ms,
                "steps": list(steps), "sources": sources_out, "is_research": True,
            })
            yield sse("done", {
                "conversation_id": cid, "model_id": sspec.id, "latency_ms": total,
                "ttft_ms": ttft_ms, "attempts": all_atts, "chars": len(report),
                "sources": sources_out, "is_research": True,
            })
            return

        # ---- 2a. ReAct Agentic Tool Loop (strategy == "tool_loop")
        if (
            not is_offline
            and not prep.get("wants_project")
            and not req.model
            and req.agent_mode == "auto"
            and decision.strategy == "tool_loop"
        ):
            tool_candidates = pick_specs(await live_registry(), agents.TOOL_LOOP_IDS) or list(decision.ranked)
            workspace_dir = Path(tempfile.gettempdir()) / "my_own_ai_workspaces" / cid
            try:
                loop_result = None
                async for item in agents.tool_loop(tool_candidates, history, workspace_dir):
                    if item[0] == "step":
                        _, sid, st, title, detail, mused, dms = item
                        yield step(sid, st, title, detail, model_used=mused, duration_ms=dms)
                    elif item[0] == "result":
                        loop_result = item
                if loop_result is not None:
                    _, used_spec, answer, tool_sources, tool_attempts = loop_result
                    if used_spec is not None and answer:
                        ttft_ms = round((time.monotonic() - t0) * 1000)
                        yield sse("route", {**route_info(decision, used_spec, cid), "failover_attempts": tool_attempts})
                        yield sse("token", {"text": answer})
                        total = round((time.monotonic() - t0) * 1000)
                        info = route_info(decision, used_spec, cid)
                        db.add_message(cid, "assistant", answer, {
                            **info, "attempts": tool_attempts, "latency_ms": total, "ttft_ms": ttft_ms,
                            "steps": list(steps), "sources": tool_sources,
                        })
                        yield sse("done", {
                            "conversation_id": cid, "model_id": used_spec.id, "latency_ms": total,
                            "ttft_ms": ttft_ms, "attempts": tool_attempts, "chars": len(answer),
                            "sources": tool_sources,
                        })
                        return
            except Exception as exc:
                yield step("tool-loop-warn", "warn", "2. Tool Loop",
                           f"Tool loop failed ({type(exc).__name__}); falling back to standard pipeline")

        # ---- 1d. Scoped Local Folder Editing (Phase 4B: Cline-style Human-in-the-Loop)
        if req.local_folder_path is not None:
            if req.local_folder_path.strip():
                try:
                    lroot = local_repo.validate_folder_path(req.local_folder_path)
                    db.set_local_folder(cid, str(lroot))
                except ValueError as e:
                    yield step("local-folder", "warn", "2. Local Folder", str(e))
            else:
                db.set_local_folder(cid, None)

        linked_folder = db.get_local_folder(cid)
        if linked_folder:
            try:
                local_files = local_repo.list_local_files(linked_folder)
            except ValueError as e:
                local_files = []
                yield step("local-folder", "warn", "2. Local Folder", str(e))

            if local_files:
                yield step("local-map", "running", "2. Scoped Local Repo",
                           f"Mapping {len(local_files)} safe files in linked folder (read-only proposal)")
                lstart = time.monotonic()
                l_repo_map = local_repo.build_local_repo_map(linked_folder)
                l_rel_files = agents.pick_relevant_files(text, local_files, limit=2)
                l_rel_block = "\n\n".join(
                    f"### {rf['path']}\n```{rf['language']}\n{rf['content'][:5000]}\n```"
                    for rf in l_rel_files
                )
                l_prompt = agents.EDIT_FOLLOWUP_INSTRUCTIONS.format(
                    repo_map=l_repo_map,
                    relevant_files=l_rel_block,
                    user_request=(
                        f"{text}\n\n"
                        "IMPORTANT: You are proposing edits to a user's local folder. "
                        "Never target `.git`, `.venv`, `node_modules`, `__pycache__`, `.env*`, or `../` paths. "
                        "Use `### Edit: relative/path` with `<<<<<<< SEARCH` / `=======` / `>>>>>>> REPLACE` blocks."
                    ),
                )
                reg = await live_registry()
                executors = list(decision.ranked)
                if not is_offline:
                    extra = [s for s in pick_specs(reg, ["groq-gpt-oss-120b", "nim-minimax-m3.1-flash", "groq-qwen3.8-27b", "gemini-3.5-flash-lite"]) if s.id not in {e.id for e in executors}]
                    executors.extend(extra)

                fspec, raw_edit, fatts = await run_with_failover(
                    executors, [{"role": "user", "content": l_prompt}], "medium"
                )
                sr_list = workspace.parse_search_replace_blocks(raw_edit)
                proposed_edits: list[dict] = []
                blocked_notes: list[str] = []
                for sr in sr_list:
                    try:
                        prev = local_repo.preview_search_replace(linked_folder, sr["path"], sr["blocks"])
                    except ValueError as ve:
                        blocked_notes.append(f"{sr['path']}: {ve}")
                        continue
                    if prev["ok"]:
                        pe = db.create_pending_edit(cid, prev["path"], prev["before_content"], prev["after_content"])
                        proposed_edits.append(pe)
                        yield sse("proposed_edit", pe)
                    else:
                        blocked_notes.append(f"{sr['path']}: {prev.get('error', 'did not match')}")

                lms = round((time.monotonic() - lstart) * 1000)
                detail_msg = (
                    f"Proposed {len(proposed_edits)} edit(s) awaiting approval"
                    if proposed_edits
                    else ("; ".join(blocked_notes) or "No edits proposed")
                )
                yield step("local-map", "done" if proposed_edits else "warn", "2. Scoped Local Repo",
                           detail_msg, model_used=fspec.name, duration_ms=lms)
                yield sse("route", {**route_info(decision, fspec, cid), "failover_attempts": fatts})
                yield sse("token", {"text": raw_edit})
                total = round((time.monotonic() - t0) * 1000)
                info = route_info(decision, fspec, cid)
                db.add_message(cid, "assistant", raw_edit, {
                    **info, "attempts": fatts, "latency_ms": total, "ttft_ms": total,
                    "steps": list(steps), "proposed_edits": proposed_edits,
                })
                yield sse("done", {
                    "conversation_id": cid, "model_id": fspec.id,
                    "latency_ms": total, "ttft_ms": total, "attempts": fatts,
                    "chars": len(raw_edit), "sources": [], "proposed_edits": proposed_edits,
                })
                return

        # ---- 2. live web search (manual toggle, or auto-detected current events)
        # Auto mode does not search when files are attached: the answer should come from the attachment.
        use_web = not is_offline and (
            req.web_mode == "always" or (
                req.web_mode == "auto" and not req.attachments and (
                    decision.needs_web or decision.strategy == "tool_loop" or agents.needs_web(text)
                )
            )
        )
        if use_web:
            yield step("tools", "running", "2. Tool Execution", "Searching the web via DuckDuckGo")
            started = time.monotonic()
            sources = await asyncio.to_thread(agents.web_search, text, 4)
            ms = round((time.monotonic() - started) * 1000)
            if sources:
                names = "; ".join(s["title"][:60] for s in sources)
                yield step("tools", "done", "2. Tool Execution",
                           f"Searched {len(sources)} live web sources (ddgs web search): {names}", duration_ms=ms)
                history = agents.append_to_last_user(history, "\n\n" + agents.grounding_block(sources))
            else:
                sources = []
                yield step("tools", "warn", "2. Tool Execution",
                           "Web search returned no results, so the answer comes from model knowledge", duration_ms=ms)

        # ---- 3a-council. Parallel Council Mode (strategy == "council" or agent_mode == "council")
        candidates = list(decision.ranked)
        plan_task = prep.get("plan_task")
        attempts: list[dict] = []
        pieces: list[str] = []
        ttft_ms = None
        answered_by = None
        content = ""
        total = 0
        ran_council = False

        wants_council = (
            not is_offline
            and not prep.get("wants_project")
            and not req.model
            and (req.agent_mode == "council" or (req.agent_mode == "auto" and decision.strategy == "council"))
        )
        if wants_council:
            if plan_task is not None:
                plan_task.cancel()
                plan_task = None
            reg = await live_registry()
            council_specs = pick_specs(reg, agents.COUNCIL_IDS)
            synth_specs = pick_specs(reg, agents.SYNTHESIZER_IDS)
            if council_specs:
                yield step("council", "running", "3a. Parallel Council",
                           f"Running {len(council_specs)} models in parallel: {', '.join(s.name for s in council_specs)}")
                cstart = time.monotonic()
                try:
                    used_spec, content, drafts, attempts = await agents.council_synthesize(
                        council_specs, synth_specs or council_specs, history, decision.effort
                    )
                    cms = round((time.monotonic() - cstart) * 1000)
                    summary = ", ".join(
                        f"{d['model_name']}: {d['status']} ({d['latency_ms']}ms)" for d in drafts
                    )
                    drafts_md = "\n\n---\n\n".join(
                        f"### {d['model_name']} ({d['status']}, {d['latency_ms']}ms)\n\n"
                        + (d["text"] if d["text"] else f"Error: {d.get('error', 'failed')}")
                        for d in drafts
                    )
                    yield step("council", "done", "3a. Parallel Council", summary,
                               model_used=used_spec.name, duration_ms=cms, content=drafts_md)
                    ttft_ms = round((time.monotonic() - t0) * 1000)
                    yield sse("route", {**route_info(decision, used_spec, cid), "failover_attempts": list(attempts)})
                    yield sse("token", {"text": content})
                    answered_by = used_spec
                    total = round((time.monotonic() - t0) * 1000)
                    ran_council = True
                except Exception as exc:
                    yield step("council", "warn", "3a. Parallel Council",
                               f"Council failed ({type(exc).__name__}); falling back to local Ollama")
                    ollama_fb = [m for m in candidates if m.provider == "ollama"]
                    if ollama_fb:
                        candidates = ollama_fb[:1]

        # ---- 3. multi-agent pipeline (Architect plans hard requests, Executor writes, Critic checks)
        plan_first = not ran_council and not is_offline and (
            req.agent_mode == "multi" or decision.effort == "high" or (
                req.agent_mode == "auto" and decision.strategy in ("council", "multi_agent")
            )
        )
        pipeline = not ran_council and not is_offline and not req.model and (req.agent_mode == "multi" or (
            req.agent_mode == "auto"
            and (decision.strategy in ("council", "multi_agent") or decision.category == "code" or (decision.effort == "high" and decision.category == "reasoning"))
        ))
        if decision.category == "code" and not isinstance(history[-1]["content"], list) and (not active_persona or active_persona["handle"] != "@dsa-tutor"):
            history = agents.append_to_last_user(history, agents.CODE_NOTE)
        if prep.get("has_pdf") and not prep.get("wants_project") and not isinstance(history[-1]["content"], list):
            history = agents.append_to_last_user(history, agents.PDF_ANALYSIS_NOTE)
        plan_task = prep.get("plan_task")
        if plan_task is not None and not plan_first:
            plan_task.cancel()  # the Decider judged the request easy: drop the speculative blueprint
            plan_task = None
        pipeline_names = None
        if pipeline:
            registry = await live_registry()
            executors = list(candidates)
            if not isinstance(history[-1]["content"], list):
                # The Decider's pick leads; the specialist list is only the fallback behind it.
                extra_ids = ["ollama-qwen2.5-coder-7b"] if req.agent_mode == "offline" else ["groq-gpt-oss-120b", "groq-qwen3.8-27b", "ollama-qwen2.5-coder-7b"]
                executors += [s for s in pick_specs(registry, extra_ids)
                              if s.id not in {e.id for e in executors}]
            # Fallbacks only: slow models go last, so a rate limit does not send the request to a 550B model first.
            if len(executors) > 2:
                executors = [executors[0]] + sorted(executors[1:], key=lambda m: m.speed == "slow")
            yield step("pipeline", "running", "3. Multi-Model Pipeline", "Architect plans, then Executor writes the answer")
            if plan_first and (plan_task is not None or prep.get("planners")):
                yield step("architect", "running", "3a. Architect", "Writing a technical blueprint")
                started = time.monotonic()
                try:
                    if plan_task is not None:
                        arch_spec, blueprint, _ = await plan_task
                        ms = round((time.monotonic() - prep.get("plan_started", started)) * 1000)  # it ran during routing
                    else:
                        arch_spec, blueprint, _ = await agents.architect_blueprint(prep["planners"], history)
                    ms = round((time.monotonic() - started) * 1000)
                    yield step("architect", "done", "3a. Architect", f"{arch_spec.name} wrote the blueprint",
                               model_used=arch_spec.name, duration_ms=ms, content=blueprint)
                    history = agents.append_to_last_user(history, agents.blueprint_note(blueprint))
                    pipeline_names = arch_spec.name
                except Exception:
                    yield step("architect", "warn", "3a. Architect",
                               "Architect unavailable, so the Executor works alone")
            candidates = executors or candidates

        # ---- 3b. Multi-file Project Builder / Hackathon Mode (Persistent Workspace + Contract + Tests)
        if prep.get("wants_project"):
            if plan_task is not None:
                plan_task.cancel()
                plan_task = None
            registry = await live_registry()
            executors = list(candidates)
            extra_ids = (
                ["ollama-qwen2.5-coder-7b"]
                if is_offline
                else ["nim-minimax-m3.1-flash", "gemini-3.5-flash-lite", "groq-gpt-oss-120b", "groq-qwen3.8-27b", "ollama-qwen2.5-coder-7b"]
            )
            executors += [s for s in pick_specs(registry, extra_ids) if s.id not in {e.id for e in executors}]
            if len(executors) > 2:
                executors = [executors[0]] + sorted(executors[1:], key=lambda m: m.speed == "slow")

            existing_files = workspace.list_files(cid)
            existing_map = {f["path"]: f["content"] for f in existing_files}
            if existing_files:
                workspace.create_snapshot(cid)
            is_hackathon = prep.get("is_hackathon", False)
            wants_rebuild = bool(re.search(r"\b(from scratch|rebuild|start over|new project)\b", text, re.I))

            # ---- Fast Path: Aider-style SEARCH/REPLACE + Repo Map on follow-up edits
            if existing_files and not is_hackathon and not wants_rebuild:
                yield step("edit-plan", "running", "3a. Repo Map & Targeted Edit",
                           f"Mapping {len(existing_files)} workspace files and applying SEARCH/REPLACE")
                estart = time.monotonic()
                repo_map = workspace.build_repo_map(cid)
                rel_files = agents.pick_relevant_files(text, existing_files, limit=2)
                rel_block = "\n\n".join(
                    f"### {rf['path']}\n```{rf['language']}\n{rf['content'][:5000]}\n```"
                    for rf in rel_files
                )
                edit_prompt = agents.EDIT_FOLLOWUP_INSTRUCTIONS.format(
                    repo_map=repo_map, relevant_files=rel_block, user_request=text
                )
                try:
                    fspec, raw_edit, fatts = await run_with_failover(
                        executors, [{"role": "user", "content": edit_prompt}], "medium"
                    )
                    sr_list = workspace.parse_search_replace_blocks(raw_edit)
                    touched_paths: list[str] = []
                    revised_files: list[dict] = []
                    changed_files: list[dict] = []

                    for sr in sr_list:
                        before_content = existing_map.get(sr["path"], "")
                        res_sr = workspace.apply_search_replace(cid, sr["path"], sr["blocks"])
                        if res_sr["ok"]:
                            touched_paths.append(res_sr["path"])
                            revised_files.append({
                                "path": res_sr["path"],
                                "language": res_sr["path"].rsplit(".", 1)[-1],
                                "content": res_sr["content"],
                            })
                            changed_files.append({"path": res_sr["path"], "before": before_content, "after": res_sr["content"]})
                        else:
                            # Fallback to full-file rewrite for this single file if SEARCH block missed
                            orig = existing_map.get(sr["path"], "")
                            rw_prompt = (
                                f"Rewrite `{sr['path']}` completely to satisfy: {text}\n\n"
                                f"Original:\n```\n{orig[:5000]}\n```\nOutput ONLY the complete file in one fenced code block."
                            )
                            _, rw_raw, rw_atts = await run_with_failover(
                                executors, [{"role": "user", "content": rw_prompt}], "medium"
                            )
                            fatts.extend(rw_atts)
                            fm = re.search(r"```([^\r\n]*)\r?\n(.*?)```", rw_raw, re.S)
                            rw_code = (fm.group(2) if fm else rw_raw).strip()
                            gf = {"path": sr["path"], "language": sr["path"].rsplit(".", 1)[-1], "content": rw_code}
                            workspace.write_files(cid, [gf])
                            touched_paths.append(sr["path"])
                            revised_files.append(gf)
                            changed_files.append({"path": sr["path"], "before": orig, "after": rw_code})

                    # Also handle any brand-new `### File:` blocks
                    new_file_re = re.compile(r"^###\s+File:\s*`?([^\r\n`]+?)`?\s*\r?\n```([^\r\n]*)\r?\n(.*?)```", re.M | re.S)
                    for nm in new_file_re.finditer(raw_edit):
                        npath = nm.group(1).strip()
                        if npath in {r["path"] for r in revised_files}:
                            continue
                        nlang = nm.group(2).strip() or npath.rsplit(".", 1)[-1]
                        ncode = nm.group(3).strip()
                        gf = {"path": npath, "language": nlang, "content": ncode}
                        workspace.write_files(cid, [gf])
                        touched_paths.append(npath)
                        revised_files.append(gf)

                    if touched_paths:
                        ems = round((time.monotonic() - estart) * 1000)
                        yield step("edit-plan", "done", "3a. Repo Map & Targeted Edit",
                                   f"Updated {', '.join(touched_paths)}", model_used=fspec.name, duration_ms=ems)
                        yield sse("route", {**route_info(decision, fspec, cid), "failover_attempts": fatts})
                        yield sse("token", {"text": raw_edit})

                        # Fast-path verifier: skip unittest if only .md/.css/.html were edited.
                        needs_py = any(p.lower().endswith(".py") for p in touched_paths)
                        needs_js = any(p.lower().endswith(".js") for p in touched_paths)
                        if needs_py or needs_js:
                            vstart = time.monotonic()
                            yield step("project-verify", "running", "3c. Project Verifier", "Verifying edited code & tests")
                            if needs_py:
                                await asyncio.to_thread(workspace.verify_python_files, cid)
                                tres = await asyncio.to_thread(workspace.run_python_tests, cid)
                            else:
                                tres = {"ran": False, "passed": True}
                            if needs_js:
                                await asyncio.to_thread(workspace.verify_js_files, cid)
                            vms = round((time.monotonic() - vstart) * 1000)
                            yield step("project-verify", "done" if tres["passed"] else "warn", "3c. Project Verifier",
                                       "Verified edited files" + (f" · tests {'passed' if tres['passed'] else 'failed'}" if tres["ran"] else ""),
                                       duration_ms=vms)

                        all_files = workspace.list_files(cid)
                        total = round((time.monotonic() - t0) * 1000)
                        ttft_ms = total
                        project_meta = {"project_name": "workspace", "files": all_files, "changed_files": changed_files}
                        info = route_info(decision, fspec, cid)
                        db.add_message(cid, "assistant", raw_edit, {
                            **info, "attempts": fatts, "latency_ms": total, "ttft_ms": ttft_ms,
                            "steps": list(steps), "sources": [], "project": project_meta,
                        })
                        yield sse("done", {
                            "conversation_id": cid, "model_id": fspec.id, "latency_ms": total,
                            "ttft_ms": ttft_ms, "attempts": fatts, "chars": len(raw_edit),
                            "sources": [], "project": project_meta,
                        })
                        return
                except Exception as exc:
                    yield step("edit-plan", "warn", "3a. Repo Map & Targeted Edit",
                               f"Targeted edit fell back to full planner ({type(exc).__name__})")

            yield step("architect", "running", "3a. Project Architect",
                       "Extracting Hackathon Spec & Contract" if is_hackathon else "Planning project structure and files")
            started = time.monotonic()
            plan = None
            try:
                reg = await live_registry()
                arch_pool = pick_specs(reg, ["step-5-preview", "kimi-k3.1-pro", "glm-5.3-flash", "groq-gpt-oss-120b", "nim-minimax-m3.1-flash", "gemini-3.5-flash-lite"])
                for s in (prep.get("planners") or executors):
                    if s.id not in {a.id for a in arch_pool}:
                        arch_pool.append(s)
                arch_spec, plan, _ = await agents.project_plan(
                    arch_pool,
                    history,
                    existing_files=existing_files,
                    hackathon=is_hackathon,
                )
                ms = round((time.monotonic() - started) * 1000)
                yield step("architect", "done", "3a. Project Architect",
                           f"{arch_spec.name} planned {len(plan['files'])} files for {plan['project_name']}",
                           model_used=arch_spec.name, duration_ms=ms)
            except Exception as exc:
                yield step("architect", "warn", "3a. Project Architect",
                           f"Project planner unavailable ({type(exc).__name__}); falling back to standard generation")

            if plan:
                manifest = "\n".join(f"- {f['path']} ({f.get('action', 'create')}): {f['purpose']}" for f in plan["files"])
                api_contract_str = json.dumps(plan.get("api_contract", "none"), ensure_ascii=False)[:1500]
                tech_strategy_str = plan.get("technical_strategy") or "(standard best-practice architecture)"
                state_machine_str = json.dumps(plan.get("state_machine") or {}, ensure_ascii=False)[:1200]
                failure_modes_str = "\n".join(f"- {e}" for e in (plan.get("failure_modes_to_prevent") or plan.get("edge_cases") or [])) or "(standard input validation)"
                ux_standards_str = "\n".join(f"- {u}" for u in (plan.get("ux_standards") or [])) or "(clean responsive UI, inline error banners, realistic data)"
                intro = f"Building **{plan['project_name']}** ({len(plan['files'])} files):\n\n"
                yield sse("token", {"text": intro})
                pieces: list[str] = [intro]
                generated_files: list[dict] = []
                prior_summaries: list[str] = [
                    agents.summarize_file_interface(ef["path"], ef["content"])
                    for ef in existing_files
                    if ef["path"] not in {pf["path"] for pf in plan["files"]}
                ]
                attempts_all: list[dict] = []
                answered_by = None
                ttft_ms = None

                core_items = [(i, it) for i, it in enumerate(plan["files"]) if agents.is_core_file(it["path"])]
                parallel_items = [(i, it) for i, it in enumerate(plan["files"]) if not agents.is_core_file(it["path"])]

                def _build_file_prompt(fpath: str, fpurpose: str) -> str:
                    existing_block = ""
                    if fpath in existing_map:
                        existing_block = f"Existing content of `{fpath}` to update:\n```\n{existing_map[fpath][:4000]}\n```\n\n"
                    return agents.PROJECT_FILE_INSTRUCTIONS.format(
                        project_name=plan["project_name"],
                        stack=plan.get("stack", "web"),
                        technical_strategy=tech_strategy_str,
                        state_machine=state_machine_str,
                        failure_modes_to_prevent=failure_modes_str,
                        ux_standards=ux_standards_str,
                        api_contract=api_contract_str,
                        manifest=manifest,
                        prior_interfaces="\n".join(prior_summaries) or "(none yet)",
                        existing_block=existing_block,
                        path=fpath,
                        purpose=fpurpose,
                    )

                # Phase 1: Core logic files sequentially
                for idx, item in core_items:
                    fpath, fpurpose = item["path"], item["purpose"]
                    yield step(f"file-{idx}", "running", "3b. Project Builder",
                               f"Generating {fpath} ({idx + 1}/{len(plan['files'])})")
                    fstart = time.monotonic()
                    try:
                        fspec, raw_file, fatts = await agents.generate_one_project_file(
                            executors, history, _build_file_prompt(fpath, fpurpose), fpath, rotate_idx=0
                        )
                        attempts_all.extend(fatts)
                        answered_by = fspec
                        if ttft_ms is None:
                            ttft_ms = round((time.monotonic() - t0) * 1000)
                        fence_m = re.search(r"```([^\r\n]*)\r?\n(.*?)```", raw_file, re.S)
                        lang = (fence_m.group(1).strip() if fence_m else "") or fpath.rsplit(".", 1)[-1]
                        code = (fence_m.group(2) if fence_m else raw_file).strip()
                        gf = {"path": fpath, "language": lang, "content": code}
                        workspace.write_files(cid, [gf])
                        prior_summaries.append(agents.summarize_file_interface(fpath, code))
                        chunk = f"### File: {fpath}\n\n```{lang}\n{code}\n```\n\n"
                        pieces.append(chunk)
                        generated_files.append(gf)
                        yield sse("route", {**route_info(decision, fspec, cid), "failover_attempts": list(attempts_all)})
                        yield sse("token", {"text": chunk})
                        fms = round((time.monotonic() - fstart) * 1000)
                        yield step(f"file-{idx}", "done", "3b. Project Builder",
                                   f"Generated {fpath}", model_used=fspec.name, duration_ms=fms)
                    except AllModelsFailed as exc:
                        attempts_all.extend(exc.attempts)
                        yield step(f"file-{idx}", "warn", "3b. Project Builder", f"Failed to generate {fpath}")

                # Phase 2: Independent files concurrently via asyncio.gather (max concurrency = 3) across providers
                if parallel_items:
                    sem = asyncio.Semaphore(3)
                    for idx, item in parallel_items:
                        yield step(f"file-{idx}", "running", "3b. Project Builder",
                                   f"Generating {item['path']} in parallel ({idx + 1}/{len(plan['files'])})")

                    async def _gen_par(idx: int, item: dict):
                        fpath, fpurpose = item["path"], item["purpose"]
                        pstart = time.monotonic()
                        async with sem:
                            try:
                                fspec, raw_file, fatts = await agents.generate_one_project_file(
                                    executors, history, _build_file_prompt(fpath, fpurpose), fpath, rotate_idx=idx
                                )
                                return idx, fpath, fspec, raw_file, fatts, round((time.monotonic() - pstart) * 1000), None
                            except AllModelsFailed as exc:
                                return idx, fpath, None, "", exc.attempts, round((time.monotonic() - pstart) * 1000), exc

                    par_results = await asyncio.gather(*[_gen_par(i, it) for i, it in parallel_items])
                    for idx, fpath, fspec, raw_file, fatts, fms, err in par_results:
                        attempts_all.extend(fatts)
                        if err or fspec is None:
                            yield step(f"file-{idx}", "warn", "3b. Project Builder", f"Failed to generate {fpath}")
                            continue
                        answered_by = answered_by or fspec
                        if ttft_ms is None:
                            ttft_ms = round((time.monotonic() - t0) * 1000)
                        fence_m = re.search(r"```([^\r\n]*)\r?\n(.*?)```", raw_file, re.S)
                        lang = (fence_m.group(1).strip() if fence_m else "") or fpath.rsplit(".", 1)[-1]
                        code = (fence_m.group(2) if fence_m else raw_file).strip()
                        gf = {"path": fpath, "language": lang, "content": code}
                        workspace.write_files(cid, [gf])
                        chunk = f"### File: {fpath}\n\n```{lang}\n{code}\n```\n\n"
                        pieces.append(chunk)
                        generated_files.append(gf)
                        yield sse("route", {**route_info(decision, fspec, cid), "failover_attempts": list(attempts_all)})
                        yield sse("token", {"text": chunk})
                        yield step(f"file-{idx}", "done", "3b. Project Builder",
                                   f"Generated {fpath}", model_used=fspec.name, duration_ms=fms)

                # Step C: Verifier — run py_compile, node --check, and unittest/pytest in the persistent workspace.
                if generated_files:
                    yield step("project-verify", "running", "3c. Project Verifier",
                               "Running syntax checks (py_compile / node --check) and unit tests")
                    vstart = time.monotonic()
                    revised_any = False

                    syntax_failures = (
                        await asyncio.to_thread(workspace.verify_python_files, cid)
                        + await asyncio.to_thread(workspace.verify_js_files, cid)
                        + await asyncio.to_thread(workspace.verify_cross_file_contracts, cid)
                    )
                    for fail in syntax_failures:
                        fpath, err = fail["path"], fail["error"]
                        cur = next((g for g in generated_files if g["path"] == fpath), None)
                        if not cur:
                            continue
                        html_ctx = "\n\n".join(
                            f"HTML (`{g['path']}`):\n```html\n{g['content'][:3000]}\n```"
                            for g in generated_files if g["path"].lower().endswith((".html", ".htm")) and g["path"] != fpath
                        )
                        fix_prompt = (
                            f"Fix the issue in `{fpath}`:\n{err}\n\n"
                            + (f"{html_ctx}\n\n" if html_ctx else "")
                            + f"Original code:\n```{cur['language']}\n{cur['content']}\n```\n"
                            "Output ONLY the complete fixed file inside a single fenced code block."
                        )
                        try:
                            fspec, raw_fix, fatts = await run_with_failover(
                                executors, [{"role": "user", "content": fix_prompt}], "medium"
                            )
                            attempts_all.extend(fatts)
                            fm = re.search(r"```(?:[^\r\n]*)\r?\n(.*?)```", raw_fix, re.S)
                            fixed_code = (fm.group(1) if fm else raw_fix).strip()
                            cur["content"] = fixed_code
                            workspace.write_files(cid, [cur])
                            revised_any = True
                            fix_chunk = f"### File: {fpath}\n\n```{cur['language']}\n{fixed_code}\n```\n\n"
                            pieces.append(fix_chunk)
                            yield sse("token", {"text": fix_chunk})
                        except Exception:
                            pass

                    test_res = await asyncio.to_thread(workspace.run_python_tests, cid)
                    if test_res["ran"] and not test_res["passed"]:
                        yield step("project-verify", "warn", "3c. Project Verifier",
                                   f"Unit tests failed; auto-revising once: {test_res['output'][:180]}")
                        target_gf = next(
                            (g for g in generated_files if g["path"].endswith(".py") and "test_" not in g["path"]),
                            generated_files[0],
                        )
                        test_gf = next((g for g in generated_files if "test_" in g["path"] and g["path"].endswith(".py")), None)
                        test_ctx = f"\n\nTest file (`{test_gf['path']}`):\n```python\n{test_gf['content'][:2500]}\n```" if test_gf else ""
                        tfix_prompt = (
                            f"Unit tests in the workspace failed with:\n{test_res['output']}{test_ctx}\n\n"
                            f"Fix `{target_gf['path']}` so all tests pass:\n```python\n{target_gf['content']}\n```\n"
                            "Output ONLY the complete fixed file inside a single ```python block."
                        )
                        try:
                            fspec, raw_fix, fatts = await run_with_failover(
                                executors, [{"role": "user", "content": tfix_prompt}], "medium"
                            )
                            attempts_all.extend(fatts)
                            fm = re.search(r"```(?:python|py)?\r?\n(.*?)```", raw_fix, re.S)
                            fixed_code = (fm.group(1) if fm else raw_fix).strip()
                            target_gf["content"] = fixed_code
                            workspace.write_files(cid, [target_gf])
                            revised_any = True
                            test_res = await asyncio.to_thread(workspace.run_python_tests, cid)
                        except Exception:
                            pass

                    vms = round((time.monotonic() - vstart) * 1000)
                    test_note = (
                        f" · tests {'passed' if test_res['passed'] else 'failed'}" if test_res["ran"] else ""
                    )
                    yield step("project-verify", "done" if test_res["passed"] else "warn", "3c. Project Verifier",
                               f"Verified workspace{test_note}" + (" (auto-revised)" if revised_any else ""),
                               duration_ms=vms)

                    # Step D: 3d. Semantic Audit — Adversarial Cross-Model Critic Loop
                    if not is_offline:
                        yield step("semantic-audit", "running", "3d. Semantic Audit",
                                   "Auditing state machine, UX craft, and cross-file contracts")
                        astart = time.monotonic()
                        audit_pool = pick_specs(reg, ["groq-gpt-oss-120b", "groq-qwen3.8-27b", "gemini-3.5-flash-lite", "nim-qwen4-35b-a3b", "nim-minimax-m3.1-flash"])
                        for s in executors:
                            if s.id not in {a.id for a in audit_pool}:
                                audit_pool.append(s)
                        ws_files_now = workspace.list_files(cid)
                        audit_spec, audit_res, audit_atts = await agents.semantic_audit_project(
                            audit_pool, text, plan, ws_files_now,
                            executor_model_id=answered_by.id if answered_by else None,
                        )
                        attempts_all.extend(audit_atts)
                        bugs = audit_res.get("critical_bugs") or []
                        if audit_res.get("verdict") == "needs_fix" and bugs:
                            bug_text = "\n".join(
                                f"- `{b['file']}`: {b['issue']} -> Fix: {b.get('fix_instruction', '')}"
                                for b in bugs
                            )
                            bug_paths = list(dict.fromkeys(b["file"] for b in bugs))[:4]
                            ws_map = {f["path"]: f["content"] for f in ws_files_now}
                            rel_block = "\n\n".join(
                                f"### {bp}\n```\n{ws_map.get(bp, '')[:5000]}\n```"
                                for bp in bug_paths if bp in ws_map
                            )
                            repair_prompt = agents.EDIT_FOLLOWUP_INSTRUCTIONS.format(
                                repo_map=workspace.build_repo_map(cid),
                                relevant_files=rel_block,
                                user_request=f"Fix these critical bugs found by the Semantic Audit:\n{bug_text}",
                            )
                            fixed_files: list[str] = []
                            try:
                                _, raw_rep, ratts = await run_with_failover(
                                    executors, [{"role": "user", "content": repair_prompt}], "medium"
                                )
                                attempts_all.extend(ratts)
                                for sr in workspace.parse_search_replace_blocks(raw_rep):
                                    res_sr = workspace.apply_search_replace(cid, sr["path"], sr["blocks"])
                                    if res_sr["ok"]:
                                        fixed_files.append(res_sr["path"])
                                if not fixed_files:
                                    # Fallback: single-file rewrite for top flagged files when SEARCH/REPLACE missed
                                    for bp in bug_paths[:2]:
                                        if bp not in ws_map:
                                            continue
                                        bp_bugs = "; ".join(b["issue"] for b in bugs if b["file"] == bp)
                                        rw_p = (
                                            f"Fix `{bp}` to resolve: {bp_bugs}\n\n"
                                            f"Current `{bp}`:\n```\n{ws_map[bp][:6000]}\n```\n"
                                            "Output ONLY the complete fixed file inside one fenced code block."
                                        )
                                        _, rw_raw, rw_atts = await run_with_failover(
                                            executors, [{"role": "user", "content": rw_p}], "medium"
                                        )
                                        attempts_all.extend(rw_atts)
                                        fm = re.search(r"```(?:[^\r\n]*)\r?\n(.*?)```", rw_raw, re.S)
                                        rw_code = (fm.group(1) if fm else rw_raw).strip()
                                        if rw_code:
                                            workspace.write_files(cid, [{"path": bp, "language": bp.rsplit(".", 1)[-1], "content": rw_code}])
                                            fixed_files.append(bp)
                                if fixed_files:
                                    await asyncio.to_thread(workspace.verify_python_files, cid)
                                    await asyncio.to_thread(workspace.verify_js_files, cid)
                            except Exception:
                                pass
                            ams = round((time.monotonic() - astart) * 1000)
                            if fixed_files:
                                yield step("semantic-audit", "done", "3d. Semantic Audit",
                                           f"Critic caught {len(bugs)} logic bug(s) -> auto-fixed {', '.join(fixed_files)}",
                                           model_used=audit_spec.name if audit_spec else None, duration_ms=ams)
                            else:
                                yield step("semantic-audit", "warn", "3d. Semantic Audit",
                                           f"Critic flagged {len(bugs)} issue(s) ({'; '.join(b['issue'][:50] for b in bugs[:2])})",
                                           model_used=audit_spec.name if audit_spec else None, duration_ms=ams)
                        else:
                            ams = round((time.monotonic() - astart) * 1000)
                            yield step("semantic-audit", "done", "3d. Semantic Audit",
                                       "Passed cross-model state-machine & UX audit",
                                       model_used=audit_spec.name if audit_spec else None, duration_ms=ams)

                if answered_by is not None and generated_files:
                    all_files = workspace.list_files(cid)
                    content = "".join(pieces)
                    total = round((time.monotonic() - t0) * 1000)
                    sources_out = [{"title": s["title"], "url": s["href"], "href": s["href"]} for s in sources]
                    project_meta = {"project_name": plan["project_name"], "files": all_files}
                    info = route_info(decision, answered_by, cid)
                    db.add_message(cid, "assistant", content, {
                        **info, "attempts": attempts_all, "latency_ms": total, "ttft_ms": ttft_ms,
                        "steps": list(steps), "sources": sources_out, "project": project_meta,
                    })
                    yield sse("done", {
                        "conversation_id": cid, "model_id": answered_by.id, "latency_ms": total,
                        "ttft_ms": ttft_ms, "attempts": attempts_all, "chars": len(content),
                        "sources": sources_out, "project": project_meta,
                    })
                    return

        # ---- 4. stream the answer, failing over only before the first token
        if not ran_council:
            for idx, spec in enumerate(candidates):
                if is_cooled_down(spec.id):
                    attempts.append({"model": spec.id, "status": "cooldown_skipped", "latency_ms": 0})
                    continue
                yield sse("route", {**route_info(decision, spec, cid), "failover_attempts": list(attempts)})
                started = time.monotonic()
                try:
                    async for delta in stream_model(spec, history, decision.effort):
                        if ttft_ms is None:
                            ttft_ms = round((time.monotonic() - t0) * 1000)
                        pieces.append(delta)
                        yield sse("token", {"text": delta})
                    latency = round((time.monotonic() - started) * 1000)
                    if not "".join(pieces).strip():
                        raise RuntimeError("Model returned empty content")
                    db.record_usage(spec.id, "ok", latency)
                    attempts.append({"model": spec.id, "status": "ok", "latency_ms": latency})
                    answered_by = spec
                    break
                except Exception as exc:
                    status = classify_error(exc)
                    mark_cooldown(spec.id, status)
                    db.record_usage(spec.id, status, None, str(exc))
                    attempts.append({"model": spec.id, "status": status, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                    if pieces:
                        yield sse("error", {"message": "Stream interrupted after output started", "attempts": attempts})
                        return
                    nxt = candidates[idx + 1] if idx + 1 < len(candidates) else None
                    tail = f", trying {nxt.name}" if nxt else ""
                    yield step(f"failover-{idx}", "warn", "4. Verification / Failover",
                               f"{spec.name} failed ({status}){tail}", model_used=spec.name)

            if answered_by is None:
                yield sse("error", {"message": "All models failed", "attempts": attempts})
                return

            content = "".join(pieces)
            total = round((time.monotonic() - t0) * 1000)
            if pipeline:
                yield step("pipeline", "done", "3. Multi-Model Pipeline",
                           (f"Architect ({pipeline_names})" if pipeline_names else "Architect skipped (easy request), Executor worked alone") + f" → Executor ({answered_by.name})",
                           model_used=answered_by.name, duration_ms=total)

        # ---- 4b. Verification: run code in the sandbox, then the Critic. A failure triggers one revision.
        is_code = decision.category == "code"
        if is_code or (decision.effort == "high" and decision.category == "reasoning"):
            verdict_result = None
            if is_code and sandbox.ENABLED:
                blocks = sandbox.extract_blocks(content)
                if blocks:
                    yield step("sandbox", "running", "4. Verification / Failover",
                               f"Running {len(blocks)} Python block(s) in the sandbox")
                    results = [await asyncio.to_thread(sandbox.run_python, sandbox.combine_blocks(blocks))]  # one program: later blocks can use earlier definitions
                    failed = [r for r in results if r["status"] == "fail"]
                    ran = [r for r in results if r["status"] == "pass"]
                    if failed:
                        verdict_result = {"verdict": "fail", "issues": "the code fails when run: " + failed[0]["reason"]}
                        yield step("sandbox", "warn", "4. Verification / Failover",
                                   f"Sandbox run failed: {failed[0]['reason']}")
                    elif ran:
                        shown = ran[-1]["output"].splitlines()[-1:] or ["(no output)"]
                        yield step("sandbox", "done", "4. Verification / Failover",
                                   f"{len(ran)} block(s) ran cleanly. Last output line: {shown[0][:160]}")
                    else:
                        yield step("sandbox", "warn", "4. Verification / Failover",
                                   f"Sandbox skipped: {results[0]['reason']}")
                else:
                    yield step("sandbox", "warn", "4. Verification / Failover",
                               "No Python code blocks to run")
            if verdict_result is None and not is_offline:
                critic = pick_specs(await live_registry(), ["groq-gpt-oss-20b"])
                if critic:
                    yield step("verify", "running", "4. Verification / Failover", f"Critic Agent ({critic[0].name}) checking the answer")
                    started = time.monotonic()
                    try:
                        verdict_result = await agents.critic_check(critic[0], text, content)
                        ms = round((time.monotonic() - started) * 1000)
                        if verdict_result["verdict"] == "pass":
                            yield step("verify", "done", "4. Verification / Failover", "Verified by Critic Agent",
                                       model_used=critic[0].name, duration_ms=ms)
                        elif verdict_result["verdict"] == "fail":
                            yield step("verify", "warn", "4. Verification / Failover",
                                       f"Critic flagged issues: {verdict_result['issues'] or 'see the answer'}",
                                       model_used=critic[0].name, duration_ms=ms)
                        else:
                            yield step("verify", "warn", "4. Verification / Failover", "Critic gave no clear verdict",
                                       model_used=critic[0].name, duration_ms=ms)
                    except Exception:
                        verdict_result = None
                        yield step("verify", "warn", "4. Verification / Failover", "Critic unavailable, so the answer is unchecked")
            if verdict_result and verdict_result["verdict"] == "fail":
                # Revise once: the Executor rewrites the answer with the issue, streamed as an appended section.
                issues = verdict_result["issues"] or "the answer has errors; check the logic and syntax"
                revise_msgs = [*history, {"role": "assistant", "content": content},
                               {"role": "user", "content": agents.REVISE_INSTRUCTIONS.format(issues=issues)}]
                yield step("revise", "running", "4. Verification / Failover", f"{answered_by.name} revising the answer")
                revised: list[str] = []
                rstart = time.monotonic()
                try:
                    yield sse("token", {"text": "\n\n---\n**Revised after Critic check**\n\n"})
                    async for delta in stream_model(answered_by, revise_msgs, decision.effort):
                        revised.append(delta)
                        yield sse("token", {"text": delta})
                    rms = round((time.monotonic() - rstart) * 1000)
                    new_text = "".join(revised).strip()
                    if new_text:
                        content = content + "\n\n---\n**Revised after Critic check**\n\n" + new_text
                        yield step("revise", "done", "4. Verification / Failover", "Revision written",
                                   model_used=answered_by.name, duration_ms=rms)
                except Exception as exc:
                    yield step("revise", "warn", "4. Verification / Failover",
                               f"Revision failed ({type(exc).__name__}); the first answer stands")

        # ---- 5. save and finish
        sources_out = [{"title": s["title"], "url": s["href"], "href": s["href"]} for s in sources]
        steps_final = list(steps)
        info = route_info(decision, answered_by, cid)
        db.add_message(cid, "assistant", content, {
            **info, "attempts": attempts, "latency_ms": total, "ttft_ms": ttft_ms,
            "steps": steps_final, "sources": sources_out,
        })
        yield sse("done", {
            "conversation_id": cid,
            "model_id": answered_by.id,
            "latency_ms": total,
            "ttft_ms": ttft_ms,
            "attempts": attempts,
            "chars": len(content),
            "sources": sources_out,
        })

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
