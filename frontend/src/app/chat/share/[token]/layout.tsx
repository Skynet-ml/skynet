import type { Metadata } from "next";

import { msg } from "@/shared/lib/messages";

// Share pages must never be indexed: they show a chat to anyone with the link, not to crawlers.
export function generateMetadata(): Metadata {
  return {
    title: msg("chat.share.page.title"),
    robots: { index: false, follow: false },
  };
}

export default function ChatShareLayout({ children }: { children: React.ReactNode }) {
  return children;
}
