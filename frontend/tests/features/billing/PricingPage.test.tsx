/** The public pricing page, with the backend faked at the server's and the browser's `fetch`. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import PricingPage from "../../../app/(marketing)/pricing/page";
import { hardNavigate } from "../../../features/auth/navigation";
import type { AuthUser } from "../../../features/auth/types";
import type { Plan } from "../../../features/billing/types";
import { json } from "../chat/helpers";
import { plan } from "./helpers";

vi.mock("../../../features/auth/navigation", () => ({ hardNavigate: vi.fn() }));
const jar = new Map<string, string>();
vi.mock("next/headers", () => ({
  cookies: async () => ({ get: (name: string) => jar.has(name) ? { value: jar.get(name) } : undefined }),
}));

const BACKEND = "http://localhost:8000/api";
const PAYMENT_PAGE = "https://checkout.example.com/session";
const free = plan({ id: "free", name: "Free", price_cents: 0, quotas_json: { max_docs: 10 } });

let plans: () => Response;
let user: Pick<AuthUser, "role" | "org_id">;
let checkout: () => Response | Promise<Response>;
let bodies: unknown[];

beforeEach(() => {
  jar.clear();
  plans = () => json([free, plan()]);
  user = { role: "member", org_id: null };
  checkout = () => json({ id: "cs_1", url: PAYMENT_PAGE });
  bodies = [];
  vi.mocked(hardNavigate).mockClear();
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === `${BACKEND}/plans`) {
      expect(new Headers(init?.headers).has("Authorization")).toBe(false);
      return plans();
    }
    if (url === `${BACKEND}/me`) return json(user);
    if (url === "/api/backend/billing/checkout-session") {
      bodies.push(JSON.parse(String(init?.body)));
      return checkout();
    }
    throw new Error(`Unexpected request to ${url}`);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const show = async () => render(await PricingPage());
const signIn = () => jar.set("ragaas_access", "token");
const choose = () => screen.getByRole("button", { name: "Choose Pro" });

describe("signed out", () => {
  it("shows the stored plans and asks to sign up", async () => {
    await show();
    expect(screen.getByRole("heading", { name: "Pro" })).toBeInTheDocument();
    expect(screen.getByText("$29.00")).toBeInTheDocument();
    expect(screen.getByText("500 documents")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "Sign up" })).toHaveLength(2);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("says so if the plans can't be loaded", async () => {
    plans = () => json({}, 500);
    await show();
    expect(screen.getByRole("alert")).toHaveTextContent(/can't be loaded/);
  });

  it("says so if there are none", async () => {
    plans = () => json([] satisfies Plan[]);
    await show();
    expect(screen.getByText(/no plans to choose from/)).toBeInTheDocument();
  });
});

describe("signed in", () => {
  beforeEach(signIn);

  it("sends the browser to the payment page of the chosen plan", async () => {
    await show();
    fireEvent.click(choose());
    await waitFor(() => expect(hardNavigate).toHaveBeenCalledWith(PAYMENT_PAGE));
    expect(bodies).toEqual([{ plan_id: plan().id }]);
    expect(screen.getByRole("button", { name: /Opening/ })).toBeDisabled();
  });

  it("can be used again after the browser's Back button", async () => {
    await show();
    fireEvent.click(choose());
    await waitFor(() => expect(hardNavigate).toHaveBeenCalled());
    act(() => {
      window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
    });
    expect(choose()).toBeEnabled();
  });

  it("sells the free plan to nobody", async () => {
    await show();
    expect(screen.queryByRole("button", { name: "Choose Free" })).toBeNull();
    expect(screen.getByText(/Applies while you have no paid plan/)).toBeInTheDocument();
  });

  it("shows why the backend refuses, and lets the user try again", async () => {
    checkout = () => json({ detail: "Your organization already has a subscription." }, 409);
    await show();
    fireEvent.click(choose());
    expect(await screen.findByRole("alert")).toHaveTextContent(/already has a subscription/);
    expect(screen.getByRole("link", { name: "Go to billing" })).toHaveAttribute("href", "/billing");
    expect(choose()).toBeEnabled();
    expect(hardNavigate).not.toHaveBeenCalled();
  });

  it("offers nothing to members who may not buy", async () => {
    user = { role: "member", org_id: "org" };
    await show();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.getByText(/Only an owner or administrator/)).toBeInTheDocument();
  });

  it("treats an expired access token as signed in, as it can be renewed", async () => {
    jar.clear();
    jar.set("ragaas_refresh", "token");
    await show();
    expect(choose()).toBeInTheDocument();
  });
});
