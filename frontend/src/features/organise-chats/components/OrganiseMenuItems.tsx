"use client";

import type { ComponentType, ReactNode } from "react";
import {
  DROPDOWN_MENU_PARTS as P,
  menuAction,
  menuChoice,
} from "@/features/sidebar";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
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
import { text } from "../text";
import type { OrganiseActions, OrganisedChat, OrganisedChatsProps, SnoozePreset } from "../types";
import { wakeLabel } from "../wake-label";

type Icon = ComponentType<{ className?: string }>;

const PRESETS: readonly SnoozePreset[] = ["3h", "evening", "tomorrow", "week"];

function Row({ icon: IconOf, label, onClick }: { icon: Icon; label: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className={COMPACT_POPOVER_ITEM_CLASS}>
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
  children,
}: {
  icon: Icon;
  label: string;
  value?: string | null;
  children: ReactNode;
}) {
  return (
    <DropdownMenu modal={false} dir={getActiveDir()}>
      <DropdownMenuTrigger asChild>
        <button type="button" className={cn(COMPACT_POPOVER_ITEM_CLASS, "data-[state=open]:bg-muted")}>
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
  snoozeTimes,
  organise,
  onPickTime,
  onNew,
  close,
}: Pick<OrganisedChatsProps, "groups" | "tags" | "snoozeTimes"> & {
  item: OrganisedChat;
  organise: OrganiseActions;
  onPickTime: () => void;
  onNew: (kind: "group" | "tag") => void;
  close: () => void;
}) {
  const id = item.chat.id;
  const then = (act: () => void) => () => {
    act();
    close();
  };
  return (
    <>
      <Row
        icon={item.done ? ArrowUUpLeft : CheckCircle}
        label={text(item.done ? "mark_open" : "mark_done")}
        onClick={then(() => organise.setDone(id, !item.done))}
      />
      {item.wakesAt !== null ? (
        <Row icon={Clock} label={text("wake")} onClick={then(() => organise.snooze(id, null))} />
      ) : (
        // A chat that waits for an answer cannot be snoozed: the question would go out of sight.
        !item.done &&
        !item.waiting && (
          <MoreRow icon={Clock} label={text("snooze")}>
            {PRESETS.map((preset) => {
              const at = snoozeTimes[preset];
              return (
                at && (
                  <P.Item
                    key={preset}
                    className="text-[0.8125rem]"
                    onSelect={then(() => organise.snooze(id, at))}
                  >
                    <span className="flex-1">{text(`snooze_${preset}`)}</span>
                    <span className="ps-4 text-muted-foreground tabular-nums">{wakeLabel(at)}</span>
                  </P.Item>
                )
              );
            })}
            <P.Separator />
            {menuAction(P, "custom", CalendarDots, text("snooze_custom"), then(onPickTime))}
          </MoreRow>
        )
      )}
      <MoreRow icon={Folders} label={text("group")} value={item.group}>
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
        {menuAction(P, "new", Plus, text("group_new"), then(() => onNew("group")))}
        {item.group !== null &&
          menuAction(
            P,
            "leave",
            ArrowUUpLeft,
            text("group_leave"),
            then(() => organise.setGroup(id, null)),
          )}
      </MoreRow>
      <MoreRow icon={Tag} label={text("tags")} value={item.tags.join(", ") || null}>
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
        {menuAction(P, "new", Plus, text("tag_new"), then(() => onNew("tag")))}
      </MoreRow>
    </>
  );
}
