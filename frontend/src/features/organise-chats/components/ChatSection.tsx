"use client";

import { ConversationList } from "@/features/agent-panel";
import { GroupNewButton, SidebarGroupHeader } from "@/features/sidebar";
import { msg } from "@/shared/lib/messages";
import { CountPill } from "@/shared/ui/count-badge";
import type { Section } from "../list-view";
import type { OrganisedChat, SectionProps } from "../types";
import { wakeLabel } from "../wake-label";

const ids = (chats: readonly OrganisedChat[], has: (chat: OrganisedChat) => boolean) =>
  new Set(chats.filter(has).map(({ chat }) => chat.id));

/** One heading with the app's own chat list under it. Without a label the list has no heading. */
export function ChatSection({
  label,
  icon,
  chats,
  count = false,
  hidePin,
  view,
  activeId,
  list,
  menuItems,
  viewMenu,
  onReorder,
  folder,
  open,
  onToggle,
  onNewIn,
}: SectionProps & Section) {
  const manual = view.sort === "manual";
  // As in the app: only a date sort shows the date labels.
  const dates = !label && view.groupBy === "date" && !manual && view.sort !== "name";
  const wakes = new Map(chats.map(({ chat, wakesAt }) => [chat.id, wakesAt]));
  return (
    <div className={label ? "[&:first-child>div:first-child]:mt-2" : "pt-2"}>
      {label && (
        <SidebarGroupHeader
          label={label}
          icon={icon}
          open={open}
          onToggle={onToggle}
          actions={
            count ? (
              <CountPill className="me-1 text-[0.8125rem]">{chats.length}</CountPill>
            ) : (
              folder && (
                <GroupNewButton
                  label={msg("sidebar.chats.new_session")}
                  onClick={() => onNewIn(folder)}
                />
              )
            )
          }
          menu={viewMenu}
        />
      )}
      {open && (
        <ConversationList
          conversations={chats.map(({ chat }) => chat)}
          loading={false}
          flat={!dates}
          hideWorkspace={view.groupBy === "folder"}
          // The date labels have a "Pinned" heading too.
          hidePin={hidePin || dates}
          sortBy={view.sort === "createdAt" ? "createdAt" : "updatedAt"}
          onReorder={manual ? onReorder : undefined}
          activeId={activeId}
          unreadIds={ids(chats, ({ unread }) => unread)}
          busyIds={ids(chats, ({ busy }) => busy)}
          waitingIds={ids(chats, ({ waiting }) => waiting)}
          menuItems={menuItems}
          detail={({ id }) => {
            const at = wakes.get(id);
            return at ? wakeLabel(at) : null;
          }}
          {...list}
        />
      )}
    </div>
  );
}
