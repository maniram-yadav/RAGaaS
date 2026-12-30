import { vi } from "vitest";

import type { AnswerSource } from "../../../features/chat/types";

export const CONVERSATION_ID = "7f0c1c1e-0000-4000-8000-000000000001";

export const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

export const sse = (event: string, data: unknown) =>
  `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

export const conversation = sse("conversation", { conversation_id: CONVERSATION_ID });
export const delta = (text: string) => sse("delta", { text });
export const done = (content_markdown: string, sources: AnswerSource[] | null = []) =>
  sse("done", { conversation_id: CONVERSATION_ID, message: { content_markdown, sources } });

/** A streamed response the test feeds by hand. */
export function streamedResponse() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const cancelled = vi.fn();
  const body = new ReadableStream<Uint8Array>({
    start: (created) => void (controller = created),
    cancel: cancelled,
  });
  return {
    response: new Response(body, { headers: { "Content-Type": "text/event-stream" } }),
    push: (text: string) => controller.enqueue(new TextEncoder().encode(text)),
    close: () => controller.close(),
    fail: () => controller.error(new TypeError("network error")),
    cancelled,
  };
}

/** Stands in for the browser's XMLHttpRequest; the test decides what happens to each. */
export class FakeXhr {
  static requests: FakeXhr[] = [];
  upload: { onprogress?: (event: Partial<ProgressEvent>) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  status = 0;
  responseText = "";
  url = "";
  body: FormData | null = null;

  open(_method: string, url: string) {
    this.url = url;
  }
  send(body: FormData) {
    this.body = body;
    FakeXhr.requests.push(this);
  }
  getResponseHeader() {
    return "application/json";
  }
  progress(loaded: number, total: number) {
    this.upload.onprogress?.({ lengthComputable: true, loaded, total });
  }
  respond(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}
