// @vitest-environment node
/**
 * STORY-024's acceptance flow through the real route handlers and portal
 * guard, with only the backend's HTTP API and the browser's cookie jar faked.
 */
import { NextRequest, type NextResponse } from "next/server";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeBackend } from "./fake-backend";

const jar = new Map<string, string>();

vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => (jar.has(name) ? { name, value: jar.get(name) } : undefined),
  }),
}));
vi.mock("next/navigation", () => ({
  redirect: (path: string) => {
    throw new Error(`REDIRECT ${path}`);
  },
  useRouter: () => ({ replace: vi.fn(), refresh: vi.fn() }),
}));

import PortalLayout from "../../../app/(portal)/layout";
import { POST as loginRoute } from "../../../app/api/auth/login/route";
import { POST as logoutRoute } from "../../../app/api/auth/logout/route";
import { POST as refreshRoute } from "../../../app/api/auth/refresh/route";
import { POST as signupRoute } from "../../../app/api/auth/signup/route";

type Handler = (request: NextRequest) => Promise<NextResponse>;

const ada = { name: "Ada", email: "ada@example.com", password: "correct horse" };
let backend: FakeBackend;

/** Sends the jar's cookies and applies Set-Cookie to it, like a browser. */
async function send(handler: Handler, body: unknown = {}, headers: Record<string, string> = {}) {
  const response = await handler(
    new NextRequest("http://localhost:3000/api/auth", {
      method: "POST",
      body: JSON.stringify(body),
      headers: {
        ...headers,
        cookie: [...jar].map(([name, value]) => `${name}=${value}`).join("; "),
      },
    }),
  );
  for (const { name, value, maxAge } of response.cookies.getAll()) {
    if (maxAge === 0) jar.delete(name);
    else jar.set(name, value);
  }
  return response;
}

async function loadPortal(): Promise<string> {
  return renderToStaticMarkup(await PortalLayout({ children: "portal page" }));
}

