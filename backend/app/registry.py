"""Model registry: the list of connected models and their capabilities."""
import os
from dataclasses import dataclass

from app.config import load_registry_file

OLLAMA_BASE = os.getenv("OLLAMA_API_BASE", "http://localhost:11434").rstrip("/")

SPEED_SCORE = {"fast": 2, "medium": 1, "slow": 0}


@dataclass
class ModelSpec:
    id: str
    name: str
    litellm_model: str
    description: str
    strengths: list[str]
    speed: str
    quality: int
    api_base: str | None = None
    api_key_env: str | None = None
    supports_reasoning_effort: bool = False
    timeout: int = 60  # seconds per request; large models need more
    context_window: int = 8192  # tokens; used to keep too-large documents away from small-context models
    kind: str = "chat"  # chat | image | image_edit | video. Only chat models ever join the chat pool.
    adapter: str | None = None  # how media models are called (see app/media.py)
    endpoint: str | None = None  # URL or Gradio Space id for media models
    enabled: bool = True  # set false for a model the account has not enabled yet
    supports_image_input: bool = False  # media model can take an attached image (image-to-video, editing)
    requires_image_input: bool = False  # media model only works with an attached image

    @property
    def available(self) -> bool:
        """Enabled, and its API key is set (local and keyless models need no key)."""
        if not self.enabled:
            return False
        if self.api_key_env is None:
            return True
        return bool(os.getenv(self.api_key_env))

    @property
    def provider(self) -> str:
        return self.litellm_model.split("/", 1)[0]

    def to_public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "description": self.description,
            "strengths": self.strengths,
            "speed": self.speed,
            "quality": self.quality,
            "available": self.available,
            "kind": self.kind,
        }


def _size_speed(size_bytes: int) -> str:
    if size_bytes < 3 * 1024**3:
        return "fast"
    if size_bytes < 6 * 1024**3:
        return "medium"
    return "slow"


def discovered_ollama_spec(tag: dict) -> ModelSpec:
    """Build a registry entry for an Ollama model that has no entry in models.yaml."""
    name = tag["name"]
    details = tag.get("details", {})
    caps = tag.get("capabilities", [])
    strengths = ["chat"]
    if "vision" in caps:
        strengths.append("vision")
    if "thinking" in caps:
        strengths.append("reasoning")
    if "coder" in name:
        strengths.append("code")
    return ModelSpec(
        id="ollama-" + name.replace(":", "-").replace("/", "-").replace(".", "-"),
        name=f"{name} (local, discovered)",
        litellm_model=f"ollama/{name}",
        description=(
            f"Locally installed Ollama model {name} ({details.get('parameter_size', 'unknown size')}, "
            f"{details.get('quantization_level', 'unknown quantization')}). Auto-discovered, so no hand-written "
            "description yet. Add an entry to models.yaml to improve routing."
        ),
        strengths=strengths,
        speed=_size_speed(tag.get("size", 0)),
        quality=2,
        api_base=OLLAMA_BASE,
        api_key_env=None,
    )


class Registry:
    def __init__(self, specs: list[ModelSpec]):
        self._specs = {s.id: s for s in specs}

    @classmethod
    def load(cls) -> "Registry":
        return cls([ModelSpec(**m) for m in load_registry_file()])

    def with_discovered(self, ollama_tags: list[dict]) -> "Registry":
        """Return a new registry plus any installed Ollama models not already listed in models.yaml.

        Ollama can list the same weights under two names (e.g. qwen2.5-coder:7b and :latest share a digest),
        so models with an already-seen digest are skipped.
        """
        known = {s.litellm_model.removeprefix("ollama/") for s in self._specs.values() if s.provider == "ollama"}
        by_name = {t["name"]: t for t in ollama_tags}
        seen_digests = {by_name[n]["digest"] for n in known if n in by_name}
        extra = []
        for tag in ollama_tags:
            if tag["name"] in known or tag.get("digest") in seen_digests:
                continue
            seen_digests.add(tag.get("digest"))
            extra.append(discovered_ollama_spec(tag))
        return Registry(self.all() + extra)

    def provider_names(self) -> list[str]:
        return sorted({s.provider for s in self._specs.values()})

    def all(self) -> list[ModelSpec]:
        return list(self._specs.values())

    def available(self) -> list[ModelSpec]:
        """Available chat models. Media models are never chat candidates."""
        return [s for s in self._specs.values() if s.kind == "chat" and s.available]

    def media_pool(self, kind: str, has_image: bool) -> list[ModelSpec]:
        """Available media models of one kind that can work with this request's inputs."""
        out = []
        for s in self._specs.values():
            if s.kind != kind or not s.available:
                continue
            if has_image and not s.supports_image_input:
                continue
            if not has_image and s.requires_image_input:
                continue
            out.append(s)
        return out

    def get(self, model_id: str) -> ModelSpec | None:
        return self._specs.get(model_id)
