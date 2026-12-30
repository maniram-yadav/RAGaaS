import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const router = vi.hoisted(() => ({ replace: vi.fn(), refresh: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("../../../features/auth/navigation", () => ({ hardNavigate: vi.fn() }));

import { AuthProvider, useAuth } from "../../../features/auth/AuthProvider";
import { LoginForm } from "../../../features/auth/components/LoginForm";
import { SessionRefresher } from "../../../features/auth/components/SessionRefresher";
import { SignupForm } from "../../../features/auth/components/SignupForm";
import { UserMenu } from "../../../features/auth/components/UserMenu";
import { hardNavigate } from "../../../features/auth/navigation";
import type { AuthUser } from "../../../features/auth/types";

const fetchMock = vi.fn<typeof fetch>();
const ada: AuthUser = {
  id: "1",
  email: "ada@example.com",
  name: "Ada",
  role: "member",
  org_id: null,
  created_at: "2026-01-01T00:00:00Z",
};

function respond(status: number, body?: unknown) {
  fetchMock.mockImplementation(
    async () => new Response(body ? JSON.stringify(body) : null, { status }),
  );
}

function type(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

beforeEach(() => {
  vi.clearAllMocks();
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

describe("SignupForm", () => {
  it("submits the fields to the signup route and enters the portal", async () => {
    respond(201);
    render(<SignupForm />);
    type("Name", "Ada");
    type("Email", "ada@example.com");
    type("Password", "correct horse");
    fireEvent.click(screen.getByRole("button", { name: "Sign up" }));

    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/dashboard"));
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/auth/signup");
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "Ada",
      email: "ada@example.com",
      password: "correct horse",
    });
  });

  it("shows validation errors next to their fields and sends nothing", () => {
    render(<SignupForm />);
    type("Password", "short");
    fireEvent.click(screen.getByRole("button", { name: "Sign up" }));

    expect(screen.getByLabelText("Name")).toHaveAccessibleDescription("Enter your name.");
    expect(screen.getByLabelText("Password")).toHaveAccessibleDescription(/at least 8/);
    expect(screen.getByLabelText("Email")).toBeInvalid();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows field errors returned by the server", async () => {
    respond(422, { error: { message: "Please check.", fields: { email: "not valid" } } });
    render(<SignupForm />);
    type("Name", "Ada");
    type("Email", "ada@example.com");
    type("Password", "correct horse");
    fireEvent.click(screen.getByRole("button", { name: "Sign up" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Please check.");
    expect(screen.getByLabelText("Email")).toHaveAccessibleDescription("not valid");
  });
});

describe("LoginForm", () => {
  function submit() {
    type("Email", "ada@example.com");
    type("Password", "pw");
    fireEvent.click(screen.getByRole("button", { name: "Log in" }));
  }

  it("logs in and enters the portal", async () => {
    respond(204);
    render(<LoginForm />);
    submit();
    expect(screen.getByRole("button")).toBeDisabled();
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/dashboard"));
    expect(fetchMock.mock.calls[0][0]).toBe("/api/auth/login");
  });

  it("shows a rejected login and lets the user retry", async () => {
    respond(401, { error: { message: "Incorrect email or password." } });
    render(<LoginForm />);
    submit();
    expect(await screen.findByRole("alert")).toHaveTextContent("Incorrect email or password.");
    expect(screen.getByRole("button", { name: "Log in" })).toBeEnabled();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("explains a network failure", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    render(<LoginForm />);
    submit();
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn't reach the server/);
  });
});

describe("SessionRefresher", () => {
  it("re-renders the page once the session is renewed", async () => {
    respond(204);
    render(<SessionRefresher />);
    await waitFor(() => expect(router.refresh).toHaveBeenCalled());
    expect(fetchMock.mock.calls[0][0]).toBe("/api/auth/refresh");
  });

  it("goes to login when the session has ended", async () => {
    respond(401, { error: { message: "ended" } });
    render(<SessionRefresher />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
  });

  it("offers a retry, not a login, when the service is unavailable", async () => {
    respond(503, { error: { message: "down" } });
    render(<SessionRefresher />);
    expect(await screen.findByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("never sends two refreshes at once", async () => {
    let active = 0;
    let maxActive = 0;
    fetchMock.mockImplementation(async () => {
      maxActive = Math.max(maxActive, ++active);
      await new Promise((resolve) => setTimeout(resolve, 5));
      active--;
      return new Response(null, { status: 204 });
    });
    render(
      <>
        <SessionRefresher />
        <SessionRefresher />
      </>,
    );
    await waitFor(() => expect(router.refresh).toHaveBeenCalledTimes(2));
    expect(maxActive).toBe(1);
  });
});

describe("AuthProvider and UserMenu", () => {
  const renderMenu = () =>
    render(
      <AuthProvider user={ada}>
        <UserMenu />
      </AuthProvider>,
    );

  it("shows the user and logs out to the login page", async () => {
    respond(204);
    renderMenu();
    expect(screen.getByText("ada@example.com")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Log out" }));
    await waitFor(() => expect(hardNavigate).toHaveBeenCalledWith("/login"));
    expect(fetchMock.mock.calls[0][0]).toBe("/api/auth/logout");
  });

  it("reports a failed logout instead of pretending it worked", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    renderMenu();
    fireEvent.click(screen.getByRole("button", { name: "Log out" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Log out failed/);
    expect(hardNavigate).not.toHaveBeenCalled();
  });

  it("useAuth throws outside the provider", () => {
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    const Orphan = () => <>{useAuth().user.name}</>;
    expect(() => render(<Orphan />)).toThrow(/portal/);
  });
});
