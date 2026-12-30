import { NextResponse, type NextRequest } from "next/server";

import { BackendError, backendRefresh } from "../../../../features/auth/server/backend";
import {
  REFRESH_COOKIE,
  clearSessionCookies,
  setSessionCookies,
} from "../../../../features/auth/server/cookies";
import {
  backendFailureResponse,
  errorResponse,
  rejectCrossSite,
} from "../../../../features/auth/server/responses";

function sessionEnded(): NextResponse {
  const response = errorResponse(401, "Your session has ended. Please log in again.");
  clearSessionCookies(response);
  return response;
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  const rejected = rejectCrossSite(request);
  if (rejected) return rejected;

  const refreshToken = request.cookies.get(REFRESH_COOKIE)?.value;
  if (!refreshToken) return sessionEnded();

  try {
    const tokens = await backendRefresh(refreshToken);
    const response = new NextResponse(null, { status: 204 });
    setSessionCookies(response, tokens);
    return response;
  } catch (error) {
    if (error instanceof BackendError && error.status === 401) return sessionEnded();
    // An outage must not sign the user out, so the cookies are kept.
    return backendFailureResponse(error);
  }
}
