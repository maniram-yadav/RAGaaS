/** The admin page with the network faked at `fetch`, behaving like STORY-050's endpoints. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AdminPage, { generateMetadata } from "../../../app/(portal)/admin/page";
import type { AdminConfig } from "../../../features/admin/types";
import { AuthProvider } from "../../../features/auth/AuthProvider";
import { hardNavigate } from "../../../features/auth/navigation";
import type { AuthUser } from "../../../features/auth/types";
import { json } from "../chat/helpers";

vi.mock("../../../features/auth/navigation", () => ({ hardNavigate: vi.fn() }));

const CONFIG = "/api/backend/admin/config";

let stored: AdminConfig;
let gets: number;
let puts: unknown[];
/** Answers the next PUT instead of saving it. */
let onPut: (() => Response | Promise<Response>) | null;
let onGet: (() => Response) | null;
let refreshStatus: number;

function merge(target: Record<string, unknown>, patch: Record<string, unknown>) {
  const merged = { ...target };
  for (const [key, value] of Object.entries(patch)) {
    merged[key] =
      value !== null && typeof value === "object"
        ? merge(merged[key] as Record<string, unknown>, value as Record<string, unknown>)
        : value;
  }
  return merged;
}

beforeEach(() => {
  stored = {
    db: { active: "postgres" },
    storage: {
      active: "local",
      local: { base_path: "./var/storage" },
      s3: { bucket: "", region: "" },
      gcs: { bucket: "" },
      azure: { container: "" },
    },
    llm: {
      active: "openai",
      model: "gpt-4o-mini",
      temperature: 0.2,
      max_tokens: 1024,
      embedding_active: "openai",
      embedding_model: "text-embedding-3-small",
    },
    payment: { active: "stripe" },
    retrieval: { top_k: 5 },
  };
  gets = 0;
  puts = [];
  onPut = null;
  onGet = null;
  refreshStatus = 204;
  vi.mocked(hardNavigate).mockClear();
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/auth/refresh") return new Response(null, { status: refreshStatus });
    if (url !== CONFIG) throw new Error(`Unexpected request to ${url}`);
    if (init?.method === "PUT") {
      const patch = JSON.parse(String(init.body));
      puts.push(patch);
      if (onPut) return onPut();
      stored = merge(stored, patch) as AdminConfig;
      return json({ config: stored, warnings: ["A warning of the backend."] });
    }
    gets++;
    return onGet?.() ?? json(stored);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderAs(role: AuthUser["role"]) {
  const user = { id: "1", email: "a@b.co", name: "Ada", role, org_id: null, created_at: "" };
  render(
    <AuthProvider user={user}>
      <AdminPage />
    </AuthProvider>,
  );
}

async function openForm() {
  renderAs("admin");
  await screen.findByLabelText("LLM provider");
}

const set = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const dialog = () => screen.findByRole("dialog", { name: "Review changes" });
const changes = async () =>
  within(within(await dialog()).getByRole("list", { name: "Changes" }))
    .getAllByRole("listitem")
    .map((item) => item.textContent);

async function previewAndApply() {
  click("Preview changes");
  await dialog();
  click("Apply changes");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

describe("viewing", () => {
  it("shows the active strategies and only the settings they use", async () => {
    await openForm();
    expect(screen.getByLabelText("Database")).toHaveDisplayValue("PostgreSQL");
    expect(screen.getByLabelText("Storage provider")).toHaveDisplayValue("Local disk");
    expect(screen.getByLabelText("Directory on the server")).toHaveValue("./var/storage");
    expect(screen.queryByLabelText("S3 bucket")).toBeNull();
    expect(screen.getByLabelText("LLM provider")).toHaveDisplayValue("OpenAI");
    expect(screen.getByLabelText("Model")).toHaveValue("gpt-4o-mini");
    expect(screen.getByLabelText("Temperature")).toHaveValue("0.2");
    expect(screen.getByLabelText("Maximum tokens per answer")).toHaveValue("1024");
    expect(screen.getByRole("button", { name: "Preview changes" })).toBeDisabled();
  });

  it("shows the payment provider, but offers no edit of it", async () => {
    await openForm();
    expect(screen.getByText("Payment provider: stripe")).toBeInTheDocument();
    expect(screen.getByText(/can't be changed yet/)).toBeInTheDocument();
    expect(screen.getAllByRole("combobox")).toHaveLength(3);
  });

  it("shows an active provider it doesn't know", async () => {
    stored.llm.active = "mistral";
    await openForm();
    expect(screen.getByLabelText("LLM provider")).toHaveDisplayValue("mistral");
  });

  it("is not indexed", () => {
    expect(generateMetadata().robots).toEqual({ index: false, follow: false });
  });
});

describe("changing", () => {
  it("previews the LLM provider and model, and saves them only once confirmed", async () => {
    await openForm();
    set("LLM provider", "anthropic");
    set("Model", " claude-haiku-4-5 ");
    click("Preview changes");

    expect(await changes()).toEqual([
      "LLM providerCurrent: OpenAINew: Anthropic",
      "ModelCurrent: gpt-4o-miniNew: claude-haiku-4-5",
    ]);
    expect(puts).toEqual([]);

    click("Apply changes");
    expect(await screen.findByText(/^Changes saved/)).toBeInTheDocument();
    expect(puts).toEqual([{ llm: { active: "anthropic", model: "claude-haiku-4-5" } }]);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("A warning of the backend.")).toBeInTheDocument();
    expect(screen.getByLabelText("LLM provider")).toHaveDisplayValue("Anthropic");
    expect(screen.getByRole("button", { name: "Preview changes" })).toBeDisabled();
  });

  it.each([
    ["Cancel", () => click("Cancel")],
    ["Escape", () => fireEvent.keyDown(window, { key: "Escape" })],
  ])("saves nothing if the preview is left with %s, and keeps the edits", async (_how, leave) => {
    await openForm();
    set("LLM provider", "ollama");
    click("Preview changes");
    await dialog();
    leave();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(puts).toEqual([]);
    expect(stored.llm.active).toBe("openai");
    expect(screen.getByLabelText("LLM provider")).toHaveValue("ollama");

    click("Discard changes");
    expect(screen.getByLabelText("LLM provider")).toHaveValue("openai");
  });

  it("sends numbers as numbers", async () => {
    await openForm();
    set("Temperature", "0");
    set("Maximum tokens per answer", "2048");
    await previewAndApply();
    expect(puts).toEqual([{ llm: { temperature: 0, max_tokens: 2048 } }]);
  });

  it("sends the settings of the selected storage only", async () => {
    await openForm();
    set("Directory on the server", "/elsewhere");
    set("Storage provider", "s3");
    expect(screen.queryByLabelText("Directory on the server")).toBeNull();
    set("S3 bucket", "files");
    set("S3 region", "eu-west-1");
    click("Preview changes");
    expect(await dialog()).toHaveTextContent(/S3 bucketCurrent: \(empty\)New: files/);
    expect(await dialog()).toHaveTextContent("No files are moved");
    click("Apply changes");
    await screen.findByText(/^Changes saved/);
    expect(puts).toEqual([
      { storage: { active: "s3", s3: { bucket: "files", region: "eu-west-1" } } },
    ]);
  });

  it("warns before a database switch that an administrator is needed there", async () => {
    await openForm();
    set("Database", "mongo");
    click("Preview changes");
    expect(await dialog()).toHaveTextContent(/No data is copied to MongoDB.*administrator role/);
  });

  it("points out a model that stays the same, but not one that changes too", async () => {
    await openForm();
    set("LLM provider", "anthropic");
    click("Preview changes");
    expect(await dialog()).toHaveTextContent(/model stays the same.*Anthropic/);
    click("Cancel");
    set("Model", "claude-haiku-4-5");
    click("Preview changes");
    expect(await dialog()).not.toHaveTextContent(/model stays the same/);
  });

  it("compares with what is stored at that moment, not when the page was opened", async () => {
    await openForm();
    set("LLM provider", "anthropic");
    set("Temperature", "0.7");
    // Another administrator was faster.
    stored = merge(stored, { llm: { active: "anthropic", temperature: 0.5 } }) as AdminConfig;
    click("Preview changes");
    expect(await changes()).toEqual(["TemperatureCurrent: 0.5New: 0.7"]);
    click("Cancel");

    set("Temperature", "0.9");
    stored = merge(stored, { llm: { temperature: 0.9 } }) as AdminConfig;
    click("Preview changes");
    expect(await screen.findByText("These values are already active.")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("can't be cancelled or sent twice while it is being saved", async () => {
    let respond!: (response: Response) => void;
    onPut = () => new Promise((resolve) => (respond = resolve));
    await openForm();
    set("LLM provider", "ollama");
    click("Preview changes");
    await dialog();
    click("Apply changes");
    expect(screen.getByRole("button", { name: "Applying…" })).toBeDisabled();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(await dialog()).toBeInTheDocument();
    await act(async () => respond(json({ config: stored, warnings: [] })));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(puts).toHaveLength(1);
  });
});

describe("invalid values", () => {
  it.each([
    ["Temperature", "warm", "Enter a number from 0 to 2."],
    ["Temperature", "2.1", "Enter a number from 0 to 2."],
    ["Temperature", "", "Enter a number from 0 to 2."],
    ["Maximum tokens per answer", "0", "Enter a whole number of at least 1."],
    ["Maximum tokens per answer", "1.5", "Enter a whole number of at least 1."],
    ["Model", " ", "This can't be empty."],
  ])("%s %j is refused before the preview", async (label, value, message) => {
    await openForm();
    set(label, value);
    click("Preview changes");
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.getByLabelText(label)).toHaveAccessibleDescription(message);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(puts).toEqual([]);
  });

  it("shows the backend's validation errors at their fields and keeps the edits", async () => {
    const message = "Can't be used: ANTHROPIC_API_KEY is not set";
    onPut = () =>
      json(
        {
          detail: [
            { type: "value_error", loc: ["body", "llm", "active"], msg: message },
            { type: "value_error", loc: ["body", "llm", "embedding_model"], msg: "Too old" },
          ],
        },
        422,
      );
    await openForm();
    set("LLM provider", "anthropic");
    await previewAndApply();

    expect(screen.getByRole("alert")).toHaveTextContent(/Nothing was saved/);
    expect(screen.getByLabelText("LLM provider")).toHaveAccessibleDescription(message);
    expect(screen.getByLabelText("LLM provider")).toHaveValue("anthropic");
    // Belongs to no field of the form.
    expect(screen.getByText("llm.embedding_model: Too old")).toBeInTheDocument();
    expect(screen.queryByText(/^Changes saved/)).toBeNull();

    set("LLM provider", "ollama");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("failures", () => {
  it.each(["member", "owner"] as const)("a %s sees no form and nothing is requested", (role) => {
    renderAs(role);
    expect(screen.getByRole("alert")).toHaveTextContent(/Only administrators/);
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(gets).toBe(0);
  });

  it("somebody who isn't an administrator anymore is told so", async () => {
    await openForm();
    set("LLM provider", "ollama");
    onPut = () => json({ detail: "Insufficient role" }, 403);
    await previewAndApply();
    expect(screen.getByRole("alert")).toHaveTextContent(
      /^Only administrators can see and change these settings\.$/,
    );
  });

  it("offers to load the settings again", async () => {
    onGet = () => json({ detail: "The service is temporarily unavailable." }, 503);
    renderAs("admin");
    expect(await screen.findByText(/could not be loaded.*temporarily unavailable/)).toBeVisible();
    onGet = null;
    click("Try again");
    expect(await screen.findByLabelText("LLM provider")).toBeInTheDocument();
  });

  it("no preview without the current settings", async () => {
    await openForm();
    set("LLM provider", "ollama");
    onGet = () => json({ detail: "Down" }, 503);
    click("Preview changes");
    expect(await screen.findByText("Down")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("a partly saved change leaves only the rest in the form", async () => {
    await openForm();
    set("LLM provider", "ollama");
    set("Database", "mongo");
    onPut = () => {
      stored = merge(stored, { llm: { active: "ollama" } }) as AdminConfig;
      return json({ detail: "The section 'db' could not be saved. Already saved: llm." }, 503);
    };
    await previewAndApply();
    expect(screen.getByRole("alert")).toHaveTextContent(
      /Already saved: llm\. What wasn't saved is still in the form/,
    );
    click("Preview changes");
    expect(await changes()).toEqual(["DatabaseCurrent: PostgreSQLNew: MongoDB"]);
  });

  it("says that a change was saved if only its response was lost", async () => {
    await openForm();
    set("LLM provider", "ollama");
    onPut = () => {
      stored = merge(stored, { llm: { active: "ollama" } }) as AdminConfig;
      throw new TypeError("Failed to fetch");
    };
    await previewAndApply();
    expect(screen.getByRole("alert")).toHaveTextContent(/But your changes were saved/);
    expect(screen.getByRole("button", { name: "Preview changes" })).toBeDisabled();
  });

  it("doesn't claim anything if it can't find out", async () => {
    await openForm();
    set("LLM provider", "ollama");
    onPut = () => {
      onGet = () => json({}, 503);
      throw new TypeError("Failed to fetch");
    };
    await previewAndApply();
    expect(screen.getByRole("alert")).toHaveTextContent(/Some changes may have been saved/);
  });

  it("renews an expired session while saving, and goes to the login if it is over", async () => {
    await openForm();
    set("LLM provider", "ollama");
    onPut = () => {
      onPut = null;
      return json({ detail: "Token expired" }, 401);
    };
    await previewAndApply();
    expect(screen.getByText(/^Changes saved/)).toBeInTheDocument();
    expect(puts).toHaveLength(2);

    set("LLM provider", "openai");
    refreshStatus = 401;
    onPut = () => json({ detail: "Token expired" }, 401);
    await previewAndApply();
    expect(hardNavigate).toHaveBeenCalledWith("/login");
    expect(stored.llm.active).toBe("ollama");
  });
});
