"use client";

import { Button } from "../../../components/ui/Button";
import { signup } from "../api";
import { useAuthForm } from "../useAuthForm";
import { validateSignup } from "../validation";
import { FormField } from "./FormField";

export function SignupForm() {
  const { fieldErrors, formError, pending, handleSubmit } = useAuthForm({
    read: (data) => ({
      name: String(data.get("name") ?? ""),
      email: String(data.get("email") ?? ""),
      password: String(data.get("password") ?? ""),
    }),
    validate: validateSignup,
    submit: signup,
  });

  return (
    // method="post" keeps the password out of the URL if submitted before hydration.
    <form method="post" noValidate className="space-y-4" onSubmit={handleSubmit}>
      <FormField name="name" label="Name" type="text" autoComplete="name" error={fieldErrors.name} />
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
        autoComplete="new-password"
        error={fieldErrors.password}
      />
      {formError ? (
        <p role="alert" className="text-sm text-danger">
          {formError}
        </p>
      ) : null}
      <Button type="submit" disabled={pending} className="w-full">
        {pending ? "Signing up…" : "Sign up"}
      </Button>
    </form>
  );
}