beforeEach(() => {
  jar.clear();
  backend = new FakeBackend();
  vi.stubGlobal("fetch", backend.fetch);
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("acceptance flow", () => {
  it("signup enters the portal, refresh persists the session, logout clears it", async () => {
    await expect(loadPortal()).rejects.toThrow("REDIRECT /login");

    expect((await send(signupRoute, ada)).status).toBe(201);
    expect(await loadPortal()).toContain("portal page");

    // Reloading sends the same cookies.
    expect(await loadPortal()).toContain("ada@example.com");

    // The access cookie expires; the guard asks for a renewal instead of a login.
    jar.delete("ragaas_access");
    const expired = await loadPortal();
    expect(expired).toContain("Restoring your session");
    expect(expired).not.toContain("portal page");
    const oldRefreshToken = jar.get("ragaas_refresh");
    expect((await send(refreshRoute)).status).toBe(204);
    expect(jar.get("ragaas_refresh")).not.toBe(oldRefreshToken);
    expect(await loadPortal()).toContain("portal page");

    const lastRefreshToken = jar.get("ragaas_refresh")!;
    expect((await send(logoutRoute)).status).toBe(204);
    expect(jar.size).toBe(0);
    expect(backend.revoked).toContain(lastRefreshToken);
    await expect(loadPortal()).rejects.toThrow("REDIRECT /login");
  });

  it("an existing user can log in, whatever the case of the email's domain", async () => {
    await send(signupRoute, ada);
    jar.clear();

    expect((await send(loginRoute, { ...ada, email: "ada@EXAMPLE.com" })).status).toBe(204);
    expect(await loadPortal()).toContain("portal page");
  });
});

describe("administration link", () => {
  it.each([
    ["admin", true],
    ["owner", false],
    ["member", false],
  ])("for the role %s: %s", async (role, shown) => {
    await send(signupRoute, ada);
    backend.override = { path: "/api/me", status: 200, body: { ...ada, role } };
    expect((await loadPortal()).includes('href="/admin"')).toBe(shown);
  });
});

describe("billing link", () => {
  it.each([
    ["owner", "org", true],
    ["admin", "org", true],
    ["member", "org", false],
    ["member", null, true],
  ])("for the role %s in the organization %s: %s", async (role, org_id, shown) => {
    await send(signupRoute, ada);
    backend.override = { path: "/api/me", status: 200, body: { ...ada, role, org_id } };
    expect((await loadPortal()).includes('href="/billing"')).toBe(shown);
  });
});

describe("cookies", () => {
  it("are httpOnly, SameSite=Lax and live as long as their token", async () => {
    const response = await send(signupRoute, ada);

    expect(response.cookies.get("ragaas_access")).toMatchObject({
      httpOnly: true,
      sameSite: "lax",
      path: "/",
      maxAge: 15 * 60,
    });
    expect(response.cookies.get("ragaas_refresh")).toMatchObject({
      httpOnly: true,
      sameSite: "lax",
      path: "/",
      maxAge: 30 * 24 * 60 * 60,
    });
  });

  it("are the only place the tokens appear", async () => {
    await send(signupRoute, ada);
    const response = await send(loginRoute, ada);
    expect(await response.text()).toBe("");
    expect(await loadPortal()).not.toContain(jar.get("ragaas_access"));
  });
});

describe("failures", () => {
  it("wrong password: 401 and no cookies", async () => {
    await send(signupRoute, ada);
    jar.clear();
    const response = await send(loginRoute, { ...ada, password: "nope" });
    expect(response.status).toBe(401);
    expect((await response.json()).error.message).toBe("Incorrect email or password.");
    expect(jar.size).toBe(0);
  });

  it("duplicate email: 409", async () => {
    await send(signupRoute, ada);
    const response = await send(signupRoute, ada);
    expect(response.status).toBe(409);
    expect((await response.json()).error.message).toMatch(/already exists/);
  });

  it("maps the backend's validation errors to form fields", async () => {
    backend.override = {
      path: "/api/auth/signup",
      status: 422,
      body: { detail: [{ loc: ["body", "email"], msg: "value is not a valid email address" }] },
    };
    const response = await send(signupRoute, ada);
    expect(response.status).toBe(422);
    expect((await response.json()).error.fields).toEqual({
      email: "value is not a valid email address",
    });
  });

  it("says the account exists when only the login after signup fails", async () => {
    backend.override = { path: "/api/auth/login", status: 500, body: {} };
    const response = await send(signupRoute, ada);
    expect(response.status).toBe(503);
    expect((await response.json()).error.message).toMatch(/account was created/);
  });

  it("rejects a body with missing fields without calling the backend", async () => {
    expect((await send(loginRoute, { email: "a@b.co" })).status).toBe(400);
    expect((await send(signupRoute, null)).status).toBe(400);
    expect(backend.calls).toEqual([]);
  });

  it("a rejected refresh token ends the session", async () => {
    await send(signupRoute, ada);
    backend.revoked.add(jar.get("ragaas_refresh")!);
    expect((await send(refreshRoute)).status).toBe(401);
    expect(jar.size).toBe(0);
  });

  it("a forged access token is not trusted", async () => {
    jar.set("ragaas_access", "forged");
    await expect(loadPortal()).rejects.toThrow("REDIRECT /login");
  });

  it("an unreachable backend does not sign the user out", async () => {
    await send(signupRoute, ada);
    backend.down = true;

    expect(await loadPortal()).toContain("reach the server");
    expect((await send(refreshRoute)).status).toBe(503);
    expect(jar.size).toBe(2);
  });

  it("logout clears the cookies even if the backend is unreachable", async () => {
    await send(signupRoute, ada);
    backend.down = true;
    expect((await send(logoutRoute)).status).toBe(204);
    expect(jar.size).toBe(0);
  });

  it.each([
    ["login", loginRoute],
    ["signup", signupRoute],
    ["refresh", refreshRoute],
    ["logout", logoutRoute],
  ])("%s rejects cross-site requests", async (_name, handler) => {
    await send(signupRoute, ada);
    const callsBefore = backend.calls.length;
    const response = await send(handler, ada, { "sec-fetch-site": "cross-site" });
    expect(response.status).toBe(403);
    expect(jar.size).toBe(2);
    expect(backend.calls).toHaveLength(callsBefore);
  });
});
