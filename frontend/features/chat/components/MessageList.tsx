import { memo, useEffect, useRef } from "react";

import { Button } from "../../../components/ui/Button";
import type { Turn } from "../types";
import { Markdown } from "./Markdown";
import { SpreadsheetBadge, isCitedSpreadsheet } from "./SpreadsheetBadge";

/** How far from the bottom, in pixels, still counts as reading the newest text. */
const NEAR_BOTTOM = 48;

export function MessageList({ turns, onRetry }: { turns: Turn[]; onRetry: () => void }) {
  const list = useRef<HTMLDivElement>(null);
  const following = useRef(true);

  // A new question always scrolls into view; more text only if the user hasn't scrolled up.
  useEffect(() => {
    following.current = true;
  }, [turns.length]);
  useEffect(() => {
    if (list.current && following.current) list.current.scrollTop = list.current.scrollHeight;
  }, [turns]);

  return (
    <div
      ref={list}
      role="log"
      aria-label="Conversation"
      // Screen readers wait for the complete answer.
      aria-busy={turns.at(-1)?.status === "streaming"}
      tabIndex={0}
      className="min-h-0 flex-1 space-y-6 overflow-y-auto p-6"
      onScroll={({ currentTarget: { scrollHeight, scrollTop, clientHeight } }) => {
        following.current = scrollHeight - scrollTop - clientHeight < NEAR_BOTTOM;
      }}
    >
      {turns.length === 0 ? (
        <p className="text-sm text-neutral-600">
          Ask a question about your documents. Answers cite the documents they come from.
        </p>
      ) : (
        turns.map((turn, index) => (
          <TurnView
            key={turn.id}
            turn={turn}
            onRetry={index === turns.length - 1 && turn.status === "failed" ? onRetry : undefined}
          />
        ))
      )}
    </div>
  );
}

const TurnView = memo(function TurnView({ turn, onRetry }: { turn: Turn; onRetry?: () => void }) {
  const spreadsheets = turn.sources.filter(isCitedSpreadsheet);
  return (
    <div className="space-y-4">
      <article
        aria-label="Your question"
        className="ml-auto w-fit max-w-[80%] whitespace-pre-wrap break-words rounded-card bg-brand-50 px-4 py-2"
      >
        {turn.question}
      </article>
      <article aria-label="Answer" className="space-y-3">
        {turn.answer ? (
          <Markdown spreadsheet={spreadsheets.length > 0}>{turn.answer}</Markdown>
        ) : null}
        {spreadsheets.length > 0 ? (
          <ul aria-label="Spreadsheets used" className="space-y-2">
            {spreadsheets.map((source) => (
              <li key={source.number}>
                <SpreadsheetBadge source={source} />
              </li>
            ))}
          </ul>
        ) : null}
        {turn.status === "streaming" ? (
          <p className="text-sm text-neutral-600">
            {turn.answer ? "Writing…" : "Searching your documents…"}
          </p>
        ) : null}
        {turn.status === "failed" ? (
          <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-danger">
            <p>
              {turn.answer ? "This answer is incomplete. " : null}
              {turn.error}
            </p>
            {onRetry ? (
              <Button variant="secondary" size="sm" onClick={onRetry}>
                Try again
              </Button>
            ) : null}
          </div>
        ) : null}
      </article>
    </div>
  );
});
