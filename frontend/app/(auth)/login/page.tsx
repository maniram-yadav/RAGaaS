import type { Metadata } from "next";
import Link from "next/link";

import { Card } from "../../../components/ui/Card";
import { LoginForm } from "../../../features/auth/components/LoginForm";

export function generateMetadata(): Metadata {
  return {
    title: "Log in — RAGaaS",
    description: "Log in to your RAGaaS account.",
    robots: { index: false, follow: false },
  };
}

export default function LoginPage() {
  return (
    <Card title="Log in">
      <LoginForm />
      <p className="mt-4 text-center text-sm text-neutral-600">
        No account?{" "}
        <Link href="/signup" className="text-brand-600">
          Sign up
        </Link>
      </p>
    </Card>
  );
}
