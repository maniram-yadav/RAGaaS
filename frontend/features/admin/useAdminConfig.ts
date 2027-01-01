"use client";

import { useCallback, useEffect, useState } from "react";

import { AdminApiError, errorMessage, getConfig, updateConfig } from "./api";
import { invalidChanges, isVisible, pendingChanges, toPatch, type Edits } from "./settings";
import type { AdminConfig, ConfigChange, ConfigProblem } from "./types";

type Result =
  | { kind: "saved"; warnings: string[] }
  | { kind: "unchanged" }
  /** `problems` are those that belong to no visible field. */
  | { kind: "failed"; message: string; problems: ConfigProblem[] };

/** Without a response, or after a server error, all, some or none of it was saved. */
function mayBeSaved(error: unknown): boolean {
  return error instanceof TypeError || (error instanceof AdminApiError && error.status >= 500);
}

/** The stored configuration, the edits to it, and the preview they must pass through. */
export function useAdminConfig() {
  const [config, setConfig] = useState<AdminConfig | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [edits, setEdits] = useState<Edits>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  /** What is about to be applied; null while there is no preview. */
  const [preview, setPreview] = useState<ConfigChange[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      setConfig(await getConfig());
    } catch (error) {
      setLoadError(errorMessage(error));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  function edit(path: string, text: string) {
    setEdits((all) => ({ ...all, [path]: text }));
    setFieldErrors((all) =>
      Object.fromEntries(Object.entries(all).filter(([other]) => other !== path)),
    );
    setResult(null);
  }

  function discard() {
    setEdits({});
    setFieldErrors({});
    setResult(null);
  }

  /** Loads the configuration again, so the preview compares with what is stored now. */
  async function openPreview() {
    setBusy(true);
    setFieldErrors({});
    setResult(null);
    try {
      const current = await getConfig();
      setConfig(current);
      const changes = pendingChanges(current, edits);
      const errors = invalidChanges(changes);
      if (Object.keys(errors).length > 0) setFieldErrors(errors);
      else if (changes.length === 0) setResult({ kind: "unchanged" });
      else setPreview(changes);
    } catch (error) {
      setResult({ kind: "failed", message: errorMessage(error), problems: [] });
    } finally {
      setBusy(false);
    }
  }

  function cancelPreview() {
    if (!busy) setPreview(null);
  }

  /** Drops the edits that were saved after all. Returns what to tell the user. */
  async function keepUnsavedEdits(): Promise<string> {
    try {
      const current = await getConfig();
      const unsaved = pendingChanges(current, edits).map(({ path }) => path);
      setConfig(current);
      setEdits(Object.fromEntries(unsaved.map((path) => [path, edits[path]])));
      return unsaved.length > 0
        ? "What wasn't saved is still in the form."
        : "But your changes were saved.";
    } catch {
      return "Some changes may have been saved. Preview them again to see which are left.";
    }
  }

  /** Sends exactly what the preview shows. */
  async function apply() {
    if (!preview || !config || busy) return;
    setBusy(true);
    try {
      const update = await updateConfig(toPatch(preview));
      setConfig(update.config);
      setEdits({});
      setResult({ kind: "saved", warnings: update.warnings });
    } catch (error) {
      if (error instanceof AdminApiError && error.status === 422) {
        const onField = ({ path }: ConfigProblem) => isVisible(config, edits, path);
        setFieldErrors(
          Object.fromEntries(error.problems.filter(onField).map((p) => [p.path, p.message])),
        );
        setResult({
          kind: "failed",
          message: error.message,
          problems: error.problems.filter((problem) => !onField(problem)),
        });
      } else {
        const advice = mayBeSaved(error) ? ` ${await keepUnsavedEdits()}` : "";
        setResult({ kind: "failed", message: errorMessage(error) + advice, problems: [] });
      }
    } finally {
      setPreview(null);
      setBusy(false);
    }
  }

  return {
    config,
    loadError,
    edits,
    fieldErrors,
    preview,
    busy,
    result,
    hasChanges: config !== null && pendingChanges(config, edits).length > 0,
    load,
    edit,
    discard,
    openPreview,
    cancelPreview,
    apply,
  };
}
