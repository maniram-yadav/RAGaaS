import type { FieldErrors, LoginInput, SignupInput } from "./types";

// Limits from the backend's `SignupRequest` (backend/app/api/auth.py). Keep in sync.
export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_LENGTH = 128;
export const NAME_MAX_LENGTH = 255;

// Catches obvious typos only. The backend's `EmailStr` is stricter, and its
// 422 response is mapped onto the same field.
const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@.]+$/;

/** Length in code points, which is how the backend counts (`"😀".length` is 2 in JS). */
function codePointLength(value: string): number {
  return [...value].length;
}

/**
 * Trims the email and lowercases its domain. `EmailStr` does this on signup,
 * but login looks the submitted string up as-is, so without this somebody who
 * signed up as `me@Example.com` could not log in by typing the same thing.
 */
export function normalizeEmail(email: string): string {
  const trimmed = email.trim();
  const at = trimmed.lastIndexOf("@");
  return at === -1 ? trimmed : trimmed.slice(0, at) + trimmed.slice(at).toLowerCase();
}

function validateEmail(email: string): string | undefined {
  if (!email.trim()) return "Enter your email address.";
  if (!EMAIL_PATTERN.test(email.trim())) return "Enter a valid email address.";
  return undefined;
}

function withoutUndefined<T extends object>(errors: T): T {
  return Object.fromEntries(
    Object.entries(errors).filter(([, message]) => message !== undefined),
  ) as T;
}

/** Password length is not checked: the backend's login endpoint has no such rule. */
export function validateLogin(input: LoginInput): FieldErrors<LoginInput> {
  return withoutUndefined({
    email: validateEmail(input.email),
    password: input.password ? undefined : "Enter your password.",
  });
}

export function validateSignup(input: SignupInput): FieldErrors<SignupInput> {
  const nameLength = codePointLength(input.name);
  const passwordLength = codePointLength(input.password);

  let name: string | undefined;
  if (nameLength === 0) name = "Enter your name.";
  else if (nameLength > NAME_MAX_LENGTH)
    name = `Name must be at most ${NAME_MAX_LENGTH} characters.`;

  let password: string | undefined;
  if (passwordLength < PASSWORD_MIN_LENGTH)
    password = `Password must be at least ${PASSWORD_MIN_LENGTH} characters.`;
  else if (passwordLength > PASSWORD_MAX_LENGTH)
    password = `Password must be at most ${PASSWORD_MAX_LENGTH} characters.`;

  return withoutUndefined({ name, email: validateEmail(input.email), password });
}
