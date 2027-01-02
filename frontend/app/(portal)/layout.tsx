import Link from "next/link";
import { redirect } from "next/navigation";
import type { ReactNode } from "react";

import { AuthProvider } from "../../features/auth/AuthProvider";
import { SessionRefresher } from "../../features/auth/components/SessionRefresher";
import { SessionUnavailable } from "../../features/auth/components/SessionUnavailable";
import { UserMenu } from "../../features/auth/components/UserMenu";
import { getSession } from "../../features/auth/server/session";
import { canManageBilling } from "../../features/billing/rules";

/**
 * Guards every portal page. Next does not re-run layouts on client-side
 * navigation, so pages that load tenant data must still handle a 401.
 */
export default async function PortalLayout({ children }: { children: ReactNode }) {
  const session = await getSession();

  if (session.status === "anonymous") redirect("/login");
  if (session.status === "expired") return <SessionRefresher />;
  if (session.status === "unavailable") return <SessionUnavailable />;

  return (
    <AuthProvider user={session.user}>
      <div className="flex min-h-screen">
        <aside className="flex w-56 shrink-0 flex-col justify-between border-r border-neutral-200 p-6">
          <div>
            <p className="text-lg font-semibold text-foreground">RAGaaS</p>
            <nav className="mt-6 space-y-2 text-sm text-neutral-600">
              <Link href="/dashboard" className="block hover:text-foreground">
                Dashboard
              </Link>
              <div>Documents</div>
              <Link href="/chat" className="block hover:text-foreground">
                Chat
              </Link>
              {canManageBilling(session.user) ? (
                <Link href="/billing" className="block hover:text-foreground">
                  Billing
                </Link>
              ) : null}
              {session.user.role === "admin" ? (
                <Link href="/admin" className="block hover:text-foreground">
                  Administration
                </Link>
              ) : null}
            </nav>
          </div>
          <UserMenu />
        </aside>
        <main className="min-w-0 flex-1 p-8">{children}</main>
      </div>
    </AuthProvider>
  );
}
