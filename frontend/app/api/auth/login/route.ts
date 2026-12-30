import { NextResponse, type NextRequest } from "next/server";

import { backendLogin } from "../../../../features/auth/server/backend";
import { setSessionCookies } from "../../../../features/auth/server/cookies";
import {
  backendFailureResponse,
  errorResponse,
  readFields,
  rejectCrossSite,
} from "../../../../features/auth/server/responses";
import { normalizeEmail } from "../../../../features/auth/validation";

export async function POST(request: NextRequest): Promise<NextResponse> {
  const rejected = rejectCrossSite(request);
  if (rejected) return rejected;

  const input = await readFields(request, ["email", "password"]);
  if (!input) return errorResponse(400, "Email and password are required.");

  try {
    const tokens = await backendLogin({ ...input, email: normalizeEmail(input.email) });
    const response = new NextResponse(null, { status: 204 });
    setSessionCookies(response, tokens);
    return response;
  } catch (error) {
    return backendFailureResponse(error, { 401: "Incorrect email or password." });
  }
}
