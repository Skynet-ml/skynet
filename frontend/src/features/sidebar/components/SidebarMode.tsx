"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { motion } from "motion/react";
import { toast } from "react-toastify";

import {
  CONVERSATION_DELETED_EVENT,
  ConversationList,
  useConversationStore,
  useGeneralistPanelStateOptional,
} from "@/features/agent-panel";
import { ChartLineUp, ChatsCircle, ClockCounterClockwise, NotePencil } from "@/shared/ui/icons";
import { SearchInput } from "@/shared/ui/search-input";
import { Button } from "@/shared/ui/primitives/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/shared/ui/primitives/sheet";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import type { SidebarMode } from "../lib/use-sidebar-mode";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

const NO_IDS: ReadonlySet<string> = new Set();
// 400ms matches the explore SearchBar, so the embedding search sees one
// request per typing pause instead of one per keystroke.
const SEARCH_DEBOUNCE_MS = 400;

const MODES = [
  { key: "chats", label: () => msg("sidebar.mode.chats"), Icon: ChatsCircle },
  { key: "optimizations", label: () => msg("sidebar.mode.optimizations"), Icon: ChartLineUp },
] as const;

/**
 * The Chats | Optimizations switch at the top of the sidebar list.
 *
 * Each segment shows only an icon; its name is the accessible name. An orange thumb glides under the chosen segment, and its
 * icon makes one small hop. With reduced motion the thumb moves without the glide.
 *
 * Args:
 *   mode: The shown mode; null selects no segment, while the mode is unknown.
 *   onChange: Called with the mode the user picks.
 *   className: Extra classes for the track.
 */
