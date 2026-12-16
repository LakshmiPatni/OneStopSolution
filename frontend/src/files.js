// Shared helpers for chat attachments (images, PDFs, and text/code files).
export const MAX_BYTES = 10 * 1024 * 1024;
export const ACCEPT =
  ".pdf,.png,.jpg,.jpeg,.webp,.gif,.txt,.md,.csv,.json,.py,.js,.html,.css," +
  "image/png,image/jpeg,image/webp,image/gif,application/pdf,text/plain,text/markdown,text/csv,application/json";

const ALLOWED_EXTS = new Set([".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".txt", ".md", ".csv", ".json", ".py", ".js", ".html", ".css"]);
const ALLOWED_MIMES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf", "text/plain", "text/markdown", "text/csv", "application/json", "text/html", "text/css", "application/javascript", "text/javascript", "text/x-python"]);

function isAllowedFile(file) {
  if (file.type && (ALLOWED_MIMES.has(file.type) || file.type.startsWith("text/"))) return true;
  const dot = file.name?.lastIndexOf(".");
  if (dot > 0) return ALLOWED_EXTS.has(file.name.slice(dot).toLowerCase());
  return false;
}

export function isImage(type) {
  return type?.startsWith("image/");
}

export function readAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

// Returns { attachments, error } and skips files that are too large or the wrong type.
export async function toAttachments(files) {
  const attachments = [];
  const errors = [];
  for (const file of files) {
    if (!isAllowedFile(file)) {
      errors.push(`${file.name}: unsupported file type`);
      continue;
    }
    if (file.size > MAX_BYTES) {
      errors.push(`${file.name} is larger than 10 MB`);
      continue;
    }
    attachments.push({ name: file.name || "pasted-image.png", type: file.type || "text/plain", data: await readAsDataUrl(file) });
  }
  return { attachments, error: errors.join("; ") };
}
