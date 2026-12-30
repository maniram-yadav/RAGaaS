/** The parts of the backend's document and chat responses this feature uses. */

export type DocumentStatus = "uploaded" | "processing" | "ready" | "failed" | "deleting";

export interface DocumentSummary {
  id: string;
  filename: string;
  status: DocumentStatus;
}

/** Something the model was given for an answer. */
export interface AnswerSource {
  /** The `n` of the answer's `[n]` markers. */
  number: number;
  cited: boolean;
  /** The file name. */
  source: string;
  /** Null if the source isn't a spreadsheet, or the answer predates this field. */
  table: {
    /** Null for a CSV file. */
    sheet: string | null;
    /** Can be empty, e.g. if rows were counted. */
    columns: string[];
  } | null;
}

/** The events of the backend's `/message/stream` routes (docs/features/chat-endpoint.md). */
export type AnswerEvent =
  | { event: "conversation"; data: { conversation_id: string } }
  | { event: "delta"; data: { text: string } }
  /** `content_markdown` replaces the deltas. It includes the list of cited sources. */
  | {
      event: "done";
      data: {
        conversation_id: string;
        message: { content_markdown: string; sources: AnswerSource[] | null };
      };
    }
  | { event: "error"; data: { detail: string; conversation_id: string } };

/** A question and its answer so far. */
export interface Turn {
  id: string;
  question: string;
  /** Markdown. */
  answer: string;
  /** Empty until `status` is `done`. */
  sources: AnswerSource[];
  status: "streaming" | "done" | "failed";
  /** Set if `status` is `failed`. */
  error: string | null;
}
