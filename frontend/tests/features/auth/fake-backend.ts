/**
 * In-memory stand-in for the STORY-006 auth API, served through `fetch`.
 * Reproduces its status codes, JWT claims and single-use refresh tokens.
 */
const HEADER = "e30";
const ACCESS_SECONDS = 15 * 60;
const REFRESH_SECONDS = 30 * 24 * 60 * 60;

export class FakeBackend {
  readonly calls: string[] = [];
  readonly users = new Map<string, { name: string; password: string }>();
  readonly revoked = new Set<string>();
  /** Set to make every call fail as if the backend were unreachable. */
  down = false;
  /** Set to answer the given path with a fixed status. */
  override: { path: string; status: number; body: unknown } | null = null;
  private counter = 0;

  readonly fetch = async (input: string | URL | Request, init: RequestInit = {}) => {
    const path = new URL(String(input)).pathname;
    this.calls.push(path);
    if (this.down) throw new TypeError("fetch failed");
    if (this.override?.path === path) return json(this.override.status, this.override.body);

    if (path === "/api/auth/signup") {
      const { email, name, password } = JSON.parse(String(init.body));
      if (this.users.has(email)) return json(409, { detail: `A user with email '${email}' already exists` });
      this.users.set(email, { name, password });
      return json(201, this.profile(email));
    }
    if (path === "/api/auth/login") {
      if (!(init.body instanceof URLSearchParams)) return json(422, { detail: [] });
      const email = init.body.get("username") ?? "";
      if (this.users.get(email)?.password !== init.body.get("password"))
        return json(401, { detail: "Invalid email or password" });
      return json(200, this.issue(email));
    }
    if (path === "/api/auth/refresh" || path === "/api/auth/logout") {
      const token = JSON.parse(String(init.body)).refresh_token;
      const claims = this.verify(token, "refresh");
      if (!claims) return json(401, { detail: "Token is invalid" });
      this.revoked.add(token);
      return path.endsWith("logout")
        ? new Response(null, { status: 204 })
        : json(200, this.issue(claims.sub));
    }
    if (path === "/api/me") {
      const token = new Headers(init.headers).get("Authorization")?.replace("Bearer ", "") ?? "";
      const claims = this.verify(token, "access");
      return claims ? json(200, this.profile(claims.sub)) : json(401, { detail: "Token is invalid" });
    }
    return json(404, { detail: "Not Found" });
  };

  private profile(email: string) {
    return {
      id: "00000000-0000-0000-0000-000000000001",
      email,
      name: this.users.get(email)?.name,
      role: "member",
      org_id: null,
      created_at: "2026-01-01T00:00:00Z",
    };
  }

  private issue(sub: string) {
    const token = (type: string, lifetime: number) => {
      const claims = { sub, type, jti: ++this.counter, iat: 1_000, exp: 1_000 + lifetime };
      return `${HEADER}.${Buffer.from(JSON.stringify(claims)).toString("base64url")}.sig`;
    };
    return {
      access_token: token("access", ACCESS_SECONDS),
      refresh_token: token("refresh", REFRESH_SECONDS),
      token_type: "bearer",
    };
  }

  private verify(token: string, type: string): { sub: string } | null {
    if (this.revoked.has(token)) return null;
    try {
      const claims = JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString());
      return claims.type === type ? claims : null;
    } catch {
      return null;
    }
  }
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status });
}
