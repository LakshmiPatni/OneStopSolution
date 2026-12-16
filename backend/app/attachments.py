"""Turns chat attachments (images and PDFs sent as data URLs) into model-ready message content."""
import base64
import binascii
from io import BytesIO

from pypdf import PdfReader

MAX_BYTES = 10 * 1024 * 1024  # 10 MB per attachment
MAX_PDF_CHARS = 30_000
MAX_PDF_PAGES = 40
MAX_TEXT_CHARS = 30_000
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
TEXT_EXTS = (".txt", ".md", ".csv", ".json", ".py", ".js", ".html", ".css")
TEXT_MIMES = (
    "text/plain", "text/markdown", "text/csv", "application/json",
    "text/x-python", "application/x-python-code", "application/javascript",
    "text/javascript", "text/html", "text/css",
)


class AttachmentError(ValueError):
    pass


def _decode(data_url: str) -> tuple[str, bytes]:
    """Split 'data:<mime>;base64,<payload>' and decode the payload."""
    if not data_url.startswith("data:") or ";base64," not in data_url:
        raise AttachmentError("attachment must be a base64 data URL")
    header, payload = data_url.split(";base64,", 1)
    mime = header[len("data:"):]
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AttachmentError("attachment data is not valid base64") from exc
    if len(raw) > MAX_BYTES:
        raise AttachmentError("attachment is larger than 10 MB")
    return mime, raw


def _pdf_text(raw: bytes) -> str:
    reader = PdfReader(BytesIO(raw))
    parts = []
    for idx, page in enumerate(reader.pages[:MAX_PDF_PAGES], 1):
        txt = (page.extract_text() or "").strip()
        if txt:
            parts.append(f"[Page {idx}]\n{txt}")
    text = "\n\n".join(parts).strip()
    return text[:MAX_PDF_CHARS] + ("\n[...truncated]" if len(text) > MAX_PDF_CHARS else "")


def _is_text_file(name: str, mime: str) -> bool:
    return mime.startswith("text/") or mime in TEXT_MIMES or name.lower().endswith(TEXT_EXTS)


def parse_uploaded_file(name: str, mime: str, raw: bytes) -> dict:
    """Process a raw uploaded file into extracted text (PDF/text/code) or base64 data URL (image)."""
    if len(raw) > MAX_BYTES:
        raise AttachmentError("attachment is larger than 10 MB")
    if mime in IMAGE_TYPES:
        b64 = base64.b64encode(raw).decode("ascii")
        return {"name": name, "type": mime, "kind": "image", "data": f"data:{mime};base64,{b64}", "chars": 0}
    if mime == "application/pdf" or name.lower().endswith(".pdf"):
        txt = _pdf_text(raw)
        return {"name": name, "type": "application/pdf", "kind": "pdf", "text": txt, "chars": len(txt)}
    if _is_text_file(name, mime):
        txt = raw.decode("utf-8", errors="replace")
        if len(txt) > MAX_TEXT_CHARS:
            txt = txt[:MAX_TEXT_CHARS] + "\n[...truncated]"
        return {"name": name, "type": mime or "text/plain", "kind": "text", "text": txt, "chars": len(txt)}
    raise AttachmentError(f"unsupported attachment type: {mime or name}")


def build_user_content(text: str, attachments: list[dict]) -> dict:
    """Return the message content for the model, plus routing hints.

    Result keys: content (str or OpenAI-style parts list), has_image, has_pdf, note (short text for history).
    """
    if not attachments:
        return {"content": text, "has_image": False, "has_pdf": False, "note": ""}

    parts: list[dict] = []
    pdf_blocks: list[str] = []
    text_blocks: list[str] = []
    names: list[str] = []
    has_image = has_pdf = False
    pdf_chars = 0

    for att in attachments:
        mime, raw = _decode(att["data"])
        name = att.get("name") or "attachment"
        names.append(name)
        if mime in IMAGE_TYPES:
            has_image = True
            parts.append({"type": "image_url", "image_url": {"url": att["data"]}})
        elif mime == "application/pdf" or name.lower().endswith(".pdf"):
            has_pdf = True
            pdf_text = _pdf_text(raw)
            pdf_chars += len(pdf_text)
            pdf_blocks.append(f"--- {name} ({len(pdf_text)} chars) ---\n{pdf_text}")
        elif _is_text_file(name, mime):
            file_text = raw.decode("utf-8", errors="replace")
            if len(file_text) > MAX_TEXT_CHARS:
                file_text = file_text[:MAX_TEXT_CHARS] + "\n[...truncated]"
            text_blocks.append(f"--- {name} ({len(file_text)} chars) ---\n{file_text}")
        else:
            raise AttachmentError(f"unsupported attachment type: {mime}")

    body = text
    if pdf_blocks:
        body = (body + "\n\n" if body else "") + "[Attached PDF Context]\n" + "\n\n".join(pdf_blocks)
    if text_blocks:
        body = (body + "\n\n" if body else "") + "[Attached File Context]\n" + "\n\n".join(text_blocks)

    if not parts:
        content: str | list = body
    else:
        content = [{"type": "text", "text": body}, *parts]

    return {
        "content": content,
        "has_image": has_image,
        "has_pdf": has_pdf,
        "has_code_file": bool(text_blocks),
        "pdf_chars": pdf_chars,
        "note": "[attached: " + ", ".join(names) + "]",
    }