export function SidebarModeToggle({
  mode,
  onChange,
  className,
}: {
  mode: SidebarMode | null;
  onChange: (next: SidebarMode) => void;
  className?: string;
}) {
  const thumbId = React.useId();
  return (
    <div
      role="tablist"
      aria-label={msg("sidebar.mode.aria")}
      className={cn(
        "flex gap-1 rounded-xl border border-sidebar-border/50 bg-muted/70 p-1",
        className,
      )}
    >
      {MODES.map(({ key, label, Icon }) => {
        const selected = mode === key;
        return (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-label={label()}
            // The setup tour's agent stop points here, as the Chats view opens the agent.
            data-setup={key === "chats" ? "agent" : undefined}
            onClick={() => onChange(key)}
            className={cn(
              "group relative flex min-h-[44px] flex-1 cursor-pointer items-center justify-center rounded-lg px-2 transition-colors duration-200 lg:min-h-8",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              selected ? "text-primary-foreground" : "text-foreground/60 hover:text-foreground",
            )}
          >
            {selected && (
              <motion.span
                layoutId={thumbId}
                aria-hidden="true"
                className="absolute inset-0 rounded-lg bg-primary-fill shadow-[0_4px_14px_-6px] shadow-primary-fill/70"
                transition={{ type: "spring", stiffness: 520, damping: 38, mass: 0.8 }}
              />
            )}
            <span
              key={selected ? "on" : "off"}
              className={cn(
                "relative flex",
                selected &&
                  "motion-safe:animate-[choice-icon-settle_480ms_cubic-bezier(0.16,1,0.3,1)]",
                !selected &&
                  "transition-transform duration-200 group-hover:-translate-y-px motion-reduce:transition-none",
              )}
            >
              <Icon className="size-4" aria-hidden="true" />
            </span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * Tell the panel to stop the chat's live stream, then delete the chat.
 * The stream stops first, so no running turn saves to a chat the server
 * deletes. A failed delete keeps the chat in the list; it opens again from the server.
 *
 * Args:
 *   id: The chat to delete.
 *   remove: The store's delete; resolves true when the server deleted the chat.
 *
 * Returns:
 *   Whether the chat is gone.
 */
export async function deleteChat(id: string, remove: (id: string) => Promise<boolean>): Promise<boolean> {
  window.dispatchEvent(new CustomEvent(CONVERSATION_DELETED_EVENT, { detail: id }));
  return remove(id);
}

/**
 * The sidebar's Chats view: the agent chat history. A click opens the chat full screen.
 *
 * Args:
 *   active: Whether the view shows. The list loads only then.
 *   onNavigate: Called after a pick or a new chat, so a sheet can close.
 */
export function SidebarChats({ active, onNavigate }: { active: boolean; onNavigate?: () => void }) {
  const store = useConversationStore({ enabled: active });
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const panel = useGeneralistPanelStateOptional();
  // The chat on view is the one the URL opens; off /chat no row is on view.
  const activeId =
    pathname === "/chat" ? (searchParams.get("chat") ?? panel?.activeChatId ?? null) : null;

  const [query, setQuery] = React.useState("");
  const { refresh } = store;
  const searchedRef = React.useRef("");
  React.useEffect(() => {
    if (!active) {
      searchedRef.current = "";
      return;
    }
    const q = query.trim();
    // The store loads the full list itself; search only once the user types.
    if (q === searchedRef.current) return;
    const timer = setTimeout(() => {
      searchedRef.current = q;
      void refresh({ q: q || undefined });
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [active, query, refresh]);

  const pick = React.useCallback(
    (id: string) => {
      store.markSeen(id);
      router.push(`/chat?chat=${encodeURIComponent(id)}`);
      onNavigate?.();
    },
    [store, router, onNavigate],
  );

  const remove = React.useCallback(
    async (id: string) => {
      if (await deleteChat(id, store.remove))
        toast.success(msg("auto.features.agent.panel.components.conversationdrawer.deleted"));
    },
    [store],
  );

  return (
    <>
      <button
        type="button"
        onClick={() => {
          router.push("/chat?new=1");
          onNavigate?.();
        }}
        className={cn(
          "mt-2 flex h-[30px] w-full cursor-pointer items-center gap-2 rounded-lg ps-2 pe-2 text-start text-sm text-foreground/80 transition-colors duration-100",
          "hover:bg-accent/60 hover:text-foreground",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
        )}
      >
        <NotePencil className="size-4 shrink-0" aria-hidden="true" />
        <span className="truncate">
          {msg("auto.features.agent.panel.components.conversationdrawer.new_chat")}
        </span>
      </button>
      <div className="mt-1.5 px-1">
        <SearchInput
          size="sm"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={msg(
            "auto.features.agent.panel.components.conversationdrawer.search_placeholder",
          )}
          className="text-[0.8125rem]"
        />
      </div>
      <ConversationList
        conversations={store.conversations}
        loading={store.loading}
        swapping={store.swapping}
        activeId={activeId}
        unreadIds={store.unreadIds}
        busyIds={panel?.busyChatIds ?? NO_IDS}
        query={query}
        onPick={pick}
        onRename={store.rename}
        onTogglePin={store.togglePin}
        onDelete={remove}
      />
    </>
  );
}

/**
 * The phone's way to the chat list: a history button that opens the Chats view in a sheet.
 * The phone shell has no sidebar.
 */
export function ChatHistoryButton() {
  const [open, setOpen] = React.useState(false);
  const label = msg("auto.features.agent.panel.components.generalistpanel.history_button");
  // The Sheet's side is physical: the start edge is left in LTR, right in RTL.
  const side = getActiveDir() === "rtl" ? "right" : "left";
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        aria-label={label}
        // The chat stop of the setup tour points here when no sidebar shows.
        data-setup="agent"
        onClick={() => setOpen(true)}
      >
        <ClockCounterClockwise className="size-5" aria-hidden="true" />
      </Button>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side={side} className="flex w-[min(320px,85vw)] flex-col p-0">
          <SheetHeader className="border-b border-border/40 p-3">
            <SheetTitle className="text-center">{label}</SheetTitle>
          </SheetHeader>
          <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-4">
            <SidebarChats active={open} onNavigate={() => setOpen(false)} />
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}
