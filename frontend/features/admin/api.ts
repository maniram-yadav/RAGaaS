import { apiFetch } from "../api-access/apiFetch";
import { AuthApiError } from "../auth/api";
import type { AdminConfig, ConfigProblem, ConfigUpdate } from "./types";

/** A failure whose message can be shown to the user. */
export class AdminApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** Only for a 422, in which case nothing was saved. */
    readonly problems: ConfigProblem[] = [],
  ) {
    super(message);
    this.name = "AdminApiError";
  }
}

/** The text to show for anything the functions below can throw. */
export function errorMessage(error: unknown): string {
  if (error instanceof AdminApiError || error instanceof AuthApiError) return error.message;
  if (error instanceof TypeError) {
    return "We couldn't reach the server. Check your connection and try again.";
  }
  return "Something went wrong. Please try again.";
}

/** A 422 has a list like `[{ loc: ["body", "llm", "active"], msg: "..." }]` as its `detail`. */
function readProblems(detail: unknown): ConfigProblem[] {
  if (!Array.isArray(detail)) return [];
  return detail.flatMap((item) =>
    typeof item?.msg === "string" && Array.isArray(item.loc)
      ? [{ path: item.loc.slice(1).join("."), message: item.msg }]
      : [],
  );
}

async function responseError(response: Response): Promise<AdminApiError> {
  if (response.status === 403) {
    return new AdminApiError("Only administrators can see and change these settings.", 403);
  }
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  if (response.status === 422) {
    return new AdminApiError(
      "Nothing was saved, because the server refused the changes.",
      422,
      readProblems(body?.detail),
    );
  }
  return new AdminApiError(
    typeof body?.detail === "string" ? body.detail : "Something went wrong. Please try again.",
    response.status,
  );
}

export async function getConfig(): Promise<AdminConfig> {
  const response = await apiFetch("/admin/config");
  if (!response.ok) throw await responseError(response);
  return response.json();
}

/** Changes the settings in `patch` (a JSON merge patch); all others keep their value. */
export async function updateConfig(patch: AdminConfig): Promise<ConfigUpdate> {
  const response = await apiFetch("/admin/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!response.ok) throw await responseError(response);
  return response.json();
}
