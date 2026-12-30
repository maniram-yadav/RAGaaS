"use client";

import { useRef, useState, type DragEvent } from "react";

import { Button } from "../../../components/ui/Button";
import { cn } from "../../../lib/cn";
import { ALLOWED_EXTENSIONS, MAX_UPLOAD_SIZE_LABEL } from "../uploadValidation";
import type { Upload } from "../useDocuments";

interface UploadWidgetProps {
  uploads: Upload[];
  onFiles: (files: File[]) => void;
  onDismiss: (id: string) => void;
}

export function UploadWidget({ uploads, onFiles, onDismiss }: UploadWidgetProps) {
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  function handleDrop(event: DragEvent) {
    event.preventDefault(); // The browser would open the file instead.
    setDragging(false);
    onFiles(Array.from(event.dataTransfer.files));
  }

  return (
    <div className="space-y-3">
      <div
        data-testid="drop-zone"
        onDragOver={(event) => {
          event.preventDefault(); // Allows dropping here.
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className={cn(
          "space-y-2 rounded-card border-2 border-dashed p-4 text-center text-sm text-neutral-600",
          dragging ? "border-brand-500 bg-brand-50" : "border-neutral-300",
        )}
      >
        <p>Drop files here or</p>
        <Button variant="secondary" size="sm" onClick={() => input.current?.click()}>
          Choose files
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          hidden
          aria-label="Upload documents"
          accept={ALLOWED_EXTENSIONS.join(",")}
          onChange={({ currentTarget }) => {
            onFiles(Array.from(currentTarget.files ?? []));
            currentTarget.value = ""; // Lets the same file be chosen again.
          }}
        />
        <p className="text-xs">
          {ALLOWED_EXTENSIONS.join(", ")}, up to {MAX_UPLOAD_SIZE_LABEL}
        </p>
      </div>

      {uploads.length > 0 ? (
        <ul aria-label="Uploads" className="space-y-2 text-sm">
          {uploads.map(({ id, filename, progress, error }) => (
            <li key={id} className="space-y-1">
              <p className="break-words text-foreground">{filename}</p>
              {error ? (
                <div className="flex items-start justify-between gap-2">
                  <p role="alert" className="text-danger">
                    {error}
                  </p>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Dismiss ${filename}`}
                    onClick={() => onDismiss(id)}
                  >
                    Dismiss
                  </Button>
                </div>
              ) : progress === null ? (
                <p className="text-neutral-600">Waiting…</p>
              ) : (
                <>
                  <progress aria-label={`Uploading ${filename}`} value={progress} className="w-full" />
                  <p className="text-neutral-600">
                    {progress < 1 ? `Uploading, ${Math.floor(progress * 100)}%` : "Saving…"}
                  </p>
                </>
              )}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
