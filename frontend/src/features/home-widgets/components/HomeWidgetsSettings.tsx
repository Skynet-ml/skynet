"use client";

import { msg } from "@/shared/lib/messages";
import { useState } from "react";

import { formatRelativeTime } from "@/shared/lib/formatters";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import {
  ArrowsClockwise,
  ChatText,
  DeviceMobile,
  PencilSimple,
  Plus,
  Trash,
  X,
  type Icon,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { PairedFields } from "@/shared/ui/paired-may";
import type { HomeWidget, WidgetActions, WidgetInWork, WidgetsLoad } from "../types";
import { PhonePreview } from "./PhonePreview";

const ROW = "flex min-h-14 w-full items-center gap-3 border border-border/50 px-3 py-2 text-start";

/** Settings > Home screen widgets: the widgets that agents made, how each one looks on a phone, and their buttons, checklists and counters. */
export function HomeWidgetsSettings({
  load,
  widgets,
  inWork,
  actions,
}: {
  load: WidgetsLoad;
  widgets: HomeWidget[];
  inWork: WidgetInWork[];
  actions: WidgetActions;
}) {
  const [chosen, setChosen] = useState<string | null>(null);
  // Undefined: closed. Null: a new widget.
  const [asked, setAsked] = useState<HomeWidget | null | undefined>(undefined);
  const [removed, setRemoved] = useState<HomeWidget | null>(null);
  const may = usePairedMay("POST /local/engine/v1/homeWidgets/ask");
  const shown = widgets.find((widget) => widget.id === chosen) ?? widgets[0];
  const empty = load === "ready" && widgets.length === 0 && inWork.length === 0;
  const detail = shown && (
    <Detail
      widget={shown}
      actions={actions}
      onChange={() => setAsked(shown)}
      onRemove={() => setRemoved(shown)}
    />
  );
  return (
    <section className="@container flex flex-col gap-3 py-3">
      <div className="flex min-h-8 items-center justify-between gap-3">
        <SettingsHeading icon={DeviceMobile}>{msg("home_widgets.title")}</SettingsHeading>
        {!empty && load !== "failed" && (
          <Button size="sm" disabled={load === "loading" || !may} onClick={() => setAsked(null)}>
            <Plus className="size-3.5" aria-hidden="true" />
            {msg("home_widgets.new")}
          </Button>
        )}
      </div>
      {load === "ready" && !empty && (
        <p className="text-xs text-pretty text-muted-foreground">{msg("home_widgets.where")}</p>
      )}
      {load === "loading" && <Loading />}
      {load === "failed" && (
        <InlineErrorRow
          title={msg("home_widgets.list_failed")}
          message={msg("home_widgets.kept_hint")}
          action={
            <Button variant="ghost" size="xs" onClick={actions.reload}>
              {msg("home_widgets.retry")}
            </Button>
          }
        />
      )}
      {empty && (
        <EmptyState
          icon={DeviceMobile}
          iconWrap="tile"
          variant="compact"
          title={msg("home_widgets.empty")}
          description={msg("home_widgets.start_hint")}
          action={may ? { label: msg("home_widgets.new"), icon: Plus, onClick: () => setAsked(null) } : undefined}
        />
      )}
      {load === "ready" && !empty && (
        <div className="flex items-start gap-6">
          <RowList className="flex min-w-0 flex-1 flex-col gap-2">
            {inWork.map((work) => (
              <li key={work.id}>
                <InWorkRow work={work} actions={actions} />
              </li>
            ))}
            {widgets.map((widget) => (
              <li key={widget.id} className="flex flex-col">
                <button
                  type="button"
                  aria-pressed={widget === shown}
                  onClick={() => setChosen(widget.id)}
                  className={cn(
                    ROW,
                    "cursor-pointer transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset",
                    widget === shown && "bg-accent/55",
                  )}
                >
                  <span className="flex min-w-0 flex-1 flex-col items-start">
                    <span
                      dir="auto"
                      title={widget.title}
                      className="max-w-full truncate text-sm font-medium"
                    >
                      {widget.title}
                    </span>
                    <Status widget={widget} />
                  </span>
                </button>
                {/* Beside the list there is no room for the preview, so it opens under its row. */}
                {widget === shown && <div className="py-4 @xl:hidden">{detail}</div>}
              </li>
            ))}
          </RowList>
          {detail && <div className="hidden w-64 shrink-0 @xl:block">{detail}</div>}
        </div>
      )}
      <AskDialog
        key={asked === undefined ? "closed" : (asked?.id ?? "new")}
        open={asked !== undefined}
        widget={asked ?? null}
        onClose={() => setAsked(undefined)}
        onAsk={(request) => actions.ask(request, asked?.id ?? null)}
      />
      <ConfirmDialog
        open={removed !== null}
        onOpenChange={(open) => !open && setRemoved(null)}
        variant="danger"
        title={msg("home_widgets.remove_title", { name: removed?.title ?? "" })}
        description={msg("home_widgets.remove_all_hint")}
        confirmLabel={msg("home_widgets.remove")}
        cancelLabel={msg("home_widgets.cancel")}
        onConfirm={() => {
          if (removed) actions.remove(removed.id);
          setRemoved(null);
        }}
      />
    </section>
  );
}

function Status({ widget: { busy, failure, refreshedAt } }: { widget: HomeWidget }) {
  if (busy)
    return (
      <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Spinner now className="size-3" />
        {msg(`home_widgets.${busy}`)}
      </span>
    );
  return (
    <span className={cn("text-xs", failure ? "text-[var(--danger)]" : "text-muted-foreground")}>
      {msg(failure ? "home_widgets.not_refreshed" : "home_widgets.refreshed", { time: formatRelativeTime(refreshedAt) })}
    </span>
  );
}

function InWorkRow({ work, actions }: { work: WidgetInWork; actions: WidgetActions }) {
  const may = usePairedMay("POST /local/engine/v1/homeWidgets/dismiss");
  return (
    <div className={ROW}>
      <span className="flex min-w-0 flex-1 flex-col items-start">
        <span dir="auto" title={work.request} className="max-w-full truncate text-sm font-medium">
          {work.request}
        </span>
        {work.failure ? (
          <span role="alert" className="text-xs text-[var(--danger)]">
            {msg("home_widgets.not_made", { reason: work.failure })}
          </span>
        ) : (
          <span role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <Spinner now className="size-3" />
            {msg("home_widgets.making")}
          </span>
        )}
      </span>
      <span className="flex shrink-0">
        <Action
          icon={ChatText}
          label={msg("home_widgets.open_chat")}
          onClick={() => actions.openChat(work.chatId)}
        />
        {work.failure && (
          <Action icon={X} label={msg("home_widgets.dismiss")} disabled={!may} onClick={() => actions.dismiss(work.id)} />
        )}
      </span>
    </div>
  );
}

/** The chosen widget: its preview, what went wrong, and what you can do with it. */
function Detail({
  widget,
  actions,
  onChange,
  onRemove,
}: {
  widget: HomeWidget;
  actions: WidgetActions;
  onChange: () => void;
  onRemove: () => void;
}) {
  const { id, chat, busy, failure } = widget;
  const may = usePairedMay("POST /local/engine/v1/homeWidgets/ask");
  return (
    <div className="mx-auto flex w-64 flex-col gap-3">
      <div className="flex justify-end">
        <Action
          icon={ArrowsClockwise}
          label={msg("home_widgets.refresh")}
          disabled={busy !== null || !may}
          onClick={() => actions.refresh(id)}
        />
        {chat && (
          <Action
            icon={ChatText}
            label={msg("home_widgets.made_in", { name: chat.title })}
            onClick={() => actions.openChat(chat.id)}
          />
        )}
        <Action
          icon={PencilSimple}
          label={msg("home_widgets.change")}
          disabled={busy !== null || !may}
          onClick={onChange}
        />
        <Action icon={Trash} label={msg("home_widgets.remove")} danger disabled={!may} onClick={onRemove} />
      </div>
      {failure && !busy && (
        <p role="alert" className="text-xs text-pretty text-[var(--danger)]">
          {msg("home_widgets.shows_last", { reason: failure })}
        </p>
      )}
      <PairedFields call="POST /local/engine/v1/homeWidgets/edit">
        <PhonePreview
          widget={widget}
          onPress={(action) => actions.press(id, action)}
          onEdit={(edit) => actions.edit(id, edit)}
        />
      </PairedFields>
    </div>
  );
}

function Action({
  icon: ActionIcon,
  label,
  danger = false,
  disabled,
  onClick,
}: {
  icon: Icon;
  label: string;
  danger?: boolean;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <TooltipButton tooltip={label}>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        disabled={disabled}
        onClick={onClick}
        className={cn(
          "text-muted-foreground max-md:size-11",
          danger && "hover:bg-destructive/10 hover:text-destructive",
        )}
      >
        <ActionIcon className="size-4" aria-hidden="true" />
      </Button>
    </TooltipButton>
  );
}

function AskDialog({
  open,
  widget,
  onClose,
  onAsk,
}: {
  open: boolean;
  widget: HomeWidget | null;
  onClose: () => void;
  onAsk: (request: string) => void;
}) {
  const [request, setRequest] = useState("");
  const label = msg(widget ? "home_widgets.change_label" : "home_widgets.new_label");
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={(next) => !next && onClose()}
      title={widget ? msg("home_widgets.change_title", { name: widget.title }) : msg("home_widgets.new_title")}
      description={msg("home_widgets.chat_hint")}
      confirmLabel={msg("home_widgets.ask")}
      cancelLabel={msg("home_widgets.cancel")}
      confirmDisabled={request.trim() === ""}
      onConfirm={() => {
        onAsk(request.trim());
        onClose();
      }}
    >
      <Textarea
        dir="auto"
        rows={4}
        value={request}
        aria-label={label}
        placeholder={msg(widget ? "home_widgets.change_example" : "home_widgets.new_example")}
        onChange={(event) => setRequest(event.target.value)}
      />
    </ConfirmDialog>
  );
}

function Loading() {
  return (
    <div role="status" aria-label={msg("home_widgets.loading")} className="flex items-start gap-6">
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        {[0, 1, 2].map((row) => (
          <div key={row} className={ROW}>
            <span className="flex flex-col">
              <span className="text-sm">
                <TextBone>{msg("home_widgets.title")}</TextBone>
              </span>
              <span className="text-xs">
                <TextBone>{msg("home_widgets.making")}</TextBone>
              </span>
            </span>
          </div>
        ))}
      </div>
      <Bone className="mt-11 hidden h-96 w-64 shrink-0 @xl:block" />
    </div>
  );
}
