/** Which settings the form has, and what an edit of them means. */
import type { AdminConfig, ConfigChange } from "./types";

interface Setting {
  /** e.g. `storage.s3.bucket`. */
  path: string;
  label: string;
  /** The providers to choose from. Without it, the setting is a text or number. */
  options?: Record<string, string>;
  /** Number limits, the same as the backend's. */
  number?: { min: number; max?: number; integer?: boolean };
  /** Whether it must not be empty. */
  required?: boolean;
  placeholder?: string;
  /** Only used by this provider of the section. */
  onlyFor?: string;
}

interface Section {
  title: string;
  description: string;
  settings: Setting[];
}

// The backend falls back to its environment (e.g. AWS_S3_BUCKET) if these are empty.
const fromEnvironment = { placeholder: "From the server's environment" };

/**
 * No endpoint lists the providers, so a new one has to be added here. The names
 * are the `_active_options` of config/system_config.example.json.
 */
export const SECTIONS: Section[] = [
  {
    title: "Database",
    description: "Where accounts, documents and conversations are stored.",
    settings: [
      {
        path: "db.active",
        label: "Database",
        options: { postgres: "PostgreSQL", mongo: "MongoDB" },
      },
    ],
  },
  {
    title: "File storage",
    description: "Where uploaded files are stored. Credentials are set in the server's environment.",
    settings: [
      {
        path: "storage.active",
        label: "Storage provider",
        options: {
          local: "Local disk",
          s3: "Amazon S3",
          gcs: "Google Cloud Storage",
          azure: "Azure Blob Storage",
        },
      },
      {
        path: "storage.local.base_path",
        label: "Directory on the server",
        onlyFor: "local",
        required: true,
      },
      { path: "storage.s3.bucket", label: "S3 bucket", onlyFor: "s3", ...fromEnvironment },
      { path: "storage.s3.region", label: "S3 region", onlyFor: "s3", ...fromEnvironment },
      { path: "storage.gcs.bucket", label: "GCS bucket", onlyFor: "gcs", ...fromEnvironment },
      {
        path: "storage.azure.container",
        label: "Azure container",
        onlyFor: "azure",
        ...fromEnvironment,
      },
    ],
  },
  {
    title: "Language model",
    description: "Writes the answers in the chat. API keys are set in the server's environment.",
    settings: [
      {
        path: "llm.active",
        label: "LLM provider",
        options: {
          openai: "OpenAI",
          anthropic: "Anthropic",
          azure_openai: "Azure OpenAI",
          ollama: "Ollama",
        },
      },
      { path: "llm.model", label: "Model", required: true },
      { path: "llm.temperature", label: "Temperature", number: { min: 0, max: 2 } },
      {
        path: "llm.max_tokens",
        label: "Maximum tokens per answer",
        number: { min: 1, max: 2 ** 31 - 1, integer: true },
      },
    ],
  },
];

/** Setting -> the text entered for it, as long as it isn't saved. */
export type Edits = Record<string, string>;

function storedValue(config: AdminConfig, path: string): unknown {
  return path
    .split(".")
    .reduce<unknown>((group, key) => (group as Record<string, unknown> | undefined)?.[key], config);
}

/** The text a field shows: what was entered, or else what is stored. */
export function fieldText(config: AdminConfig, edits: Edits, path: string): string {
  return edits[path] ?? String(storedValue(config, path) ?? "");
}

/** The settings of a section that the selected provider uses. */
export function visibleSettings(section: Section, config: AdminConfig, edits: Edits): Setting[] {
  return section.settings.filter(
    ({ path, onlyFor }) =>
      !onlyFor || fieldText(config, edits, `${path.split(".")[0]}.active`) === onlyFor,
  );
}

const allVisible = (config: AdminConfig, edits: Edits) =>
  SECTIONS.flatMap((section) => visibleSettings(section, config, edits));

export function isVisible(config: AdminConfig, edits: Edits, path: string): boolean {
  return allVisible(config, edits).some((setting) => setting.path === path);
}

function display({ options }: Setting, text: string): string {
  return text === "" ? "(empty)" : (options?.[text] ?? text);
}

/**
 * What the edits change in `config`. Leaves out edits that match the stored
 * value, and those of a provider that isn't selected anymore.
 */
export function pendingChanges(config: AdminConfig, edits: Edits): ConfigChange[] {
  return allVisible(config, edits).flatMap((setting) => {
    const { path, label } = setting;
    const stored = storedValue(config, path);
    const text = fieldText(config, edits, path).trim();
    const value = setting.number && text !== "" ? Number(text) : text;
    if (value === (stored ?? "")) return [];
    const from = display(setting, String(stored ?? ""));
    return [{ path, label, from, to: display(setting, text), value }];
  });
}

/** Setting -> what is wrong with its new value. The backend checks everything again. */
export function invalidChanges(changes: ConfigChange[]): Record<string, string> {
  const settings = new Map(SECTIONS.flatMap(({ settings }) => settings).map((s) => [s.path, s]));
  const errors: Record<string, string> = {};
  for (const { path, value } of changes) {
    const { number, required } = settings.get(path)!;
    if (required && value === "") errors[path] = "This can't be empty.";
    if (!number) continue;
    const { min, max = Infinity, integer } = number;
    const valid =
      typeof value === "number" &&
      value >= min &&
      value <= max &&
      (!integer || Number.isInteger(value));
    if (!valid) {
      const range = integer ? `of at least ${min}` : `from ${min} to ${max}`;
      errors[path] = `Enter a ${integer ? "whole number" : "number"} ${range}.`;
    }
  }
  return errors;
}

/** What an administrator should know before applying the changes. */
export function consequences(changes: ConfigChange[]): string[] {
  const changed = new Map(changes.map((change) => [change.path, change]));
  const notes: string[] = [];
  const database = changed.get("db.active");
  if (database) {
    notes.push(
      `No data is copied to ${database.to}. Everyone needs an account there, and you need one ` +
        "with the administrator role. Without it, you can't switch back on this page.",
    );
  }
  if (changed.has("storage.active")) {
    notes.push(
      "No files are moved. Documents in the previous storage can't be processed or deleted until " +
        "it is active again.",
    );
  }
  const provider = changed.get("llm.active");
  if (provider && !changed.has("llm.model")) {
    notes.push(`The model stays the same. Check that ${provider.to} offers it.`);
  }
  return notes;
}

/** The changes as a JSON merge patch, e.g. `{ llm: { active: "anthropic" } }`. */
export function toPatch(changes: ConfigChange[]): AdminConfig {
  const patch: AdminConfig = {};
  for (const { path, value } of changes) {
    const groups = path.split(".");
    const name = groups.pop()!;
    let target: Record<string, unknown> = patch;
    for (const group of groups) target = (target[group] ??= {}) as Record<string, unknown>;
    target[name] = value;
  }
  return patch;
}
