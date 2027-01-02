// @vitest-environment node
/** The real route handler against a fake backend on a real HTTP socket. */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";

import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DELETE, GET, POST, PUT } from "../../../app/api/backend/[...path]/route";

const ID = "3f2b8c1e-0000-4000-8000-00000000abcd";
const COOKIES = "ragaas_access=access-token; ragaas_refresh=refresh-token; other=1";

let server: Server;
let handle: (request: IncomingMessage, response: ServerResponse) => void;
let received: IncomingMessage[];

function call(
  method: "GET" | "POST" | "PUT" | "DELETE",
  path: string,
  init: { headers?: Record<string, string>; body?: BodyInit; signal?: AbortSignal } = {},
): Promise<Response> {
  const request = new NextRequest(`http://localhost:3000/api/backend/${path}`, {
    method,
    duplex: "half",
    ...init,
    headers: { cookie: COOKIES, ...init.headers },
  } as ConstructorParameters<typeof NextRequest>[1]);
  return { GET, POST, PUT, DELETE }[method](request);
}

function deferred<T = void>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => (resolve = done));
  return { promise, resolve };
}

beforeEach(async () => {
  received = [];
  handle = (_request, response) => response.end("{}");
  server = createServer((request, response) => {
    received.push(request);
    handle(request, response);
  });
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  const { port } = server.address() as AddressInfo;
  vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", `http://127.0.0.1:${port}`);
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(async () => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  server.closeAllConnections();
  await new Promise((done) => server.close(done));
});

describe("forwarding", () => {
  it.each([
    ["GET", "documents"],
    ["POST", "documents/upload"],
    ["GET", `documents/${ID}`],
    ["DELETE", `documents/${ID}`],
    ["GET", "conversations"],
    ["GET", `conversations/${ID}`],
    ["DELETE", `conversations/${ID}`],
    ["POST", "chat/message"],
    ["POST", `chat/${ID}/message`],
    ["POST", "chat/message/stream"],
    ["POST", `chat/${ID}/message/stream`],
    ["GET", "admin/config"],
    ["PUT", "admin/config"],
    ["GET", "billing/subscriptions"],
    ["POST", "billing/checkout-session"],
    ["POST", "billing/cancel"],
  ] as const)("%s %s reaches the backend with the bearer token", async (method, path) => {
    expect((await call(method, path)).status).toBe(200);
    expect(received[0]).toMatchObject({ method, url: `/api/${path}` });
    expect(received[0].headers.authorization).toBe("Bearer access-token");
  });

  it("sends the body of a PUT", async () => {
    let body = "";
    handle = async (request, response) => {
      for await (const chunk of request) body += chunk;
      response.end("{}");
    };
    await call("PUT", "admin/config", {
      headers: { "content-type": "application/json" },
      body: '{"llm":{"active":"ollama"}}',
    });
    expect(body).toBe('{"llm":{"active":"ollama"}}');
    expect(received[0].headers["content-type"]).toBe("application/json");
  });

  it("sends no cookies or other browser headers to the backend", async () => {
    await call("GET", "documents", {
      headers: { authorization: "Bearer forged", "x-forwarded-for": "1.2.3.4" },
    });
    expect(received[0].headers.authorization).toBe("Bearer access-token");
    expect(received[0].headers.cookie).toBeUndefined();
    expect(received[0].headers["x-forwarded-for"]).toBeUndefined();
    expect(JSON.stringify(received[0].rawHeaders)).not.toContain("refresh-token");
  });

  it("passes status and body back, but not the backend's cookies or other headers", async () => {
    handle = (_request, response) => {
      response.writeHead(422, {
        "Content-Type": "application/json",
        "Retry-After": "7",
        "Set-Cookie": "backend=1",
        "X-Internal": "secret",
      });
      response.end('{"detail":"nope"}');
    };
    const response = await call("GET", "documents");
    expect(response.status).toBe(422);
    expect(await response.json()).toEqual({ detail: "nope" });
    expect(Object.fromEntries(response.headers)).toEqual({
      "cache-control": "no-store, no-transform",
      "content-type": "application/json",
      "retry-after": "7",
      "x-accel-buffering": "no",
    });
  });

  it("passes a 204 through", async () => {
    handle = (_request, response) => response.writeHead(204).end();
    const response = await call("DELETE", `documents/${ID}`);
    expect(response.status).toBe(204);
    expect(await response.text()).toBe("");
  });

  it("answers 401 without calling the backend when there is no access cookie", async () => {
    const response = await call("GET", "documents", {
      headers: { cookie: "ragaas_refresh=refresh-token" },
    });
    expect(response.status).toBe(401);
    expect(received).toHaveLength(0);
  });

  it("does not follow redirects with the token", async () => {
    handle = (_request, response) => response.writeHead(307, { Location: "/elsewhere" }).end();
    expect((await call("GET", "documents")).status).toBe(503);
    expect(received).toHaveLength(1);
  });

  it("answers 503 in the backend's error format when it is unreachable", async () => {
    vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "http://127.0.0.1:1");
    const response = await call("GET", "documents");
    expect(response.status).toBe(503);
    expect(await response.json()).toEqual({ detail: expect.stringContaining("unavailable") });
  });
});

