/** The signed-in user, as returned by the backend's `UserResponse` (STORY-006). */
export interface AuthUser {
  id: string;
  email: string;
  name: string;
  role: "admin" | "member" | "owner";
  org_id: string | null;
  created_at: string;
}

export interface LoginInput {
  email: string;
  password: string;
}

export interface SignupInput extends LoginInput {
  name: string;
}

export type FieldErrors<T> = Partial<Record<keyof T & string, string>>;

/** Error body returned by the `/api/auth/*` route handlers. */
export interface AuthErrorBody {
  error: { message: string; fields?: Record<string, string> };
}
