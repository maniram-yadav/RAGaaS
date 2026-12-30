import type { Metadata } from "next";
import Link from "next/link";

import { Card } from "../../../components/ui/Card";
import { SignupForm } from "../../../features/auth/components/SignupForm";

export function generateMetadata(): Metadata {
  return {
    title: "Sign up — RAGaaS",
    description: "Create a RAGaaS account.",
    robots: { index: false, follow: false },
  };
}

export default function SignupPage() {
  return (
    <Card title="Sign up">
      <SignupForm />
      <p className="mt-4 text-center text-sm text-neutral-600">
        Already have an account?{" "}
        <Link href="/login" className="text-brand-600">
          Log in
        </Link>
      </p>
    </Card>
  );
}
