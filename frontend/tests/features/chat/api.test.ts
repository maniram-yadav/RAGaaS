import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { streamAnswer } from "../../../features/chat/api";
import { readServerSentEvents } from "../../../features/chat/sse";
import { validateUpload } from "../../../features/chat/uploadValidation";
import { CONVERSATION_ID, conversation, delta, done, json, sse, streamedResponse } from "./helpers";

const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

async function collect(conversationId: string | null = null) {
  const events: string[] = [];
  let error: unknown = null;
  try {
    for await (const { event } of streamAnswer("Why?", conversationId, new AbortController().signal))
      events.push(event);
  } catch (caught) {
    error = caught;
  }
  return { events, error };
}

describe("readServerSentEvents", () => {
  it("reads events whatever way the bytes are split", async () => {
    const bytes = new TextEncoder().encode(
      `: comment\n\n${conversation}${delta("a\n\nb")}event: x\ndata: é\n\nevent: cut`,
    );
    for (const size of [1, 7, bytes.length]) {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          for (let i = 0; i < bytes.length; i += size) controller.enqueue(bytes.slice(i, i + size));
          controller.close();
        },
      });
      const events = [];
      for await (const event of readServerSentEvents(body)) events.push(event);
      expect(events).toEqual([
        { event: "conversation", data: JSON.stringify({ conversation_id: CONVERSATION_ID }) },
        { event: "delta", data: JSON.stringify({ text: "a\n\nb" }) },
        { event: "x", data: "é" },
      ]);
    }
  });
});

describe("streamAnswer", () => {
  it("posts the question, yields the events up to `done` and closes the stream", async () => {
    const stream = streamedResponse();
    fetchMock.mockResolvedValue(stream.response);
    stream.push(conversation + delta("Because") + done("Because."));

    expect(await collect()).toEqual({ events: ["conversation", "delta", "done"], error: null });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/backend/chat/message/stream");
    expect(init).toMatchObject({ method: "POST", body: JSON.stringify({ message: "Why?" }) });
    expect(stream.cancelled).toHaveBeenCalled();
  });

  it("throws the message of an `error` event", async () => {
    const stream = streamedResponse();
    fetchMock.mockResolvedValue(stream.response);
    stream.push(conversation + sse("error", { detail: "Not generated", conversation_id: "x" }));
    expect((await collect()).error).toMatchObject({ message: "Not generated" });
  });

  it("throws when the stream ends without `done`", async () => {
    const stream = streamedResponse();
    fetchMock.mockResolvedValue(stream.response);
    stream.push(conversation + delta("Half"));
    stream.close();
    const { events, error } = await collect();
    expect(events).toEqual(["conversation", "delta"]);
    expect(error).toMatchObject({ message: expect.stringMatching(/connection was lost/i) });
  });

  it.each([
    [503, { detail: "Chat is not available" }, /^Chat is not available$/],
    [404, { detail: "Conversation not found" }, /new conversation.*Conversation not found/],
    [422, { detail: [{ msg: "x" }] }, /^Something went wrong/],
  ])("throws a readable error for a %i response", async (status, body, message) => {
    fetchMock.mockResolvedValue(json(body, status));
    const { error } = await collect(CONVERSATION_ID);
    expect(fetchMock.mock.calls[0][0]).toBe(`/api/backend/chat/${CONVERSATION_ID}/message/stream`);
    expect(error).toMatchObject({ status, message: expect.stringMatching(message) });
  });
});

describe("validateUpload", () => {
  const file = (name: string, size = 1) => Object.defineProperty(new File([], name), "size", { value: size });

  it.each(["a.txt", "a.pdf", "a.docx", "a.xlsx", "a.csv", "Report.v2.PDF"])("accepts %s", (name) => {
    expect(validateUpload(file(name))).toBeNull();
  });
  it.each(["a.exe", "a.txt.exe", "noextension", ".txt", "a."])("rejects %s", (name) => {
    expect(validateUpload(file(name))).toMatch(/isn't supported/);
  });
  it("accepts exactly 20 MiB, like the backend, and nothing larger", () => {
    expect(validateUpload(file("a.txt", 20_971_520))).toBeNull();
    expect(validateUpload(file("a.txt", 20_971_521))).toMatch(/larger than 20 MB/);
  });
});
