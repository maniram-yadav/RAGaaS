/**
 * Mirrors the defaults of the backend's `system_config.ingestion` settings, so
 * most mistakes are caught before a file is sent. The backend decides: its
 * settings can be changed at runtime and it also checks the file's content.
 */
export const ALLOWED_EXTENSIONS = [".txt", ".pdf", ".docx", ".xlsx", ".csv"];
export const MAX_UPLOAD_SIZE_BYTES = 20 * 1024 * 1024;
export const MAX_UPLOAD_SIZE_LABEL = `${MAX_UPLOAD_SIZE_BYTES / (1024 * 1024)} MB`;

/** Like Python's `PurePath.suffix`, which the backend uses: `.txt` has no extension. */
function extensionOf(filename: string): string {
  const dot = filename.lastIndexOf(".");
  return dot > 0 && dot < filename.length - 1 ? filename.slice(dot).toLowerCase() : "";
}

/** Returns why the file can't be uploaded, or null. */
export function validateUpload(file: File): string | null {
  if (!ALLOWED_EXTENSIONS.includes(extensionOf(file.name))) {
    return `This file type isn't supported. Use ${ALLOWED_EXTENSIONS.join(", ")}.`;
  }
  if (file.size > MAX_UPLOAD_SIZE_BYTES) {
    return `This file is larger than ${MAX_UPLOAD_SIZE_LABEL}.`;
  }
  return null;
}
