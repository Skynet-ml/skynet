"use client";

import { useState } from "react";
import { ConversationList } from "@/features/agent-panel";
import {
  CONTEXT_MENU_PARTS,
  reorderChatIds,
  SidebarListEmpty,
  SidebarListError,
  VIEW_MENU_CLASS,
} from "@/features/sidebar";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { ChatsCircle } from "@/shared/ui/icons";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { ignoreForeignPress, openMenuByKey } from "@/shared/ui/sidebar-row";
import { isOpen, sectionKey, sectionsOf, sortChats } from "../list-view";
import type { OrganisedChatsProps, SectionProps } from "../types";
import { useWorkingShelf } from "../working-shelf";
import { ChatSection } from "./ChatSection";
import { ViewMenuItems } from "./ViewMenuItems";
import { NameDialog, WakeTimeDialog } from "./OrganiseDialogs";
import { OrganiseMenuItems } from "./OrganiseMenuItems";

// T3's own limits for a name.
const NAME_MAX = { group: 80, tag: 64 } as const;

type Question = { kind: "group" | "tag" | "time"; id: string };

const NO_IDS: ReadonlySet<string> = new Set();

/**
 * The chats of the sidebar. A right-click on the list or on a heading opens the choices
 * for its sections and its order, as in the app's own chat list.
 */
export function OrganisedChats({
  load,
  onRetry,
  view,
  onView,
  order,
  onOrder,
  chats,
  groups,
  tags,
  snoozeChoices,
  toggled,
  onToggle,
  emptyText,
  skeletonShape,
  moreItems,
  onNewIn,
  children,
  activeId,
  organise,
  list,
}: OrganisedChatsProps) {
  const [question, setQuestion] = useState<Question | null>(null);
  const close = () => setQuestion(null);
  const shelf = useWorkingShelf();
  // Chats that are here already stay on screen while the list loads again.
  const bare = chats.length === 0;
  const wait = useWait({
    key: "chat-list:local",
    active: load === "loading" && bare,
    failed: load === "failed",
    skeletonFirst: true,
  });
  const menuItems: SectionProps["menuItems"] = (row, closeMenu) => {
    const item = chats.find(({ chat }) => chat.id === row.id);
    return (
      item?.canOrganise && (
        <OrganiseMenuItems
          item={item}
          groups={groups}
          tags={tags}
          snoozeChoices={snoozeChoices}
          organise={organise}
          onPickTime={() => setQuestion({ kind: "time", id: row.id })}
          onNew={(kind) => setQuestion({ kind, id: row.id })}
          close={closeMenu}
        />
      )
    );
  };
  const sorted = sortChats(chats, view, order);
  const viewMenu = (
    <>
      <ViewMenuItems parts={CONTEXT_MENU_PARTS} view={view} onView={onView} />
      {moreItems}
    </>
  );
  const onReorder = (ids: string[], movedId: string) =>
    onOrder(
      reorderChatIds(
        order,
        sorted.map(({ chat }) => chat.id),
        ids,
      ),
      movedId,
    );
  return (
    <>
      {/* The same area as in the app's SidebarChats: it fills the pane, so the space under the
          rows opens the menu too. A press on a row does not open it. */}
      <ContextMenu>
        <ContextMenuTrigger
          asChild
          onContextMenu={ignoreForeignPress}
          onPointerDown={ignoreForeignPress}
        >
          <div
            role="group"
            aria-label={msg("sidebar.mode.chats")}
            tabIndex={0}
            onKeyDown={openMenuByKey}
            className="min-h-full rounded-lg pb-12 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
          >
            {bare && load === "loading" && (
              <div className="relative">
                <ConversationList
                  conversations={[]}
                  loading
                  skeletonShape={skeletonShape ?? { heading: "group", groups: [1, 3, 2, 2] }}
                  activeId={null}
                  unreadIds={NO_IDS}
                  busyIds={NO_IDS}
                  {...list}
                />
                <WaitProgress wait={wait} label={msg("sidebar.chats.loading")} floating />
              </div>
            )}
            {bare && load === "failed" && (
              <SidebarListError
                message={msg("sidebar.chats.load_failed")}
                onRetry={onRetry}
                retrying={false}
              />
            )}
            {bare && load === "ready" && (
              <SidebarListEmpty icon={ChatsCircle} title={emptyText} />
            )}
            {sectionsOf(sorted, view.groupBy, groups, shelf).map(({ key, ...section }) => (
              <ChatSection
                key={sectionKey(view.groupBy, key)}
                {...section}
                view={view}
                activeId={activeId}
                list={list}
                menuItems={menuItems}
                viewMenu={viewMenu}
                onReorder={onReorder}
                open={isOpen({ key, ...section }, view.groupBy, toggled)}
                onToggle={() => onToggle(sectionKey(view.groupBy, key))}
                onNewIn={onNewIn}
              />
            ))}
            {children}
          </div>
        </ContextMenuTrigger>
        <ContextMenuContent className={VIEW_MENU_CLASS}>{viewMenu}</ContextMenuContent>
      </ContextMenu>
      {question?.kind === "time" && (
        <WakeTimeDialog onSave={(until) => organise.snooze(question.id, until)} onClose={close} />
      )}
      {(question?.kind === "group" || question?.kind === "tag") && (
        <NameDialog
          title={msg(`organise_chats.${question.kind}_new`)}
          maxLength={NAME_MAX[question.kind]}
          onSave={(name) =>
            question.kind === "group"
              ? organise.setGroup(question.id, name)
              : organise.toggleTag(question.id, name)
          }
          onClose={close}
        />
      )}
    </>
  );
}
