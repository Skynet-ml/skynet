"use client";

import * as React from "react";
import { toast } from "react-toastify";

import type { ScheduledTaskInfo } from "@/features/local-engine/types";
import { useConnect } from "@/features/t3-connect";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Plus, Trash } from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";

import { MAX_FILTERS, type FilterDraft, type FilterOp, type TaskDraft } from "../../lib/engine-schedule-draft";
import { ScheduleComputerContext, useScheduleCalls } from "../../lib/schedule-computer";
import { Choice } from "./Choice";
import { Field } from "./Field";

const OPS: readonly FilterOp[] = ["equals", "notEquals", "startsWith", "in", "exists"];

/** What happens to a request from outside while this computer is offline: the choice is in the T3 Connect settings. */
function OutsideNote() {
  const holds = useConnect().state?.link?.holdWebhooks;
  if (typeof holds !== "boolean") return null;
  return (
    <p className="text-xs text-muted-foreground">
      {msg(holds ? "t3_connect.webhook.held" : "t3_connect.webhook.live")}
    </p>
  );
}

/** The address of a saved webhook. A new address stops the old one, so it asks first. */
function WebhookAddress({ task }: { task: ScheduledTaskInfo | null }) {
  const [asking, setAsking] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const { call, failure } = useScheduleCalls();
  const computer = React.useContext(ScheduleComputerContext);
  const url = task?.webhook?.url;
  if (!task || !url) {
    return (
      <Field label={msg("engine_schedule.webhook.url")}>
        <p className="text-sm text-muted-foreground">{msg("engine_schedule.webhook.url_later")}</p>
      </Field>
    );
  }
  const rotate = async () => {
    setBusy(true);
    try {
      await call("rotateWebhook", task.id);
      setAsking(false);
    } catch (error) {
      toast.error(failure(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Field
      label={msg("engine_schedule.webhook.url")}
      hint={
        computer
          ? msg(task.webhook?.public ? "computer_links.schedules.webhook_public" : "computer_links.schedules.webhook_local", {
              name: computer.name,
            })
          : msg(task.webhook?.public ? "t3_connect.webhook.public" : "engine_schedule.webhook.local_only")
      }
    >
      <div className="flex items-center gap-1">
        <Input
          readOnly
          dir="ltr"
          value={url}
          aria-label={msg("engine_schedule.webhook.url")}
          className="font-mono text-xs"
        />
        <CopyButton
          text={url}
          ariaLabel={msg("shared.agent.copy")}
          copiedAriaLabel={msg("clipboard.copied")}
        />
      </div>
      {task.webhook?.public && !computer && <OutsideNote />}
      {asking ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="min-w-36 flex-1 text-xs text-muted-foreground">
            {msg("engine_schedule.webhook.rotate_note")}
          </p>
          <Button type="button" size="xs" variant="destructive" disabled={busy} onClick={() => void rotate()}>
            {msg("engine_schedule.webhook.rotate")}
          </Button>
          <Button type="button" size="xs" variant="ghost" disabled={busy} onClick={() => setAsking(false)}>
            {msg("continuous_tab.schedule.cancel")}
          </Button>
        </div>
      ) : (
        <Button type="button" size="xs" variant="ghost" className="self-start" onClick={() => setAsking(true)}>
          {msg("engine_schedule.webhook.rotate")}
        </Button>
      )}
    </Field>
  );
}

/** The address alone, for a paired browser that may change it but not the task. */
export function WebhookAddressDialog({ task, onClose }: { task: ScheduledTaskInfo; onClose: () => void }) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow title={msg("engine_schedule.edit_title")} description={task.title} />
        <WebhookAddress task={task} />
      </DialogContent>
    </Dialog>
  );
}

let filterCount = 0;

function Filters({
  filters,
  onChange,
}: {
  filters: readonly FilterDraft[];
  onChange: (filters: readonly FilterDraft[]) => void;
}) {
  const set = (key: string, patch: Partial<FilterDraft>) =>
    onChange(filters.map((each) => (each.key === key ? { ...each, ...patch } : each)));
  return (
    <Field label={msg("engine_schedule.filters")} hint={msg("engine_schedule.filters.hint")}>
      {filters.map((filter, index) => {
        const number = index + 1;
        return (
          <div key={filter.key} className="flex flex-col gap-1.5">
            <div className="flex items-center gap-1">
              <Input
                dir="ltr"
                value={filter.path}
                placeholder="body.action"
                aria-label={msg("engine_schedule.filters.path", { number })}
                onChange={(event) => set(filter.key, { path: event.target.value })}
              />
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label={msg("engine_schedule.filters.remove", { number })}
                onClick={() => onChange(filters.filter((each) => each !== filter))}
              >
                <Trash className="size-4" aria-hidden />
              </Button>
            </div>
            <div className="flex items-center gap-2">
              <div className="w-44 shrink-0">
                <Choice
                  label={msg("engine_schedule.filters.op", { number })}
                  value={filter.op}
                  options={OPS.map((op) => ({ value: op, text: msg(`engine_schedule.filters.op.${op}`) }))}
                  onChange={(op) => set(filter.key, { op })}
                />
              </div>
              {filter.op !== "exists" && (
                <Input
                  dir="ltr"
                  value={filter.value}
                  placeholder={filter.op === "in" ? "opened, reopened" : "opened"}
                  aria-label={msg("engine_schedule.filters.value", { number })}
                  onChange={(event) => set(filter.key, { value: event.target.value })}
                />
              )}
            </div>
          </div>
        );
      })}
      <Button
        type="button"
        variant="outline"
        size="xs"
        className="self-start"
        disabled={filters.length >= MAX_FILTERS}
        onClick={() =>
          onChange([...filters, { key: `new-${++filterCount}`, path: "", op: "equals", value: "" }])
        }
      >
        <Plus aria-hidden />
        {msg("engine_schedule.filters.add")}
      </Button>
    </Field>
  );
}

