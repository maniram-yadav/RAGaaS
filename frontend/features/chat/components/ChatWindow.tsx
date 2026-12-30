"use client";

import { useState, type FormEvent, type KeyboardEvent } from "react";

import { Button } from "../../../components/ui/Button";
import { useChat } from "../useChat";
import { MessageList } from "./MessageList";

export function ChatWindow() {
  const { turns, busy, ask, retry } = useChat();
  const [draft, setDraft] = useState("");
  const question = draft.trim();

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy || !question) return;
    ask(question);
    setDraft("");
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // While composing (e.g. Japanese), Enter only confirms the typed word.
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.currentTarget.form?.requestSubmit();
  }

  return (
    <section
      aria-label="Chat"
      className="flex h-full min-h-0 flex-col rounded-card border border-neutral-200 bg-background shadow-sm"
    >
      <MessageList turns={turns} onRetry={retry} />
      <form onSubmit={handleSubmit} className="flex items-end gap-3 border-t border-neutral-200 p-4">
        <textarea
          aria-label="Your question"
          placeholder="Ask a question about your documents"
          rows={2}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={handleKeyDown}
          className="min-w-0 flex-1 resize-none rounded-md border border-neutral-300 px-3 py-2 text-sm"
        />
        <Button type="submit" disabled={busy || !question}>
          Send
        </Button>
      </form>
    </section>
  );
}
