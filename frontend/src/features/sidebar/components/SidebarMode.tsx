"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { motion } from "motion/react";
import { toast } from "react-toastify";

import {
  CONVERSATION_DELETED_EVENT,
  ConversationList,
  useConversationStore,
} from "@/features/agent-panel";
import { ChartLineUp, ChatsCircle, NotePencil } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

/** What the sidebar lists: agent chats or optimization runs. */
export type SidebarMode = "chats" | "optimizations";

const SIDEBAR_MODE_STORAGE_KEY = "app.sidebar.mode";
const NO_IDS: ReadonlySet<string> = new Set();

/**
 * Hold the sidebar's mode. Chats is the default; the last choice persists.
 * While the setup tour runs, the mode is Optimizations.
 *
 * Returns:
 *   The mode and its setter.
 */
export function useSidebarMode(): [SidebarMode, (next: SidebarMode) => void] {
  const [mode, setMode] = React.useState<SidebarMode>("chats");
  React.useEffect(() => {
    try {
      if (window.localStorage.getItem(SIDEBAR_MODE_STORAGE_KEY) === "optimizations") {
        setMode("optimizations");
      }
    } catch {
      /* storage disabled: keep the default */
    }
  }, []);
  // The setup tour points at the run list, so the list shows while the tour
  // runs. The saved choice stays as it is.
  const [touring, setTouring] = React.useState(false);
  React.useEffect(() => {
    const root = document.documentElement;
    const read = () => setTouring(root.hasAttribute("data-setup-tour"));
    read();
    const observer = new MutationObserver(read);
    observer.observe(root, { attributes: true, attributeFilter: ["data-setup-tour"] });
    return () => observer.disconnect();
  }, []);
  const change = React.useCallback((next: SidebarMode) => {
    setMode(next);
    try {
      window.localStorage.setItem(SIDEBAR_MODE_STORAGE_KEY, next);
    } catch {
      /* storage disabled: the choice lasts for this page only */
    }
  }, []);
  return [touring ? "optimizations" : mode, change];
}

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
 *   mode: The shown mode.
 *   onChange: Called with the mode the user picks.
 *   className: Extra classes for the track.
 */
export function SidebarModeToggle({
  mode,
  onChange,
  className,
}: {
  mode: SidebarMode;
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
 * The sidebar's Chats view: the agent chat history. A click opens the chat full screen.
 *
 * Args:
 *   active: Whether the view shows. The list loads only then.
 */
export function SidebarChats({ active }: { active: boolean }) {
  const store = useConversationStore({ enabled: active });
  const router = useRouter();
  const [pickedId, setPickedId] = React.useState<string | null>(null);

  const pick = React.useCallback(
    (id: string) => {
      setPickedId(id);
      store.markSeen(id);
      router.push(`/chat?chat=${encodeURIComponent(id)}`);
    },
    [store, router],
  );

  const remove = React.useCallback(
    async (id: string) => {
      window.dispatchEvent(new CustomEvent(CONVERSATION_DELETED_EVENT, { detail: id }));
      if (id === pickedId) setPickedId(null);
      if (await store.remove(id))
        toast.success(msg("auto.features.agent.panel.components.conversationdrawer.deleted"));
    },
    [store, pickedId],
  );

  return (
    <>
      <button
        type="button"
        onClick={() => {
          setPickedId(null);
          router.push("/chat?new=1");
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
      <ConversationList
        conversations={store.conversations}
        loading={store.loading}
        swapping={store.swapping}
        activeId={pickedId}
        unreadIds={store.unreadIds}
        busyIds={NO_IDS}
        query=""
        onPick={pick}
        onRename={store.rename}
        onTogglePin={store.togglePin}
        onDelete={remove}
      />
    </>
  );
}
