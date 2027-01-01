import { Button } from "../../../components/ui/Button";
import { Modal } from "../../../components/ui/Modal";
import { consequences } from "../settings";
import type { ConfigChange } from "../types";

interface ChangePreviewProps {
  changes: ConfigChange[] | null;
  busy: boolean;
  onCancel: () => void;
  onApply: () => void;
}

/** Shows every change with its current and new value. Nothing is saved before "Apply changes". */
export function ChangePreview({ changes, busy, onCancel, onApply }: ChangePreviewProps) {
  const notes = consequences(changes ?? []);
  return (
    <Modal open={changes !== null} onClose={onCancel} title="Review changes">
      <div className="max-h-[70vh] space-y-4 overflow-y-auto text-sm">
        <p className="text-neutral-600">These settings apply to every organization.</p>
        <ul aria-label="Changes" className="divide-y divide-neutral-200">
          {changes?.map(({ path, label, from, to }) => (
            <li key={path} className="space-y-1 py-2">
              <p className="font-medium text-foreground">{label}</p>
              <p className="break-words text-neutral-600">
                Current: <del>{from}</del>
              </p>
              <p className="break-words text-foreground">
                New: <ins className="font-medium no-underline">{to}</ins>
              </p>
            </li>
          ))}
        </ul>
        {notes.length > 0 ? (
          <div className="rounded-md border border-warning p-3 text-foreground">
            <p className="font-medium">Before you apply</p>
            <ul className="list-disc space-y-1 pl-5">
              {notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
      <div className="mt-6 flex justify-end gap-2">
        {/* Moves the keyboard focus into the dialog, to the button that changes nothing. */}
        <Button autoFocus variant="secondary" size="sm" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
        <Button size="sm" disabled={busy} onClick={onApply}>
          {busy ? "Applying…" : "Apply changes"}
        </Button>
      </div>
    </Modal>
  );
}
