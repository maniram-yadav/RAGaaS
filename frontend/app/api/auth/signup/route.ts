import { NextResponse, type NextRequest } from "next/server";

import { backendLogin, backendSignup } from "../../../../features/auth/server/backend";
import { setSessionCookies } from "../../../../features/auth/server/cookies";
import {
  backendFailureResponse,
  errorResponse,
  readFields,
  rejectCrossSite,
} from "../../../../features/auth/server/responses";
import { normalizeEmail } from "../../../../features/auth/validation";

/** Backend signup returns no tokens, so this also logs in to the new account. */
export async function POST(request: NextRequest): Promise<NextResponse> {
  const rejected = rejectCrossSite(request);
  if (rejected) return rejected;

  const input = await readFields(request, ["name", "email", "password"]);
  if (!input) return errorResponse(400, "Name, email and password are required.");

  let email: string;
  try {
    // Log in with the email as stored, in case the backend normalized it further.
    ({ email } = await backendSignup({ ...input, email: normalizeEmail(input.email) }));
  } catch (error) {
    return backendFailureResponse(error, {
      409: "An account with this email already exists. Log in instead.",
    });
  }

  try {
    const tokens = await backendLogin({ email, password: input.password });
    const response = new NextResponse(null, { status: 201 });
    setSessionCookies(response, tokens);
    return response;
  } catch (error) {
    console.error("auth: login after signup failed", error);
    return errorResponse(
      503,
      "Your account was created, but we couldn't sign you in. Please log in.",
    );
  }
}
