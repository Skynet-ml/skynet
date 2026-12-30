"use client";

import { useState } from "react";
import {
  CONTEXT_MENU_PARTS,
  reorderChatIds,
  SidebarListEmpty,
  VIEW_MENU_CLASS,
} from "@/features/sidebar";
import { msg } from "@/shared/lib/messages";
import { ChatsCircle } from "@/shared/ui/icons";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import { ignoreForeignPress, openMenuByKey } from "@/shared/ui/sidebar-row";
import { sectionsOf, sortChats } from "../list-view";
import { text } from "../text";
import type { OrganisedChatsProps, SectionProps } from "../types";
import { ChatSection } from "./ChatSection";
import { ViewMenuItems } from "./ViewMenuItems";
import { NameDialog, WakeTimeDialog } from "./OrganiseDialogs";
import { OrganiseMenuItems } from "./OrganiseMenuItems";

// T3's own limits for a name.
const NAME_MAX = { group: 80, tag: 64 } as const;

type Question = { kind: "group" | "tag" | "time"; id: string };

/**
 * The chats of the sidebar. A right-click on the list or on a heading opens the choices
 * for its sections and its order, as in the app's own chat list.
 */
export function OrganisedChats({
  view,
  onView,
  order,
  onOrder,
  chats,
  groups,
  tags,
  snoozeTimes,
  activeId,
  organise,
  list,
}: OrganisedChatsProps) {
  const [question, setQuestion] = useState<Question | null>(null);
  const close = () => setQuestion(null);
  const menuItems: SectionProps["menuItems"] = (row, closeMenu) => {
    const item = chats.find(({ chat }) => chat.id === row.id);
    return (
      item && (
        <OrganiseMenuItems
          item={item}
          groups={groups}
          tags={tags}
          snoozeTimes={snoozeTimes}
          organise={organise}
          onPickTime={() => setQuestion({ kind: "time", id: row.id })}
          onNew={(kind) => setQuestion({ kind, id: row.id })}
          close={closeMenu}
        />
      )
    );
  };
  const sorted = sortChats(chats, view, order);
  const viewMenu = <ViewMenuItems parts={CONTEXT_MENU_PARTS} view={view} onView={onView} />;
  const onReorder = (moved: string[]) =>
    onOrder(
      reorderChatIds(
        order,
        sorted.map(({ chat }) => chat.id),
        moved,
      ),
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
            {sorted.length === 0 && <SidebarListEmpty icon={ChatsCircle} title={text("empty")} />}
            {sectionsOf(sorted, view.groupBy, groups).map(({ key, ...section }) => (
              <ChatSection
                key={`${view.groupBy}:${key}`}
                {...section}
                view={view}
                activeId={activeId}
                list={list}
                menuItems={menuItems}
                viewMenu={viewMenu}
                onReorder={onReorder}
              />
            ))}
          </div>
        </ContextMenuTrigger>
        <ContextMenuContent className={VIEW_MENU_CLASS}>{viewMenu}</ContextMenuContent>
      </ContextMenu>
      {question?.kind === "time" && (
        <WakeTimeDialog onSave={(until) => organise.snooze(question.id, until)} onClose={close} />
      )}
      {(question?.kind === "group" || question?.kind === "tag") && (
        <NameDialog
          title={text(`${question.kind}_new`)}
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
