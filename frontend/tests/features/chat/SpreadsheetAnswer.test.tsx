/** Answers from spreadsheets on the chat page (STORY-034), with the network faked at `fetch`. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatPage from "../../../app/(portal)/chat/page";
import type { AnswerSource } from "../../../features/chat/types";
import { CONVERSATION_ID, conversation, delta, done, json, sse, streamedResponse } from "./helpers";

// As the backend renders them (backend/app/domain/generation/tables.py).
const SUM = `The North region made **0.3**.

Computed from \`orders.xlsx\`, sheet \`Orders 2024\` [1]:

| Sum of Revenue | Matching rows |
| --- | --- |
| 0.3 | 2 |

- Conditions applied: Region = "North".

## Sources

- [1] \`orders.xlsx\``;

const source = (
  table: AnswerSource["table"],
  overrides: Partial<AnswerSource> = {},
): AnswerSource => ({ number: 1, cited: true, source: "orders.xlsx", table, ...overrides });

let answers: Response[];

beforeEach(() => {
  answers = [];
  vi.stubGlobal("fetch", async (url: string) =>
    url === "/api/backend/documents" ? json([]) : answers.shift()!,
  );
});

afterEach(() => vi.unstubAllGlobals());

function nextAnswer(...events: string[]) {
  const stream = streamedResponse();
  answers.push(stream.response);
  stream.push(conversation + events.join(""));
  return stream;
}

function ask() {
  render(<ChatPage />);
  fireEvent.change(screen.getByRole("textbox", { name: "Your question" }), {
    target: { value: "What did the North make?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}

async function show(markdown: string, sources: AnswerSource[] | null) {
  nextAnswer(done(markdown, sources));
  ask();
  await screen.findByRole("heading", { name: "Sources" });
}

const badges = () =>
  within(screen.getByRole("list", { name: "Spreadsheets used" })).getAllByRole("listitem");

describe("an answer from a spreadsheet", () => {
  it("arrives without deltas and shows a table and a badge with sheet and column", async () => {
    const stream = nextAnswer();
    ask();
    expect(await screen.findByText("Searching your documents…")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Spreadsheets used" })).toBeNull();

    await act(async () =>
      stream.push(done(SUM, [source({ sheet: "Orders 2024", columns: ["Revenue"] })])),
    );

    const result = await screen.findByRole("group", { name: "Spreadsheet result" });
    expect(within(result).getByRole("columnheader", { name: "Sum of Revenue" })).toBeVisible();
    expect(within(result).getByRole("cell", { name: "0.3" })).toBeVisible();
    // Scrollable by keyboard.
    expect(result).toHaveAttribute("tabindex", "0");
    expect(badges().map((badge) => badge.textContent)).toEqual([
      "[1] From spreadsheet orders.xlsx, sheet “Orders 2024”, column “Revenue”",
    ]);
    expect(screen.queryByText("Searching your documents…")).toBeNull();
    expect(screen.getByRole("log")).toHaveAttribute("aria-busy", "false");
  });

  it.each([
    ["a CSV file", { sheet: null, columns: ["Revenue"] }, ", column “Revenue”"],
    ["several columns", { sheet: null, columns: ["Region", "Net, EUR"] }, ", columns “Region”, “Net, EUR”"],
    ["no columns", { sheet: "Orders 2024", columns: [] }, ", sheet “Orders 2024”"],
    ["neither sheet nor columns", { sheet: null, columns: [] }, ""],
  ])("has a readable badge for %s", async (_, table, expected) => {
    await show(SUM, [source(table)]);
    expect(badges()[0].textContent).toBe(`[1] From spreadsheet orders.xlsx${expected}`);
  });

  it("shortens a long list of columns until all are asked for", async () => {
    // Column names needn't be unique.
    await show(SUM, [source({ sheet: null, columns: ["A", "B", "C", "D", "E", "A"] })]);
    expect(badges()[0]).toHaveTextContent(/columns “A”, “B”, “C”, “D” and 2 more$/);

    const more = screen.getByRole("button", { name: "and 2 more" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(more);
    expect(badges()[0]).toHaveTextContent(/“D”, “E”, “A” Show fewer columns$/);
    fireEvent.click(screen.getByRole("button", { name: "Show fewer columns", expanded: true }));
    expect(badges()[0]).not.toHaveTextContent("“E”");
  });

  it("shows four columns without a button", async () => {
    await show(SUM, [source({ sheet: null, columns: ["A", "B", "C", "D"] })]);
    expect(badges()[0]).toHaveTextContent(/“D”$/);
    expect(within(badges()[0]).queryByRole("button")).toBeNull();
  });

  it("has a badge for each cited spreadsheet only", async () => {
    const table = { sheet: null, columns: ["Revenue"] };
    await show(SUM, [
      source(table),
      source(null, { number: 2, source: "notes.pdf" }),
      source(table, { number: 3, source: "unused.csv", cited: false }),
      source(table, { number: 4, source: "costs.csv" }),
    ]);
    expect(badges().map((badge) => badge.textContent)).toEqual([
      "[1] From spreadsheet orders.xlsx, column “Revenue”",
      "[4] From spreadsheet costs.csv, column “Revenue”",
    ]);
  });

  it("gets its badge after a failed first attempt", async () => {
    nextAnswer(sse("error", { detail: "Could not be generated.", conversation_id: CONVERSATION_ID }));
    ask();
    const retry = await screen.findByRole("button", { name: "Try again" });
    nextAnswer(done(SUM, [source({ sheet: null, columns: ["Revenue"] })]));
    fireEvent.click(retry);
    expect(await screen.findByRole("list", { name: "Spreadsheets used" })).toBeInTheDocument();
  });
});

describe("any other answer looks as before", () => {
  it.each([
    ["an ordinary document", [source(null, { source: "notes.pdf" })]],
    ["a spreadsheet answer stored without its table", [source(null)]],
    ["an uncited spreadsheet", [source({ sheet: null, columns: ["Revenue"] }, { cited: false })]],
    ["no sources", []],
    ["sources that are null", null],
  ])("with %s", async (_, sources) => {
    await show(SUM, sources);
    expect(screen.getByRole("table").parentElement).toHaveClass("overflow-x-auto", { exact: true });
    expect(screen.queryByRole("group", { name: "Spreadsheet result" })).toBeNull();
    expect(screen.queryByRole("list", { name: "Spreadsheets used" })).toBeNull();
  });

  it("while text is still streaming", async () => {
    nextAnswer(delta("| A | B |\n|---|---|\n| 1 | 2 |"));
    ask();
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Spreadsheets used" })).toBeNull();
  });
});
