"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { AuthApiError } from "./api";
import type { FieldErrors } from "./types";

interface AuthFormOptions<T> {
  read: (data: FormData) => T;
  validate: (input: T) => FieldErrors<T>;
  submit: (input: T) => Promise<void>;
}

/** Validate, submit, then enter the portal. Shared by the login and signup forms. */
export function useAuthForm<T>({ read, validate, submit }: AuthFormOptions<T>) {
  const router = useRouter();
  const [fieldErrors, setFieldErrors] = useState<FieldErrors<T>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;

    const input = read(new FormData(event.currentTarget));
    const errors = validate(input);
    setFieldErrors(errors);
    setFormError(null);
    if (Object.keys(errors).length > 0) return;

    setPending(true);
    try {
      await submit(input);
      // Stays pending until the portal replaces this page.
      router.replace("/dashboard");
    } catch (error) {
      if (error instanceof AuthApiError) {
        setFieldErrors(error.fields as FieldErrors<T>);
        setFormError(error.message);
      } else {
        setFormError("Something went wrong. Please try again.");
      }
      setPending(false);
    }
  }

  return { fieldErrors, formError, pending, handleSubmit };
}
