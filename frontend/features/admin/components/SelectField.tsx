import type { SelectHTMLAttributes } from "react";

import { cn } from "../../../lib/cn";

interface SelectFieldProps extends SelectHTMLAttributes<HTMLSelectElement> {
  name: string;
  label: string;
  value: string;
  /** Value -> text. */
  options: Record<string, string>;
  error?: string;
}

/** Like `FormField`. Also offers the current value if it isn't one of the options. */
export function SelectField({ name, label, value, options, error, ...rest }: SelectFieldProps) {
  const errorId = `${name}-error`;
  const all = value in options ? options : { [value]: value, ...options };
  return (
    <div className="space-y-1">
      <label htmlFor={name} className="text-sm font-medium text-neutral-700">
        {label}
      </label>
      <select
        id={name}
        name={name}
        value={value}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? errorId : undefined}
        className={cn(
          "w-full rounded-md border bg-background px-3 py-2 text-sm",
          error ? "border-danger" : "border-neutral-300",
        )}
        {...rest}
      >
        {Object.entries(all).map(([name, text]) => (
          <option key={name} value={name}>
            {text}
          </option>
        ))}
      </select>
      {error ? (
        <p id={errorId} className="text-sm text-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}
