"""Media generation: image and video adapters, file storage, and the image-to-prompt step.

Every adapter takes a registry ModelSpec and returns (bytes, extension). Errors raise MediaError,
so the caller can fail over to the next model in the Mediator's ranking.
"""
import asyncio
import base64
import os
import re
import tempfile
import uuid
from pathlib import Path

import httpx

from app.config import BACKEND_DIR
from app.providers import call_model, run_with_failover
from app.registry import ModelSpec

MEDIA_DIR = BACKEND_DIR / "media"
MEDIA_DIR.mkdir(exist_ok=True)
MEDIA_NAME = re.compile(r"^[a-f0-9]{32}\.(jpg|png|mp4)$")  # every saved file is one of these


class MediaError(Exception):
    pass


def decode_data_url(data_url: str) -> bytes:
    if ";base64," not in data_url:
        raise MediaError("attachment is not a base64 data URL")
    return base64.b64decode(data_url.split(";base64,", 1)[1])


def _sniff_image(raw: bytes) -> str:
    if raw[:3] == b"\xff\xd8\xff":
        return "jpg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    raise MediaError("generator did not return a JPEG or PNG image")


async def _nvidia_post(spec: ModelSpec, body: dict) -> dict:
    key = os.getenv(spec.api_key_env or "")
    if not key:
        raise MediaError(f"{spec.api_key_env} is not set")
    async with httpx.AsyncClient(timeout=spec.timeout) as client:
        res = await client.post(spec.endpoint, json=body,
                                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    if res.status_code != 200:
        raise MediaError(f"HTTP {res.status_code}: {res.text[:160]}")
    return res.json()


async def nvidia_flux(spec: ModelSpec, prompt: str, image: bytes | None = None) -> tuple[bytes, str]:
    data = await _nvidia_post(spec, {"prompt": prompt, "width": 512, "height": 512, "steps": 4})
    artifacts = data.get("artifacts") or []
    if not artifacts or not artifacts[0].get("base64"):
        raise MediaError("no image in response")
    raw = base64.b64decode(artifacts[0]["base64"])
    return raw, _sniff_image(raw)


async def nvidia_cosmos(spec: ModelSpec, prompt: str, image: bytes | None = None) -> tuple[bytes, str]:
    if spec.kind == "video":
        body = {"model_mode": "text2video", "prompt": prompt, "resolution": "480_16_9",
                "num_frames": 25, "num_inference_steps": 35, "fps": 24}
        data = await _nvidia_post(spec, body)
        video = data.get("b64_video") or data.get("video")
        if not video:
            raise MediaError("no video in response")
        return base64.b64decode(video), "mp4"
    data = await _nvidia_post(spec, {"model_mode": "text2image", "prompt": prompt,
                                     "resolution": "480_1_1", "num_inference_steps": 50})
    image_b64 = data.get("b64_image")
    if not image_b64:
        raise MediaError("no image in response")
    raw = base64.b64decode(image_b64)
    return raw, _sniff_image(raw)


I2V_SHORT_SIDE = 512  # target shorter side, in pixels
I2V_MIN_SIDE = 384  # the Space rejects smaller inputs
I2V_MAX_SIDE = 1024  # keeps very wide or tall images from producing huge inputs
I2V_STEP = 32  # both sides must be multiples of 32


def prepare_i2v_image(raw: bytes) -> bytes:
    """Make an upload safe for the Space's image-to-video endpoint.

    Converts to RGB PNG, scales so the shorter side is about 512 px while keeping the aspect ratio,
    and rounds both sides to multiples of 32. The shorter side never drops below 384 px.
    """
    from io import BytesIO
    from PIL import Image

    img = Image.open(BytesIO(raw)).convert("RGB")
    w, h = img.size
    if w < 1 or h < 1:
        raise MediaError("image has no pixels")
    scale = I2V_SHORT_SIDE / min(w, h)
    if max(w, h) * scale > I2V_MAX_SIDE:
        scale = I2V_MAX_SIDE / max(w, h)

    def snap(v: float) -> int:
        return max(I2V_STEP, round(v / I2V_STEP) * I2V_STEP)

    nw, nh = snap(w * scale), snap(h * scale)
    if min(nw, nh) < I2V_MIN_SIDE:  # extreme aspect ratio: lift the shorter side to the minimum
        up = I2V_MIN_SIDE / min(nw, nh)
        nw, nh = snap(nw * up), snap(nh * up)
    out = img.resize((nw, nh), Image.LANCZOS)
    buf = BytesIO()
    out.save(buf, format="PNG")
    return buf.getvalue()


def _gradio_video_sync(space: str, prompt: str, image: bytes | None, seconds: int) -> bytes:
    from gradio_client import Client, handle_file  # imported here: only needed for video

    client = Client(space, verbose=False)
    scenes = dict(s1=prompt, s2=prompt, s3=prompt, s4=prompt)
    if image is not None:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(prepare_i2v_image(image))
            path = f.name
        try:
            out = client.predict(scene_count=1, seconds_per_scene=seconds, resolution=384,
                                 image_file=handle_file(path), base_prompt=prompt, api_name="/_submit_i2v", **scenes)
        finally:
            os.unlink(path)
    else:
        out = client.predict(scene_count=1, seconds_per_scene=seconds, resolution=384, aspect_ratio="3:4",
                             base_prompt=prompt, api_name="/_submit_t2v", **scenes)
    video = out[1].get("video") if isinstance(out, (list, tuple)) and len(out) > 1 and isinstance(out[1], dict) else None
    if not video or not os.path.exists(video):
        raise MediaError(f"Space returned no video: {str(out[0])[:120] if out else 'empty'}")
    return Path(video).read_bytes()


async def gradio_space(spec: ModelSpec, prompt: str, image: bytes | None = None) -> tuple[bytes, str]:
    raw = await asyncio.to_thread(_gradio_video_sync, spec.endpoint, prompt, image, 3)
    return raw, "mp4"


def _gradio_image_sync(space: str, prompt: str) -> bytes:
    from gradio_client import Client

    client = Client(space, verbose=False)
    out = client.predict(prompt=prompt, seed=0, randomize_seed=True, width=768, height=768,
                         num_inference_steps=4, api_name="/infer")
    result = out[0] if isinstance(out, (list, tuple)) else out
    path = result.get("path") if isinstance(result, dict) else None
    if not path or not os.path.exists(path):
        raise MediaError("Space returned no image")
    raw = Path(path).read_bytes()
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":  # convert WebP to PNG so every saved file is a standard format
        from io import BytesIO
        from PIL import Image

        buf = BytesIO()
        Image.open(BytesIO(raw)).convert("RGB").save(buf, format="PNG")
        raw = buf.getvalue()
    return raw


async def gradio_image(spec: ModelSpec, prompt: str, image: bytes | None = None) -> tuple[bytes, str]:
    raw = await asyncio.to_thread(_gradio_image_sync, spec.endpoint, prompt)
    return raw, _sniff_image(raw)


async def pollinations(spec: ModelSpec, prompt: str, image: bytes | None = None) -> tuple[bytes, str]:
    """Pollinations.ai: free image generation by a plain GET, no key and no payment."""
    from urllib.parse import quote

    url = f"{spec.endpoint}/{quote(prompt)}?width=768&height=768&nologo=true"
    async with httpx.AsyncClient(timeout=spec.timeout, follow_redirects=True) as client:
        res = await client.get(url)
        if res.status_code == 402 and "FREE_LIMIT" in res.text:
            # Free tier allows one image per ~45 s per network. Wait for the window, then try once more.
            m = re.search(r"Retry after (\d+)s", res.text)
            await asyncio.sleep(min(int(m.group(1)) if m else 45, 60) + 1)
            res = await client.get(url)
    if res.status_code != 200 or not res.content:
        raise MediaError(f"Pollinations HTTP {res.status_code}: {res.text[:120] if res.status_code != 200 else ''}")
    return res.content, _sniff_image(res.content)


ADAPTERS = {"nvidia_flux": nvidia_flux, "nvidia_cosmos": nvidia_cosmos, "gradio_space": gradio_space,
            "gradio_image": gradio_image, "pollinations": pollinations}


async def generate(spec: ModelSpec, prompt: str, image: bytes | None = None) -> tuple[bytes, str]:
    adapter = ADAPTERS.get(spec.adapter or "")
    if adapter is None:
        raise MediaError(f"{spec.name} has no working adapter yet")
    return await adapter(spec, prompt, image)


def save(raw: bytes, ext: str) -> str:
    name = f"{uuid.uuid4().hex}.{ext}"
    (MEDIA_DIR / name).write_bytes(raw)
    return name


async def describe_for_generation(candidates: list[ModelSpec], history: list[dict], request: str) -> tuple[ModelSpec, str]:
    """Image-to-prompt: a vision chat model turns the attached image and the request into one generation prompt."""
    instruction = (
        "Write one detailed text-to-image prompt for a generator that recreates the style, subject, colours and "
        "composition of the attached image, adapted to this request: "
        f"\"{request or 'create a similar image for inspiration'}\". Reply with the prompt only, no preamble."
    )
    messages = [*history[:-1], {"role": "user", "content": [
        {"type": "text", "text": instruction},
        *[p for p in (history[-1]["content"] if isinstance(history[-1]["content"], list) else []) if p.get("type") == "image_url"],
    ]}]
    spec, text, _ = await run_with_failover(candidates, messages, "medium")
    return spec, text.strip().strip('"')
