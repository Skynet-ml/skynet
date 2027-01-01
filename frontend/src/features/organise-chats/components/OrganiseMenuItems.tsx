"use client";

import type { ComponentType, ReactNode } from "react";
import {
  DROPDOWN_MENU_PARTS as P,
  menuAction,
  menuChoice,
} from "@/features/sidebar";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import {
  COMPACT_POPOVER_ACTION_CLASS,
  COMPACT_POPOVER_ICON_CLASS,
} from "@/shared/ui/compact-popover-menu";
import {
  ArrowUUpLeft,
  CalendarDots,
  CaretRight,
  CheckCircle,
  Clock,
  Folders,
  Plus,
  Tag,
} from "@/shared/ui/icons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { snoozeMenu, wakesAt } from "../snooze-choices";
import type { OrganiseActions, OrganisedChat, OrganisedChatsProps } from "../types";
import { choiceName } from "../choice-label";
import { wakeLabel } from "../wake-label";

type Icon = ComponentType<{ className?: string }>;

function Row({
  icon: IconOf,
  label,
  disabled,
  onClick,
}: {
  icon: Icon;
  label: string;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <button type="button" disabled={disabled} onClick={onClick} className={COMPACT_POPOVER_ACTION_CLASS}>
      <IconOf className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
      <span className="flex-1 text-start">{label}</span>
    </button>
  );
}

/** A row that opens a second menu beside the first one. */
function MoreRow({
  icon: IconOf,
  label,
  value,
  disabled,
  children,
}: {
  icon: Icon;
  label: string;
  value?: string | null;
  disabled: boolean;
  children: ReactNode;
}) {
  return (
    <DropdownMenu modal={false} dir={getActiveDir()}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          disabled={disabled}
          className={cn(COMPACT_POPOVER_ACTION_CLASS, "data-[state=open]:bg-muted")}
        >
          <IconOf className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
          <span className="flex-1 text-start">{label}</span>
          {value && (
            <span className="max-w-20 truncate text-xs text-muted-foreground" dir="auto">
              {value}
            </span>
          )}
          <CaretRight
            className="size-3.5 shrink-0 text-muted-foreground rtl:-scale-x-100"
            aria-hidden="true"
          />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side={getActiveDir() === "rtl" ? "left" : "right"}
        align="start"
        className="min-w-44"
      >
        {children}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The rows that organise a chat. They stand above the usual rows of the chat's menu. */
export function OrganiseMenuItems({
  item,
  groups,
  tags,
  snoozeChoices,
  organise,
  onPickTime,
  onNew,
  close,
}: Pick<OrganisedChatsProps, "groups" | "tags" | "snoozeChoices"> & {
  item: OrganisedChat;
  organise: OrganiseActions;
  onPickTime: () => void;
  onNew: (kind: "group" | "tag") => void;
  close: () => void;
}) {
  const off = !usePairedMay("POST /local/engine/v1/organise/setDone");
  const groupsOff = !usePairedMay("POST /local/engine/v1/organise/setGroup");
  const id = item.chat.id;
  const quick = snoozeMenu(snoozeChoices ?? [], new Date());
  const then = (act: () => void) => () => {
    act();
    close();
  };
  return (
    <>
      <Row
        icon={item.done ? ArrowUUpLeft : CheckCircle}
        label={msg(item.done ? "organise_chats.mark_open" : "organise_chats.mark_done")}
        disabled={off}
        onClick={then(() => organise.setDone(id, !item.done))}
      />
      {item.wakesAt !== null ? (
        <Row icon={Clock} label={msg("organise_chats.wake")} disabled={off} onClick={then(() => organise.snooze(id, null))} />
      ) : (
        // A chat that waits for an answer cannot be snoozed: the question would go out of sight.
        !item.done &&
        !item.waiting && (
          <MoreRow icon={Clock} label={msg("organise_chats.snooze")} disabled={off}>
            {quick.map(({ choice, at }) => (
              <P.Item
                key={at.toISOString()}
                className="text-[0.8125rem]"
                // "In 3 hours" counts from the click, not from when the menu opened.
                onSelect={then(() => organise.snooze(id, wakesAt(choice, new Date()).toISOString()))}
              >
                <span className="flex-1">{choiceName(choice)}</span>
                <span className="ps-4 text-muted-foreground tabular-nums">
                  {wakeLabel(at.toISOString())}
                </span>
              </P.Item>
            ))}
            {quick.length > 0 && <P.Separator />}
            {menuAction(P, "custom", CalendarDots, msg("organise_chats.snooze_custom"), then(onPickTime))}
          </MoreRow>
        )
      )}
      <MoreRow
        icon={CheckCircle}
        label={msg("organise_chats.auto_done")}
        value={item.autoDone ? null : msg("organise_chats.auto_done_never")}
        disabled={off}
      >
        {([true, false] as const).map((on) =>
          menuChoice(
            P,
            String(on),
            msg(on ? "organise_chats.auto_done_follow" : "organise_chats.auto_done_never"),
            item.autoDone === on,
            then(() => organise.setAutoDone(id, on)),
          ),
        )}
      </MoreRow>
      <MoreRow icon={Folders} label={msg("organise_chats.group")} value={item.group} disabled={groupsOff}>
        {groups.map((group) =>
          menuChoice(
            P,
            group,
            group,
            group === item.group,
            then(() => organise.setGroup(id, group)),
          ),
        )}
        {groups.length > 0 && <P.Separator />}
        {menuAction(P, "new", Plus, msg("organise_chats.group_new"), then(() => onNew("group")))}
        {item.group !== null &&
          menuAction(
            P,
            "leave",
            ArrowUUpLeft,
            msg("organise_chats.group_leave"),
            then(() => organise.setGroup(id, null)),
          )}
      </MoreRow>
      <MoreRow icon={Tag} label={msg("organise_chats.tags")} value={item.tags.join(", ") || null} disabled={off}>
        {tags.map((tag) =>
          menuChoice(
            P,
            tag,
            tag,
            item.tags.includes(tag),
            then(() => organise.toggleTag(id, tag)),
          ),
        )}
        {tags.length > 0 && <P.Separator />}
        {menuAction(P, "new", Plus, msg("organise_chats.tag_new"), then(() => onNew("tag")))}
      </MoreRow>
    </>
  );
}
