"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { errorMessage, listDocuments, uploadDocument } from "./api";
import type { DocumentSummary } from "./types";
import { validateUpload } from "./uploadValidation";

const FIRST_POLL_MS = 2_000;
const SLOWEST_POLL_MS = 10_000;

/** A file that is not a document yet: waiting, being sent, or refused. */
export interface Upload {
  id: string;
  filename: string;
  /** Share of the file sent, from 0 to 1; null while it waits for its turn. */
  progress: number | null;
  error: string | null;
}

const isPending = ({ status }: DocumentSummary) => status === "uploaded" || status === "processing";

/** The organization's documents, kept current while any is being processed, and uploads. */
export function useDocuments() {
  const [list, setList] = useState<{ documents: DocumentSummary[] | null; error: string | null }>({
    documents: null,
    error: null,
  });
  const [uploads, setUploads] = useState<Upload[]>([]);
  const latestLoad = useRef(0);
  const polls = useRef(0);
  const uploadQueue = useRef<Promise<void>>(Promise.resolve());

  const load = useCallback(async () => {
    const thisLoad = ++latestLoad.current;
    // A slower, older response must not hide a document added since.
    const isStale = () => thisLoad !== latestLoad.current;
    try {
      const documents = await listDocuments();
      if (!isStale()) setList({ documents, error: null });
    } catch (error) {
      if (!isStale()) setList(({ documents }) => ({ documents, error: errorMessage(error) }));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Every load changes `list`, which schedules the next one, ever more slowly.
  useEffect(() => {
    if (!list.documents?.some(isPending)) return;
    const delay = Math.min(FIRST_POLL_MS * 1.3 ** polls.current++, SLOWEST_POLL_MS);
    const timer = setTimeout(() => void load(), delay);
    return () => clearTimeout(timer);
  }, [list, load]);

  async function send(id: string, file: File) {
    const update = (change: Partial<Upload>) =>
      setUploads((all) => all.map((upload) => (upload.id === id ? { ...upload, ...change } : upload)));
    update({ progress: 0 });
    try {
      const document = await uploadDocument(file, (progress) => update({ progress }));
      setUploads((all) => all.filter((upload) => upload.id !== id));
      setList(({ documents, error }) => ({ documents: [...(documents ?? []), document], error }));
      polls.current = 0;
      void load();
    } catch (error) {
      update({ error: errorMessage(error) });
    }
  }

  /** Sends one file at a time, so uploads don't use up the browser's connections. */
  function upload(files: File[]) {
    for (const file of files) {
      const id = crypto.randomUUID();
      const error = validateUpload(file);
      setUploads((all) => [...all, { id, filename: file.name, progress: null, error }]);
      if (!error) uploadQueue.current = uploadQueue.current.then(() => send(id, file));
    }
  }

  function dismiss(id: string) {
    setUploads((all) => all.filter((upload) => upload.id !== id));
  }

  return { ...list, uploads, upload, dismiss, reload: load };
}