describe("streaming", () => {
  it("delivers response chunks before the backend has finished", async () => {
    const timeout = vi.spyOn(AbortSignal, "timeout");
    const firstChunkRead = deferred();
    let ended = false;
    handle = async (_request, response) => {
      response.writeHead(200, { "Content-Type": "text/event-stream" });
      response.write("event: delta\n\n");
      await firstChunkRead.promise;
      ended = true;
      response.end("event: done\n\n");
    };

    const response = await call("POST", "chat/message/stream", { body: '{"message":"hi"}' });
    expect(response.headers.get("content-type")).toBe("text/event-stream");
    const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();

    expect((await reader.read()).value).toBe("event: delta\n\n");
    expect(ended).toBe(false);

    firstChunkRead.resolve();
    expect((await reader.read()).value).toBe("event: done\n\n");
    expect((await reader.read()).done).toBe(true);
    expect(timeout).not.toHaveBeenCalled();
  });

  it("delivers upload chunks before the browser has finished sending", async () => {
    const firstChunkArrived = deferred<string>();
    const everything = deferred<string>();
    handle = async (request, response) => {
      let body = "";
      for await (const chunk of request) {
        body += chunk;
        firstChunkArrived.resolve(body);
      }
      everything.resolve(body);
      response.writeHead(201).end();
    };
    const upload = new TransformStream<Uint8Array, Uint8Array>();
    const writer = upload.writable.getWriter();
    const pending = call("POST", "documents/upload", {
      headers: { "content-type": "multipart/form-data; boundary=b" },
      body: upload.readable,
    });

    await writer.write(new TextEncoder().encode("first,"));
    expect(await firstChunkArrived.promise).toBe("first,");
    await writer.write(new TextEncoder().encode("second"));
    await writer.close();

    expect((await pending).status).toBe(201);
    expect(await everything.promise).toBe("first,second");
    expect(received[0].headers["content-type"]).toBe("multipart/form-data; boundary=b");
  });

  it.each(["before", "during"])("stops the backend request if the client leaves %s the response", async (when) => {
    const arrived = deferred();
    const closed = deferred();
    handle = (_request, response) => {
      response.on("close", () => closed.resolve());
      if (when === "during") response.write("event: delta\n\n");
      arrived.resolve();
    };
    const client = new AbortController();
    const pending = call("POST", "chat/message/stream", { body: "{}", signal: client.signal });
    await arrived.promise;
    if (when === "during") await (await pending).body!.getReader().read();

    client.abort();
    await closed.promise;
    await pending;
    expect(console.error).not.toHaveBeenCalled();
  });
});

describe("rejected requests", () => {
  it.each([
    ["GET", "me"],
    ["POST", "auth/refresh"],
    ["GET", "documents/"],
    ["GET", "documents/upload"],
    ["POST", "documents"],
    ["DELETE", "conversations"],
    ["GET", `documents/${ID}/x`],
    ["GET", `documents/${ID}%0A`],
    ["GET", "documents/../me"],
    ["GET", "documents/%2e%2e/me"],
    ["GET", "documents/..%2fme"],
    ["GET", "documents%2F..%2Fme"],
    ["GET", "documents/%252e%252e/me"],
    ["GET", "documents/..\\me"],
    ["GET", "../../documents"],
    ["GET", "%64ocuments"],
    ["GET", "/documents"],
    ["GET", "/evil.example/documents"],
    ["GET", "Documents"],
    ["POST", "chat/not-a-uuid/message"],
    ["POST", "chat/message/stream/x"],
    ["POST", "admin/config"],
    ["DELETE", "admin/config"],
    ["GET", "admin"],
    ["GET", "admin/config/llm"],
    ["POST", "billing/webhook/stripe"],
    ["POST", "billing/subscriptions"],
    ["GET", "billing/cancel"],
  ] as const)("%s %s is not on the allow-list", async (method, path) => {
    expect((await call(method, path)).status).toBe(404);
    expect(received).toHaveLength(0);
  });

  it.each(["cross-site", "same-site"])("%s writes", async (site) => {
    const headers = { "sec-fetch-site": site };
    expect((await call("POST", "chat/message", { headers, body: "{}" })).status).toBe(403);
    expect((await call("POST", "documents/upload", { headers, body: "x" })).status).toBe(403);
    expect((await call("DELETE", `documents/${ID}`, { headers })).status).toBe(403);
    expect((await call("PUT", "admin/config", { headers, body: "{}" })).status).toBe(403);
    expect(received).toHaveLength(0);
  });

  it("but not same-origin writes", async () => {
    const headers = { "sec-fetch-site": "same-origin" };
    expect((await call("DELETE", `documents/${ID}`, { headers })).status).toBe(200);
  });
});