/** What starts a webhook task, and which requests it takes. */
export function WebhookFields({
  draft,
  task,
  onChange,
}: {
  draft: TaskDraft;
  /** The task as the engine has it; null for a new one. */
  task: ScheduledTaskInfo | null;
  onChange: (patch: Partial<TaskDraft>) => void;
}) {
  const id = React.useId();
  return (
    <>
      <WebhookAddress task={task} />
      <p className="text-xs text-muted-foreground">
        {msg("engine_schedule.webhook.prompt_hint")}{" "}
        <bdi dir="ltr" className="font-mono">
          {"{{body.path}} {{headers.name}} {{query.name}} {{body}} {{request}}"}
        </bdi>
      </p>
      <Field htmlFor={`${id}-age`} label={msg("engine_schedule.webhook.max_age")}>
        <NumberInput
          id={`${id}-age`}
          value={draft.maxAgeMinutes}
          min={1}
          max={1440}
          onChange={(maxAgeMinutes) => onChange({ maxAgeMinutes })}
          onClear={() => onChange({ maxAgeMinutes: "" })}
        />
      </Field>
      <Filters filters={draft.filters} onChange={(filters) => onChange({ filters })} />
      <Field
        htmlFor={`${id}-replay`}
        label={msg("engine_schedule.webhook.replay_key")}
        hint={msg("engine_schedule.webhook.replay_hint")}
      >
        <Input
          id={`${id}-replay`}
          dir="ltr"
          value={draft.replayKey}
          placeholder="{{headers.delivery-id}}"
          onChange={(event) => onChange({ replayKey: event.target.value })}
        />
      </Field>
      <Field
        htmlFor={`${id}-coalesce`}
        label={msg("engine_schedule.webhook.coalesce_key")}
        hint={msg("engine_schedule.webhook.coalesce_hint")}
      >
        <Input
          id={`${id}-coalesce`}
          dir="ltr"
          value={draft.coalesceKey}
          placeholder="{{body.id}}"
          onChange={(event) => onChange({ coalesceKey: event.target.value })}
        />
      </Field>
      <Field htmlFor={`${id}-window`} label={msg("engine_schedule.webhook.window")}>
        <NumberInput
          id={`${id}-window`}
          value={draft.coalesceWindow}
          min={10}
          max={3600}
          placeholder={120}
          onChange={(coalesceWindow) => onChange({ coalesceWindow })}
          onClear={() => onChange({ coalesceWindow: "" })}
        />
      </Field>
      <div className="flex items-center justify-between gap-3">
        <label htmlFor={`${id}-signed`} className="text-sm">
          {msg("engine_schedule.signature")}
          <span className="block text-xs text-muted-foreground">{msg("engine_schedule.signature.hint")}</span>
        </label>
        <Switch
          id={`${id}-signed`}
          checked={draft.signed}
          onCheckedChange={(signed) => onChange({ signed })}
        />
      </div>
      {draft.signed && (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field htmlFor={`${id}-header`} label={msg("engine_schedule.signature.header")}>
            <Input
              id={`${id}-header`}
              dir="ltr"
              value={draft.signatureHeader}
              onChange={(event) => onChange({ signatureHeader: event.target.value })}
            />
          </Field>
          <Field htmlFor={`${id}-prefix`} label={msg("engine_schedule.signature.prefix")}>
            <Input
              id={`${id}-prefix`}
              dir="ltr"
              value={draft.signaturePrefix}
              onChange={(event) => onChange({ signaturePrefix: event.target.value })}
            />
          </Field>
          <Field htmlFor={`${id}-encoding`} label={msg("engine_schedule.signature.encoding")}>
            <Choice
              id={`${id}-encoding`}
              value={draft.signatureEncoding}
              options={[
                { value: "hex", text: "Hex" },
                { value: "base64", text: "Base64" },
              ]}
              onChange={(signatureEncoding) => onChange({ signatureEncoding })}
            />
          </Field>
          <Field htmlFor={`${id}-secret`} label={msg("engine_schedule.signature.secret")}>
            <Input
              id={`${id}-secret`}
              dir="ltr"
              type="password"
              autoComplete="new-password"
              value={draft.secret}
              placeholder={task?.webhook?.hasSecret ? msg("engine_schedule.signature.unchanged") : undefined}
              onChange={(event) => onChange({ secret: event.target.value })}
            />
          </Field>
        </div>
      )}
    </>
  );
}
