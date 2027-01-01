import type { Metadata } from "next";

import { AdminConfig } from "../../../features/admin/components/AdminConfig";

export function generateMetadata(): Metadata {
  return { title: "Administration — RAGaaS", robots: { index: false, follow: false } };
}

export default function AdminPage() {
  return (
    <div className="max-w-2xl space-y-6">
      <h1 className="text-2xl font-bold text-foreground">Administration</h1>
      <AdminConfig />
    </div>
  );
}
