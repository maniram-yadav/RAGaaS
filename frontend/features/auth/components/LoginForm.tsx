"use client";

import { Button } from "../../../components/ui/Button";
import { login } from "../api";
import { useAuthForm } from "../useAuthForm";
import { validateLogin } from "../validation";
import { FormField } from "./FormField";

export function LoginForm() {
  const { fieldErrors, formError, pending, handleSubmit } = useAuthForm({
    read: (data) => ({
      email: String(data.get("email") ?? ""),
      password: String(data.get("password") ?? ""),
    }),
    validate: validateLogin,
    submit: login,
  });

  return (
    // method="post" keeps the password out of the URL if submitted before hydration.
    <form method="post" noValidate className="space-y-4" onSubmit={handleSubmit}>
      <FormField
        name="email"
        label="Email"
        type="email"
        autoComplete="email"
        error={fieldErrors.email}
      />
      <FormField
        name="password"
        label="Password"
        type="password"
        autoComplete="current-password"
        error={fieldErrors.password}
      />
      {formError ? (
        <p role="alert" className="text-sm text-danger">
          {formError}
        </p>
      ) : null}
      <Button type="submit" disabled={pending} className="w-full">
        {pending ? "Logging in…" : "Log in"}
      </Button>
    </form>
  );
}
