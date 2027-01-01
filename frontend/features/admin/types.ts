/** The parts of the backend's admin config API this feature uses (backend/app/api/admin.py). */

/** Every section of `system_config`. Settings can contain groups of settings. */
export type AdminConfig = Record<string, Record<string, unknown>>;

export interface ConfigUpdate {
  /** The complete configuration after the change. */
  config: AdminConfig;
  /** What the administrator still has to do, in the backend's words. */
  warnings: string[];
}

/** Why one setting was refused. */
export interface ConfigProblem {
  /** e.g. `llm.active`. Empty if it isn't about a single setting. */
  path: string;
  message: string;
}

/** One line of the preview. Values are formatted for display. */
export interface ConfigChange {
  path: string;
  label: string;
  from: string;
  to: string;
  /** What is sent. */
  value: string | number;
}
