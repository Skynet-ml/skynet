"use client";

import type { ComponentType } from "react";
import {
  menuChoice,
  menuSubmenu,
  type ChatSort,
  type ChatSortDirection,
  type MenuParts,
} from "@/features/sidebar";
import { msg } from "@/shared/lib/messages";
import {
  ArrowsDownUp,
  CalendarBlank,
  CalendarDots,
  Clock,
  Devices,
  DotsSixVertical,
  Folder,
  Folders,
  List,
  Pulse,
  Rows,
  SortAscending,
  SortDescending,
  TextAa,
} from "@/shared/ui/icons";
import type { ListGroupBy, ListView } from "../types";

type Choice<T> = { value: T; label: string; Icon: ComponentType<{ className?: string }> };

/** The sections and the order of the list, with the words and icons of the app's own list menu. */
export function ViewMenuItems({
  parts: P,
  view,
  onView,
}: {
  parts: MenuParts;
  view: ListView;
  onView: (view: ListView) => void;
}) {
  const groupBys: Array<Choice<ListGroupBy>> = [
    { value: "order", label: msg("organise_chats.by_group"), Icon: Folders },
    { value: "need", label: msg("sidebar.chats.group_status"), Icon: Pulse },
    { value: "date", label: msg("sidebar.chats.group_date"), Icon: CalendarDots },
    { value: "folder", label: msg("sidebar.chats.group_folder"), Icon: Folder },
    { value: "environment", label: msg("sidebar.chats.group_environment"), Icon: Devices },
    { value: "none", label: msg("sidebar.chats.group_none"), Icon: List },
  ];
  const sorts: Array<Choice<ChatSort>> = [
    { value: "manual", label: msg("sidebar.chats.sort_manual"), Icon: DotsSixVertical },
    { value: "updatedAt", label: msg("sidebar.chats.last_activity"), Icon: Clock },
    { value: "createdAt", label: msg("sidebar.chats.sort_date_created"), Icon: CalendarBlank },
    { value: "name", label: msg("sidebar.chats.sort_name"), Icon: TextAa },
  ];
  const directions: Array<Choice<ChatSortDirection>> = [
    { value: "desc", label: msg("sidebar.chats.sort_desc"), Icon: SortDescending },
    { value: "asc", label: msg("sidebar.chats.sort_asc"), Icon: SortAscending },
  ];
  const manual = view.sort === "manual";
  const now = <T,>(choices: Array<Choice<T>>, value: T) =>
    choices.find((choice) => choice.value === value)?.label ?? null;
  return (
    <>
      {menuSubmenu(
        P,
        Rows,
        msg("sidebar.chats.group_by"),
        now(groupBys, view.groupBy),
        groupBys.map(({ value, label, Icon }) =>
          menuChoice(
            P,
            value,
            label,
            value === view.groupBy,
            // The date headings need chats in the order of a date.
            () =>
              onView(
                value === "date" && (manual || view.sort === "name")
                  ? { groupBy: value, sort: "updatedAt", direction: "desc" }
                  : { ...view, groupBy: value },
              ),
            false,
            Icon,
          ),
        ),
      )}
      {menuSubmenu(
        P,
        ArrowsDownUp,
        msg("sidebar.chats.sort_label"),
        now(sorts, view.sort),
        <>
          {sorts.map(({ value, label, Icon }) =>
            menuChoice(
              P,
              value,
              label,
              value === view.sort,
              // Names start at A and dates at the newest, as in the app's own list.
              () => onView({ ...view, sort: value, direction: value === "name" ? "asc" : "desc" }),
              false,
              Icon,
            ),
          )}
          <P.Separator />
          {directions.map(({ value, label, Icon }) =>
            menuChoice(
              P,
              value,
              label,
              !manual && value === view.direction,
              () => onView({ ...view, direction: value }),
              manual,
              Icon,
            ),
          )}
        </>,
      )}
    </>
  );
}
