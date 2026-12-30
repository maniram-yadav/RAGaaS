import type { Metadata } from "next";

import { ChatWindow } from "../../../features/chat/components/ChatWindow";
import { DocumentPanel } from "../../../features/chat/components/DocumentPanel";

export function generateMetadata(): Metadata {
  return { title: "Chat — RAGaaS", robots: { index: false, follow: false } };
}

export default function ChatPage() {
  return (
    // Fills the window below the portal layout's padding; only the panels scroll.
    <div className="flex h-[calc(100vh-4rem)] flex-col gap-4">
      <h1 className="text-2xl font-bold text-foreground">Chat</h1>
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
        <ChatWindow />
        <DocumentPanel />
      </div>
    </div>
  );
}
