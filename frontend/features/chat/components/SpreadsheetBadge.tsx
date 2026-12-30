import { useState } from "react";

import type { AnswerSource } from "../types";

type SpreadsheetSource = AnswerSource & { table: NonNullable<AnswerSource["table"]> };

/** How many columns are named before the rest has to be asked for. */
const MAX_COLUMNS = 4;

/** Like the answer's own list of sources, badges leave out what the answer didn't use. */
export const isCitedSpreadsheet = (source: AnswerSource): source is SpreadsheetSource =>
  source.cited && Boolean(source.table);

/** Says which file, sheet and columns an answer comes from. */
export function SpreadsheetBadge({ source: { number, source, table } }: { source: SpreadsheetSource }) {
  const [expanded, setExpanded] = useState(false);
  const { sheet, columns } = table;
  const shown = expanded ? columns : columns.slice(0, MAX_COLUMNS);
  const hidden = columns.length - MAX_COLUMNS;

  return (
    <div className="flex w-fit max-w-full items-start gap-2 rounded-card border border-brand-200 bg-brand-50 px-3 py-1.5 text-sm text-brand-900">
      <svg
        aria-hidden="true"
        viewBox="0 0 16 16"
        className="mt-0.5 h-4 w-4 shrink-0 fill-none stroke-brand-600"
      >
        <path d="M2 2.5h12v11H2zM2 6h12M2 9.75h12M6.5 6v7.5" />
      </svg>
      <p className="min-w-0 break-words">
        [{number}] From spreadsheet <strong>{source}</strong>
        {sheet === null ? null : (
          <>
            , sheet <strong>“{sheet}”</strong>
          </>
        )}
        {shown.map((column, index) => (
          <span key={index}>
            {index > 0 ? ", " : columns.length === 1 ? ", column " : ", columns "}
            <strong>“{column}”</strong>
          </span>
        ))}
        {hidden > 0 ? (
          <>
            {" "}
            <button
              type="button"
              aria-expanded={expanded}
              onClick={() => setExpanded(!expanded)}
              className="text-brand-700 underline"
            >
              {expanded ? "Show fewer columns" : `and ${hidden} more`}
            </button>
          </>
        ) : null}
      </p>
    </div>
  );
}
