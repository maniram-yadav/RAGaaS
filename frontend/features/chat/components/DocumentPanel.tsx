"use client";

import { Button } from "../../../components/ui/Button";
import type { DocumentStatus } from "../types";
import { useDocuments } from "../useDocuments";
import { UploadWidget } from "./UploadWidget";

const STATUS: Record<DocumentStatus, { label: string; className: string }> = {
  uploaded: { label: "Waiting to be processed", className: "text-neutral-600" },
  processing: { label: "Processing", className: "text-neutral-600" },
  ready: { label: "Ready", className: "text-success" },
  failed: { label: "Processing failed. Not used for answers.", className: "text-danger" },
  deleting: { label: "Being deleted", className: "text-neutral-600" },
};

/** Uploads, and which documents can be asked about. */
export function DocumentPanel() {
  const { documents, error, uploads, upload, dismiss, reload } = useDocuments();

  return (
    <section aria-label="Documents" className="min-h-0 space-y-4 overflow-y-auto">
      <div>
        <h2 className="text-lg font-semibold text-foreground">Documents</h2>
        <p className="text-sm text-neutral-600">Only documents that are ready are used for answers.</p>
      </div>
      <UploadWidget uploads={uploads} onFiles={upload} onDismiss={dismiss} />

      {error ? (
        <div role="alert" className="space-y-2 text-sm text-danger">
          <p>Your documents could not be loaded. {error}</p>
          <Button variant="secondary" size="sm" onClick={() => void reload()}>
            Reload documents
          </Button>
        </div>
      ) : null}
      {documents === null ? (
        error ? null : <p className="text-sm text-neutral-600">Loading documents…</p>
      ) : documents.length === 0 ? (
        <p className="text-sm text-neutral-600">No documents yet.</p>
      ) : (
        <ul aria-label="Your documents" className="divide-y divide-neutral-200 text-sm">
          {documents.toReversed().map(({ id, filename, status }) => (
            <li key={id} className="py-2">
              <p className="break-words text-foreground">{filename}</p>
              <p className={STATUS[status].className}>{STATUS[status].label}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
