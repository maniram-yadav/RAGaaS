import { NextResponse, type NextRequest } from "next/server";

import { BackendError, backendLogout } from "../../../../features/auth/server/backend";
import { REFRESH_COOKIE, clearSessionCookies } from "../../../../features/auth/server/cookies";
import { rejectCrossSite } from "../../../../features/auth/server/responses";

/** Always clears the cookies, even if the backend cannot revoke the token. */
export async function POST(request: NextRequest): Promise<NextResponse> {
  const rejected = rejectCrossSite(request);
  if (rejected) return rejected;

  const refreshToken = request.cookies.get(REFRESH_COOKIE)?.value;
  if (refreshToken) {
    try {
      await backendLogout(refreshToken);
    } catch (error) {
      // A 401 means the token was already expired.
      if (!(error instanceof BackendError && error.status === 401)) {
        console.error("auth: refresh token could not be revoked on logout", error);
      }
    }
  }

  const response = new NextResponse(null, { status: 204 });
  clearSessionCookies(response);
  return response;
}
