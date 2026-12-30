"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ChatApiError, errorMessage, streamAnswer } from "./api";
import type { Turn } from "./types";

/** One conversation, held in memory. It is created by the first question. */
export function useChat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const conversationId = useRef<string | null>(null);
  const controller = useRef<AbortController | null>(null);

  // Leaving the page aborts the request, which also stops the model.
  useEffect(() => () => controller.current?.abort(), []);

  const answer = useCallback(async (id: string, question: string) => {
    const { signal } = (controller.current = new AbortController());
    const update = (change: (turn: Turn) => Partial<Turn>) =>
      setTurns((all) => all.map((turn) => (turn.id === id ? { ...turn, ...change(turn) } : turn)));

    try {
      for await (const { event, data } of streamAnswer(question, conversationId.current, signal)) {
        if (event === "conversation") conversationId.current = data.conversation_id;
        else if (event === "delta") update((turn) => ({ answer: turn.answer + data.text }));
        else if (event === "done") {
          const { content_markdown, sources } = data.message;
          update(() => ({ answer: content_markdown, sources: sources ?? [], status: "done" }));
        }
      }
    } catch (error) {
      if (signal.aborted) return;
      if (error instanceof ChatApiError && error.status === 404) conversationId.current = null;
      update(() => ({ status: "failed", error: errorMessage(error) }));
    }
  }, []);

  const last = turns.at(-1);
  const busy = last?.status === "streaming";

  /** Call only while not `busy`. */
  function ask(question: string) {
    const id = crypto.randomUUID();
    setTurns((all) => [
      ...all,
      { id, question, answer: "", sources: [], status: "streaming", error: null },
    ]);
    void answer(id, question);
  }

  /** Asks the last question again, in the same conversation, if it failed. */
  function retry() {
    if (last?.status !== "failed") return;
    setTurns((all) => [...all.slice(0, -1), { ...last, answer: "", status: "streaming", error: null }]);
    void answer(last.id, last.question);
  }

  return { turns, busy, ask, retry };
}
