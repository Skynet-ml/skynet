"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import {
  GeneralistPanel,
  GeneralistPanelProvider,
  WizardStateProvider,
  useConversationStore,
} from "@/features/agent-panel";
import { PopOutWindow, popOutBridge } from "@/features/pop-out";
import { JobsStreamProvider } from "@/shared/hooks/use-jobs-stream";
import { msg } from "@/shared/lib/messages";

/** The height of the header of `PopOutWindow`; the chat page takes the rest of the window. */
const HEADER_HEIGHT_PX = 44;

/** A small window: one chat, with no sidebar and no app header. */
export function PopOutShell({
  chat,
  dir,
  children,
}: {
  chat: string;
  dir: "ltr" | "rtl";
  children: React.ReactNode;
}) {
  const store = useConversationStore({ enabled: true, poll: true });
  const title = store.conversations.find((row) => row.id === chat)?.title?.trim();
  return (
    <div
      className="h-dvh"
      dir={dir}
      style={{ ["--header-height" as string]: `${HEADER_HEIGHT_PX}px` }}
    >
      <WizardStateProvider>
        <GeneralistPanelProvider>
          <React.Suspense fallback={null}>
            <OwnChat chat={chat} />
          </React.Suspense>
          <JobsStreamProvider>
            <PopOutWindow
              title={
                title || msg("auto.features.agent.panel.components.conversationdrawer.untitled")
              }
              onReturn={() => void popOutBridge()?.back(chat).catch(() => {})}
            >
              {children}
            </PopOutWindow>
          </JobsStreamProvider>
          <GeneralistPanel />
        </GeneralistPanelProvider>
      </WizardStateProvider>
    </div>
  );
}

/** Keep the window on its chat: a reload opens it again, and another page opens in the main window. */
function OwnChat({ chat }: { chat: string }) {
  const pathname = usePathname();
  const query = useSearchParams().toString();
  const router = useRouter();
  const opened = React.useRef(false);
  React.useEffect(() => {
    const own = `/chat?chat=${encodeURIComponent(chat)}`;
    if (pathname !== "/chat") {
      void popOutBridge()
        ?.go(query ? `${pathname}?${query}` : pathname)
        .catch(() => {});
      router.replace(own);
    } else if (!opened.current && !query) {
      router.replace(own);
    }
    // The panel takes the link from the address after it opened the chat.
    opened.current = true;
  }, [chat, pathname, query, router]);
  return null;
}
