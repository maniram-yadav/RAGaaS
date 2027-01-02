/** The billing page with the network faked at `fetch`, behaving like STORY-055's endpoints. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import BillingPage, { generateMetadata } from "../../../app/(portal)/billing/page";
import { AuthProvider } from "../../../features/auth/AuthProvider";
import type { AuthUser } from "../../../features/auth/types";
import type { Cancellation, Subscription } from "../../../features/billing/types";
import { json } from "../chat/helpers";
import { subscription } from "./helpers";

let stored: Subscription[];
let onList: (() => Response) | null;
let onCancel: () => Response | Promise<Response>;
let lists: number;
let cancellations: unknown[];

const canceled = (fields: Partial<Cancellation> = {}) =>
  json({
    subscription_id: subscription().id,
    status: "active",
    current_period_end: "2027-02-10T12:00:00Z",
    cancel_at_period_end: true,
    ...fields,
  });

beforeEach(() => {
  stored = [];
  onList = null;
  onCancel = () => canceled();
  lists = 0;
  cancellations = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/backend/billing/subscriptions") {
      lists++;
      return onList?.() ?? json(stored);
    }
    if (url === "/api/backend/billing/cancel") {
      cancellations.push(JSON.parse(String(init?.body)));
      return onCancel();
    }
    throw new Error(`Unexpected request to ${url}`);
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

async function open(
  checkout?: string,
  { role = "owner", org_id = "org" }: Partial<Pick<AuthUser, "role" | "org_id">> = {},
) {
  window.history.replaceState(null, "", `/billing?tab=1${checkout ? `&checkout=${checkout}` : ""}`);
  const user = { id: "1", email: "a@b.co", name: "Ada", role, org_id, created_at: "" };
  const page = await BillingPage({ searchParams: Promise.resolve({ checkout }) });
  await act(async () => void render(<AuthProvider user={user}>{page}</AuthProvider>));
}

const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

describe("subscriptions", () => {
  it("shows the status and the invoices", async () => {
    stored = [
      subscription({
        invoices: [
          { id: "i2", amount: -500, currency: "USD", status: "open", issued_at: "2027-01-12T12:00:00Z" },
          { id: "i1", amount: 2_900, currency: "USD", status: "paid", issued_at: "2027-01-10T12:00:00Z" },
        ],
      }),
    ];
    await open();
    const card = screen.getByRole("group", { name: "Subscription: Pro" });
    expect(card).toHaveTextContent("Status: Active");
    expect(card).toHaveTextContent("The current period ends on February 10, 2027.");
    const rows = within(card).getAllByRole("row").slice(1);
    expect(rows.map((row) => row.textContent)).toEqual([
      "January 12, 2027-$5.00Open",
      "January 10, 2027$29.00Paid",
    ]);
    expect(screen.queryByText("No paid plan")).toBeNull();
  });

  it("doesn't promise a renewal, as a cancellation isn't in the list", async () => {
    stored = [subscription()];
    await open();
    expect(screen.queryByText(/renews/i)).toBeNull();
    expect(screen.getByText(/only shown here once it has ended/)).toBeInTheDocument();
  });

  it("links to the plans if nothing is running, and separates what is over", async () => {
    stored = [subscription({ status: "canceled", plan: { id: "x", name: null } })];
    await open();
    expect(screen.getByRole("link", { name: "Compare plans" })).toHaveAttribute("href", "/pricing");
    expect(screen.getByRole("heading", { name: "Past subscriptions" })).toBeInTheDocument();
    expect(screen.getByText("Plan no longer offered")).toBeInTheDocument();
    expect(screen.getByText("Status: Ended")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("warns about several running ones", async () => {
    stored = [subscription(), subscription({ id: "2", status: "past_due", current_period_end: null })];
    await open();
    expect(screen.getByText(/2 running subscriptions/)).toBeInTheDocument();
  });

  it("can load again after an error", async () => {
    onList = () => json({ detail: "Try later." }, 503);
    await open();
    expect(screen.getByRole("alert")).toHaveTextContent(/could not be loaded. Try later./);
    onList = null;
    click("Try again");
    expect(await screen.findByText("No paid plan")).toBeInTheDocument();
  });

  it("isn't requested for members who may not see it", async () => {
    await open(undefined, { role: "member" });
    expect(screen.getByRole("alert")).toHaveTextContent(/Only an owner or administrator/);
    expect(lists).toBe(0);
  });

  it("is shown to a member without an organization", async () => {
    await open(undefined, { role: "member", org_id: null });
    expect(screen.getByText("No paid plan")).toBeInTheDocument();
  });

  it("is not indexed", () => {
    expect(generateMetadata().robots).toEqual({ index: false, follow: false });
  });
});

describe("coming back from the payment page", () => {
  beforeEach(() => void vi.useFakeTimers());

  it("says that the plan is active only once the API does", async () => {
    await open("success");
    expect(screen.getByText(/Waiting for the payment provider/)).toBeInTheDocument();
    expect(screen.queryByText("Compare plans")).toBeNull();

    stored = [subscription({ status: "pending" })];
    await pass(3_000);
    expect(screen.getByText("Status: Waiting for payment")).toBeInTheDocument();
    expect(screen.queryByText(/is active/)).toBeNull();

    stored = [subscription()];
    await pass(3_000);
    expect(screen.getByText("Thank you! Your Pro subscription is active.")).toBeInTheDocument();
    expect(screen.queryByText(/Waiting for the payment provider/)).toBeNull();
    // Reloading the page doesn't thank again.
    expect(window.location.search).toBe("?tab=1");

    const before = lists;
    await pass(60_000);
    expect(lists).toBe(before);
  });

  it("isn't taken for a payment of a subscription that is over", async () => {
    stored = [subscription({ status: "canceled" })];
    await open("success");
    expect(screen.getByText(/Waiting for the payment provider/)).toBeInTheDocument();
  });

  it("gives up after a minute, warns against paying twice, and can check again", async () => {
    await open("success");
    await pass(60_000);
    expect(screen.getByText(/don't pay again/)).toBeInTheDocument();
    expect(window.location.search).toContain("checkout=success");
    const before = lists;
    await pass(60_000);
    expect(lists).toBe(before);

    click("Check again");
    await pass(0);
    expect(screen.getByText(/Waiting for the payment provider/)).toBeInTheDocument();
    stored = [subscription()];
    await pass(3_000);
    expect(screen.getByText(/subscription is active/)).toBeInTheDocument();
  });

  it("keeps checking after a failed request", async () => {
    onList = () => json({ detail: "Try later." }, 503);
    await open("success");
    onList = null;
    stored = [subscription()];
    await pass(3_000);
    expect(screen.getByText(/subscription is active/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("without paying says so once, and doesn't wait", async () => {
    await open("canceled");
    expect(screen.getByText(/left the payment page without buying/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Compare plans" })).toBeInTheDocument();
    expect(window.location.search).toBe("?tab=1");
    await pass(10_000);
    expect(lists).toBe(1);
  });
});

describe("canceling", () => {
  async function openDialog(fields: Partial<Subscription> = {}) {
    stored = [subscription(fields)];
    await open();
    click("Cancel subscription");
    return screen.getByRole("dialog");
  }
  const confirm = () =>
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel subscription" }),
    );

  it("asks first, then shows when the subscription ends", async () => {
    const dialog = await openDialog();
    expect(dialog).toHaveTextContent(/until the end of the current period, February 10, 2027/);
    expect(cancellations).toEqual([]);

    confirm();
    expect(await screen.findByText(/won't be renewed, and ends on February 10, 2027/)).toBeInTheDocument();
    expect(cancellations).toEqual([{ subscription_id: subscription().id }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("button", { name: "Cancel subscription" })).toBeNull();
  });

  it("replaces the thanks for a purchase", async () => {
    stored = [subscription()];
    await open("success");
    expect(screen.getByText(/subscription is active/)).toBeInTheDocument();
    click("Cancel subscription");
    confirm();
    expect(await screen.findByText(/You canceled this subscription/)).toBeInTheDocument();
    expect(screen.queryByText(/subscription is active/)).toBeNull();
  });

  it("changes nothing if the user keeps it", async () => {
    await openDialog();
    click("Keep subscription");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(cancellations).toEqual([]);
  });

  it("says that PayPal ends it at once", async () => {
    onCancel = () => canceled({ status: "canceled", cancel_at_period_end: false });
    const dialog = await openDialog({ provider: "paypal" });
    expect(dialog).toHaveTextContent(/ends the subscription at once/);
    expect(dialog).not.toHaveTextContent(/until the end/);
    confirm();
    expect(await screen.findByText(/and it has ended/)).toBeInTheDocument();
    expect(screen.getByText("Status: Ended")).toBeInTheDocument();
  });

  it("doesn't promise the rest of the period if it isn't active", async () => {
    expect(await openDialog({ provider: "razorpay", status: "past_due" })).toHaveTextContent(
      /may end at once/,
    );
  });

  it.each([
    [() => json({ detail: "No running subscription found" }, 404), /no longer running/],
    [() => json({ detail: "The provider can't be reached." }, 503), /can't be reached.*isn't certain/],
    [() => Promise.reject(new TypeError("Failed to fetch")), /couldn't reach the server.*isn't certain/],
  ])("shows a failure in the dialog (%#)", async (answer, message) => {
    onCancel = answer;
    await openDialog();
    confirm();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(message));
    expect(screen.queryByText(/You canceled/)).toBeNull();
  });
});
