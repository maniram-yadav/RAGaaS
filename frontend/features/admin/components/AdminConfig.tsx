"use client";

import { Button } from "../../../components/ui/Button";
import { Card } from "../../../components/ui/Card";
import { useAuth } from "../../auth/AuthProvider";
import { FormField } from "../../auth/components/FormField";
import { SECTIONS, fieldText, visibleSettings } from "../settings";
import { useAdminConfig } from "../useAdminConfig";
import { ChangePreview } from "./ChangePreview";
import { SelectField } from "./SelectField";

/** The backend refuses everyone else too; this only saves them a form that can't work. */
export function AdminConfig() {
  const { user } = useAuth();
  if (user.role !== "admin") {
    return <p role="alert">Only administrators can see and change these settings.</p>;
  }
  return <ConfigForm />;
}

function ConfigForm() {
  const form = useAdminConfig();
  const { config, edits, fieldErrors, result } = form;

  if (!config) {
    return form.loadError ? (
      <div role="alert" className="space-y-2 text-sm text-danger">
        <p>The settings could not be loaded. {form.loadError}</p>
        <Button variant="secondary" size="sm" onClick={() => void form.load()}>
          Try again
        </Button>
      </div>
    ) : (
      <p className="text-sm text-neutral-600">Loading settings…</p>
    );
  }

  return (
    // One element, so that a parent's spacing doesn't move the preview's backdrop.
    <div>
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          void form.openPreview();
        }}
      >
        <fieldset disabled={form.busy} className="space-y-6">
          {SECTIONS.map((section) => (
            <Card key={section.title} title={section.title}>
              <p className="mb-4 text-sm text-neutral-600">{section.description}</p>
              <div className="space-y-4">
                {visibleSettings(section, config, edits).map((setting) => {
                  const { path, label, options, number, placeholder } = setting;
                  const field = {
                    name: path,
                    label,
                    error: fieldErrors[path],
                    value: fieldText(config, edits, path),
                  };
                  return options ? (
                    <SelectField
                      key={path}
                      {...field}
                      options={options}
                      onChange={(event) => form.edit(path, event.target.value)}
                    />
                  ) : (
                    <FormField
                      key={path}
                      {...field}
                      inputMode={number ? "decimal" : undefined}
                      placeholder={placeholder}
                      autoComplete="off"
                      onChange={(event) => form.edit(path, event.target.value)}
                    />
                  );
                })}
              </div>
            </Card>
          ))}

          {/* Editable once the backend has payment providers to choose from (STORY-053). */}
          <Card title="Payments">
            <p className="text-sm text-foreground">
              Payment provider: {fieldText(config, {}, "payment.active") || "none"}
            </p>
            <p className="mt-1 text-sm text-neutral-600">
              This can&apos;t be changed yet, because no payment provider is available on the server.
            </p>
          </Card>

          {result?.kind === "failed" || Object.keys(fieldErrors).length > 0 ? (
            <div role="alert" className="text-sm text-danger">
              <p>{result?.kind === "failed" ? result.message : "Please check the marked fields."}</p>
              {result?.kind === "failed" && result.problems.length > 0 ? (
                <ul className="list-disc pl-5">
                  {result.problems.map(({ path, message }) => (
                    <li key={`${path} ${message}`}>{path ? `${path}: ${message}` : message}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
          <div role="status" className="text-sm">
            {result?.kind === "unchanged" ? <p>These values are already active.</p> : null}
            {result?.kind === "saved" ? (
              <>
                <p className="text-success">
                  Changes saved. If the backend runs as several processes, it can take a moment until
                  all of them use the new settings.
                </p>
                {result.warnings.length > 0 ? (
                  <ul className="mt-2 list-disc pl-5 text-foreground">
                    {result.warnings.map((warning) => (
                      <li key={warning}>{warning}</li>
                    ))}
                  </ul>
                ) : null}
              </>
            ) : null}
          </div>

          <div className="flex gap-2">
            <Button type="submit" disabled={!form.hasChanges}>
              {form.busy && !form.preview ? "Checking…" : "Preview changes"}
            </Button>
            <Button variant="ghost" type="button" disabled={!form.hasChanges} onClick={form.discard}>
              Discard changes
            </Button>
          </div>
        </fieldset>
      </form>
      <ChangePreview
        changes={form.preview}
        busy={form.busy}
        onCancel={form.cancelPreview}
        onApply={() => void form.apply()}
      />
    </div>
  );
}
