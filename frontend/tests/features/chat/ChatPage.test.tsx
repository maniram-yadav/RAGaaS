/** The chat page with the network faked at `fetch` and `XMLHttpRequest`. */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import ChatPage from "../../../app/(portal)/chat/page";
import type { DocumentStatus } from "../../../features/chat/types";
import {
  CONVERSATION_ID,
  FakeXhr,
  conversation,
  delta,
  done,
  json,
  sse,
  streamedResponse,
} from "./helpers";

vi.mock("../../../features/auth/navigation", () => ({ hardNavigate: vi.fn() }));

const NEW_CHAT = "/api/backend/chat/message/stream";
const SAME_CHAT = `/api/backend/chat/${CONVERSATION_ID}/message/stream`;

let documents: { id: string; filename: string; status: DocumentStatus }[];
let listFailure: Response | null;
let answers: Response[];
let asked: { url: string; message: string; signal: AbortSignal }[];

beforeEach(() => {
  documents = [];
  listFailure = null;
  answers = [];
  asked = [];
  FakeXhr.requests = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/auth/refresh") return new Response(null, { status: 204 });
    if (url === "/api/backend/documents") return listFailure ?? json(documents);
    asked.push({ url, message: JSON.parse(String(init?.body)).message, signal: init!.signal! });
    const answer = answers.shift();
    if (!answer) throw new TypeError("Failed to fetch");
    return answer;
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function nextAnswer() {
  const stream = streamedResponse();
  answers.push(stream.response);
  return stream;
}

const input = () => screen.getByRole("textbox", { name: "Your question" });
const send = () => screen.getByRole("button", { name: "Send" });

function ask(question: string) {
  fireEvent.change(input(), { target: { value: question } });
  fireEvent.click(send());
}

const choose = (...files: File[]) =>
  fireEvent.change(screen.getByLabelText("Upload documents"), { target: { files } });

const file = (name: string) => new File(["The kettle has a 27 month warranty."], name);

describe("asking", () => {
  it("shows the answer while it streams, then the final Markdown with its sources", async () => {
    const stream = nextAnswer();
    render(<ChatPage />);
    ask("  How long is the warranty? ");

    expect(screen.getByRole("article", { name: "Your question" })).toHaveTextContent(
      "How long is the warranty?",
    );
    expect(screen.getByText(/searching your documents/i)).toBeInTheDocument();
    expect(input()).toHaveValue("");

    await act(async () => stream.push(conversation + delta("It lasts ")));
    expect(await screen.findByText("It lasts")).toBeInTheDocument();
    expect(screen.getByRole("log")).toHaveAttribute("aria-busy", "true");
    await act(async () => stream.push(delta("**27 months** [1].")));
    expect((await screen.findByText("27 months")).tagName).toBe("STRONG");
    expect(screen.queryByRole("heading", { name: "Sources" })).toBeNull();

    await act(async () =>
      stream.push(done("It lasts **27 months** [1].\n\n## Sources\n\n- [1] `kettle.txt`, page 2")),
    );
    expect(await screen.findAllByRole("heading", { name: "Sources" })).toHaveLength(1);
    expect(screen.getByRole("listitem")).toHaveTextContent("[1] kettle.txt, page 2");
    expect(screen.getAllByText("27 months")).toHaveLength(1);
    expect(screen.getByRole("log")).toHaveAttribute("aria-busy", "false");
    expect(asked).toMatchObject([{ url: NEW_CHAT, message: "How long is the warranty?" }]);
  });

  it("asks one question at a time and continues the same conversation", async () => {
    const first = nextAnswer();
    render(<ChatPage />);
    ask("One?");
    fireEvent.change(input(), { target: { value: "Two?" } });
    expect(send()).toBeDisabled();
    fireEvent.keyDown(input(), { key: "Enter" });
    await act(async () => first.push(conversation + done("First.")));
    await screen.findByText("First.");
    expect(asked).toHaveLength(1);
    expect(input()).toHaveValue("Two?");

    nextAnswer().push(conversation + done("Second."));
    fireEvent.click(send());
    expect(await screen.findByText("Second.")).toBeInTheDocument();
    expect(screen.getByText("First.")).toBeInTheDocument();
    expect(asked[1]).toMatchObject({ url: SAME_CHAT, message: "Two?" });
  });

  it("sends with Enter, but not with Shift+Enter, while composing, or when blank", async () => {
    render(<ChatPage />);
    fireEvent.change(input(), { target: { value: "   " } });
    fireEvent.keyDown(input(), { key: "Enter" });
    fireEvent.change(input(), { target: { value: "Hi" } });
    fireEvent.keyDown(input(), { key: "Enter", shiftKey: true });
    fireEvent.keyDown(input(), { key: "Enter", isComposing: true });
    expect(screen.queryByRole("article")).toBeNull();

    nextAnswer().push(conversation + done("Hello."));
    fireEvent.keyDown(input(), { key: "Enter" });
    expect(await screen.findByText("Hello.")).toBeInTheDocument();
  });

  it("keeps the partial answer of a failed stream and retries in the same conversation", async () => {
    nextAnswer().push(
      conversation +
        delta("Half an") +
        sse("error", { detail: "Could not be generated.", conversation_id: CONVERSATION_ID }),
    );
    render(<ChatPage />);
    ask("Why?");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This answer is incomplete. Could not be generated.",
    );
    expect(screen.getByText("Half an")).toBeInTheDocument();

    nextAnswer().push(conversation + done("Whole."));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Whole.")).toBeInTheDocument();
    expect(screen.queryByText("Half an")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getAllByRole("article", { name: "Your question" })).toHaveLength(1);
    expect(asked[1]).toMatchObject({ url: SAME_CHAT, message: "Why?" });
  });

  it("reports a connection lost in the middle of an answer", async () => {
    const stream = nextAnswer();
    render(<ChatPage />);
    ask("Why?");
    await act(async () => stream.push(conversation + delta("Half")));
    await screen.findByText("Half");
    await act(async () => stream.fail());
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn't reach the server/i);
  });

  it("starts a new conversation after the current one was deleted", async () => {
    nextAnswer().push(conversation + done("First."));
    render(<ChatPage />);
    ask("One?");
    await screen.findByText("First.");

    answers.push(json({ detail: "Conversation not found" }, 404));
    ask("Two?");
    expect(await screen.findByRole("alert")).toHaveTextContent(/start a new conversation/i);
    nextAnswer().push(conversation + done("Second."));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("Second.");
    expect(asked.map(({ url }) => url)).toEqual([NEW_CHAT, SAME_CHAT, NEW_CHAT]);
  });

  it("aborts the request when the page is left", async () => {
    nextAnswer();
    const { unmount } = render(<ChatPage />);
    ask("Why?");
    await waitFor(() => expect(asked).toHaveLength(1));
    expect(asked[0].signal.aborted).toBe(false);
    unmount();
    expect(asked[0].signal.aborted).toBe(true);
  });
});

describe("documents", () => {
  it("shows upload progress and follows the document until it is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<ChatPage />);
    expect(await screen.findByText("No documents yet.")).toBeInTheDocument();

    choose(file("kettle.txt"));
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(1));
    const [request] = FakeXhr.requests;
    expect(request.url).toBe("/api/backend/documents/upload");
    expect((request.body!.get("file") as File).name).toBe("kettle.txt");
    act(() => request.progress(1, 4));
    expect(screen.getByRole("progressbar", { name: "Uploading kettle.txt" })).toHaveValue(0.25);
    expect(screen.getByText("Uploading, 25%")).toBeInTheDocument();
    act(() => request.progress(4, 4));
    expect(screen.getByText("Saving…")).toBeInTheDocument();

    documents = [{ id: "1", filename: "kettle.txt", status: "uploaded" }];
    await act(async () => request.respond(201, documents[0]));
    expect(await screen.findByText("Waiting to be processed")).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).toBeNull();

    for (const [status, label] of [["processing", "Processing"], ["ready", "Ready"]] as const) {
      documents = [{ ...documents[0], status }];
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5_000);
      });
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getAllByText("kettle.txt")).toHaveLength(1);
  });

  it("says when processing failed", async () => {
    documents = [{ id: "1", filename: "a.csv", status: "failed" }];
    render(<ChatPage />);
    expect(await screen.findByText("Processing failed. Not used for answers.")).toBeInTheDocument();
  });

  it("rejects unsupported dropped files without sending them", async () => {
    render(<ChatPage />);
    fireEvent.drop(screen.getByTestId("drop-zone"), {
      dataTransfer: { files: [file("virus.exe"), file("ok.txt")] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/isn't supported/);
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(1));
    expect((FakeXhr.requests[0].body!.get("file") as File).name).toBe("ok.txt");
    fireEvent.click(screen.getByRole("button", { name: "Dismiss virus.exe" }));
    expect(screen.queryByText("virus.exe")).toBeNull();
  });

  it.each([
    [413, "File size 9 bytes exceeds the 8 byte limit"],
    [415, "Unsupported file type: '.txt'"],
  ])("shows the server's %i message, then goes on with the next file", async (status, detail) => {
    render(<ChatPage />);
    choose(file("a.txt"), file("b.txt"));
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(1));
    expect(within(screen.getByRole("list", { name: "Uploads" })).getByText("Waiting…")).toBeVisible();
    await act(async () => FakeXhr.requests[0].respond(status, { detail }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^The server /);
    expect(alert).toHaveTextContent(detail);
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(2));
  });

  it("reports an upload that lost its connection", async () => {
    render(<ChatPage />);
    choose(file("a.txt"));
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(1));
    await act(async () => FakeXhr.requests[0].onerror?.());
    expect(await screen.findByRole("alert")).toHaveTextContent(/couldn't reach the server/i);
  });

  it("renews an expired session and sends the file again", async () => {
    render(<ChatPage />);
    choose(file("a.txt"));
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(1));
    await act(async () => FakeXhr.requests[0].respond(401, { detail: "Not authenticated" }));
    await waitFor(() => expect(FakeXhr.requests).toHaveLength(2));
    expect(FakeXhr.requests[1].body).toBe(FakeXhr.requests[0].body);
  });

  it("offers to reload a list that could not be loaded", async () => {
    listFailure = json({ detail: "Down for now" }, 503);
    render(<ChatPage />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Down for now");
    listFailure = null;
    documents = [{ id: "1", filename: "kettle.txt", status: "ready" }];
    fireEvent.click(screen.getByRole("button", { name: "Reload documents" }));
    expect(await screen.findByText("kettle.txt")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
