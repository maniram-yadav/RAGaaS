import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch } from "../../../features/api-access/apiFetch";
import { hardNavigate } from "../../../features/auth/navigation";

vi.mock("../../../features/auth/navigation", () => ({ hardNavigate: vi.fn() }));

const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();
const REFRESH = "/api/auth/refresh";
let accessValid: boolean;
let refreshStatus: number;

const urls = () => fetchMock.mock.calls.map(([url]) => url);

beforeEach(() => {
  accessValid = false;
  refreshStatus = 204;
  fetchMock.mockReset().mockImplementation(async (url) => {
    if (url === REFRESH) {
      accessValid = refreshStatus === 204;
      return new Response(null, { status: refreshStatus });
    }
    return new Response(null, { status: accessValid ? 200 : 401 });
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.mocked(hardNavigate).mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("apiFetch", () => {
  it("does not renew a session that still works", async () => {
    accessValid = true;
    expect((await apiFetch("/documents")).status).toBe(200);
    expect(urls()).toEqual(["/api/backend/documents"]);
  });

  it("returns other error statuses to the caller", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 502 }));
    expect((await apiFetch("/chat/message", { method: "POST" })).status).toBe(502);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("renews an expired session and retries once with the same body", async () => {
    const body = new FormData();
    body.append("file", new File(["hello"], "a.txt"));

    const response = await apiFetch("/documents/upload", { method: "POST", body });

    expect(response.status).toBe(200);
    const upload = "/api/backend/documents/upload";
    expect(urls()).toEqual([upload, REFRESH, upload]);
    expect(fetchMock.mock.calls[2][1]).toMatchObject({ method: "POST", body });
    expect(hardNavigate).not.toHaveBeenCalled();
  });

  it("renews once for requests that expire together", async () => {
    const responses = await Promise.all([apiFetch("/documents"), apiFetch("/conversations")]);
    expect(responses.map((response) => response.status)).toEqual([200, 200]);
    expect(urls().filter((url) => url === REFRESH)).toHaveLength(1);
  });

  it("renews again the next time the session expires", async () => {
    await apiFetch("/documents");
    accessValid = false;
    expect((await apiFetch("/documents")).status).toBe(200);
    expect(urls().filter((url) => url === REFRESH)).toHaveLength(2);
  });

  it("goes to /login when the session cannot be renewed", async () => {
    refreshStatus = 401;
    await expect(apiFetch("/documents")).rejects.toMatchObject({ status: 401 });
    expect(hardNavigate).toHaveBeenCalledWith("/login");
    expect(urls()).toEqual(["/api/backend/documents", REFRESH]);
  });

  it("goes to /login, without looping, when the renewed session is refused too", async () => {
    fetchMock.mockImplementation(
      async (url) => new Response(null, { status: url === REFRESH ? 204 : 401 }),
    );
    await expect(apiFetch("/documents")).rejects.toMatchObject({ status: 401 });
    expect(hardNavigate).toHaveBeenCalledWith("/login");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("does not sign the user out when renewal fails because of an outage", async () => {
    refreshStatus = 503;
    await expect(apiFetch("/documents")).rejects.toMatchObject({ status: 503 });
    expect(hardNavigate).not.toHaveBeenCalled();
  });
});
