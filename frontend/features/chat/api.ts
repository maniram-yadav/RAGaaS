import { apiFetch } from "../api-access/apiFetch";
import { apiUpload } from "../api-access/apiUpload";
import { AuthApiError } from "../auth/api";
import { readServerSentEvents } from "./sse";
import type { AnswerEvent, DocumentSummary } from "./types";

/** A failure whose message can be shown to the user. */
export class ChatApiError extends Error {
  constructor(
    message: string,
    /** The HTTP status, if an error response was the cause. */
    readonly status?: number,
  ) {
    super(message);
    this.name = "ChatApiError";
  }
}

/** The text to show for anything the functions below can throw. */
export function errorMessage(error: unknown): string {
  if (error instanceof ChatApiError || error instanceof AuthApiError) return error.message;
  if (error instanceof TypeError) {
    return "We couldn't reach the server. Check your connection and try again.";
  }
  return "Something went wrong. Please try again.";
}

/** Uses the backend's own message, after the explanation given for that status, if any. */
async function responseError(
  response: Response,
  explanations: Record<number, string> = {},
): Promise<ChatApiError> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  // A 422 has a list of field errors as its `detail`.
  const detail = typeof body?.detail === "string" ? body.detail : null;
  const message = [explanations[response.status], detail].filter(Boolean).join(" ");
  return new ChatApiError(message || "Something went wrong. Please try again.", response.status);
}

/** Every document of the organization, oldest first. */
export async function listDocuments(): Promise<DocumentSummary[]> {
  const response = await apiFetch("/documents");
  if (!response.ok) throw await responseError(response);
  return response.json();
}

/** The new document is not `ready` yet: the backend processes it in the background. */
export async function uploadDocument(
  file: File,
  onProgress: (fraction: number) => void,
): Promise<DocumentSummary> {
  const form = new FormData();
  form.append("file", file);
  const response = await apiUpload("/documents/upload", form, onProgress);
  if (!response.ok) {
    throw await responseError(response, {
      413: "The server refused this file because of its size.",
      415: "The server doesn't accept this file type, or the content doesn't match it.",
    });
  }
  return response.json();
}

/**
 * Asks a question, in a new conversation if `conversationId` is null. Yields
 * the backend's events as they arrive; the last is always `done`. Everything
 * else throws, also an `error` event and a stream that was cut off.
 */
export async function* streamAnswer(
  question: string,
  conversationId: string | null,
  signal: AbortSignal,
): AsyncGenerator<Exclude<AnswerEvent, { event: "error" }>> {
  const path = conversationId
    ? (`/chat/${conversationId}/message/stream` as const)
    : "/chat/message/stream";
  const response = await apiFetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message: question }),
    signal,
  });
  if (!response.ok) {
    throw await responseError(response, {
      404: "Try again to start a new conversation.",
    });
  }

  if (response.body) {
    for await (const { event, data } of readServerSentEvents(response.body)) {
      const parsed = { event, data: JSON.parse(data) } as AnswerEvent;
      if (parsed.event === "error") throw new ChatApiError(parsed.data.detail);
      yield parsed;
      if (parsed.event === "done") return;
    }
  }
  throw new ChatApiError("The connection was lost before the answer was complete.");
}
