"use client";

import * as React from "react";

import { EngineError, engineCall } from "@/features/local-engine";
import type {
  EngineMcpServer,
  EngineMcpSetup,
  EngineMcpValue,
} from "@/features/local-engine/types";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { refuseInvalidFields } from "@/shared/ui/field-error";
import { Check, Plus, Trash } from "@/shared/ui/icons";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { PathPickerButton } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";

import { RowAction } from "./RowAction";

/** What the form opens with: a new server, a found one, or a saved one. */
export type ServerFormStart = {
  name: string;
  isNew: boolean;
  folder: string | null;
  on: boolean;
  setup: EngineMcpSetup;
  /** For a saved command. Null: the form has no such choice. */
  start: { on: boolean; locked: boolean } | null;
};

export const EMPTY_SETUP: EngineMcpSetup = {
  kind: "command",
  command: "",
  args: [],
  address: "",
  values: [],
  client: null,
};
const NO_CLIENT = { id: "", secret: "", secretSaved: false, issuer: "", tokenAddress: "" };

/** The text for a reason of the engine. Null: the reason names no field. */
function problemText(reason: string): string | null {
  switch (reason.replace(/^(variable:\w+):\d+$/, "$1")) {
    case "name:invalid":
      return msg("connectors.engine_mcp.name_invalid");
    case "name:taken":
      return msg("connectors.engine_mcp.name_taken");
    case "command:missing":
      return msg("connectors.local_mcp.command_invalid");
    case "url:missing":
    case "url:invalid":
    case "issuer:invalid":
    case "tokenEndpoint:invalid":
      return msg("connectors.local_mcp.url_invalid");
    case "clientId:missing":
      return msg("connectors.engine_mcp.client_id_missing");
    case "clientSecret:missing":
      return msg("connectors.engine_mcp.client_secret_missing");
    case "variable:name":
      return msg("connectors.engine_mcp.value_name_invalid");
    case "variable:duplicate":
      return msg("connectors.engine_mcp.value_duplicate");
    case "variable:value":
      return msg("connectors.engine_mcp.value_missing");
    default:
      return null;
  }
}

function TextField({
  label,
  error,
  className,
  children,
  ...props
}: { label: string; error: string | null } & React.ComponentProps<typeof Input>) {
  const id = React.useId();
  return (
    <div className="flex flex-col gap-1">
      <Label htmlFor={id} className="text-xs">
        {label}
      </Label>
      <div className="flex items-center gap-1">
        <Input
          id={id}
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? `${id}-error` : undefined}
          className={cn(TOUCH_FIELD_SM, className)}
          {...props}
        />
        {children}
      </div>
      {error && (
        <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

/** The settings of one server for the agents. A saved secret stays in the engine and only shows as saved. */
export function EngineMcpServerForm({
  start,
  onSaved,
  onCancel,
}: {
  start: ServerFormStart;
  onSaved: (servers: readonly EngineMcpServer[]) => void;
  onCancel: () => void;
}) {
  const id = React.useId();
  const form = React.useRef<HTMLDivElement>(null);
  const [name, setName] = React.useState(start.name);
  const [setup, setSetup] = React.useState(start.setup);
  // Null until the user changes them: one saved argument can hold more than one line.
  const [args, setArgs] = React.useState<string | null>(null);
  const [withChat, setWithChat] = React.useState(start.start?.on ?? false);
  const [busy, setBusy] = React.useState(false);
  const [reason, setReason] = React.useState<string | null>(null);
  const isCommand = setup.kind === "command";
  const { client, values } = setup;

  const change = (part: Partial<EngineMcpSetup>) => {
    setReason(null);
    setSetup((now) => ({ ...now, ...part }));
  };
  const changeValue = (index: number, part: Partial<EngineMcpValue>) =>
    change({ values: values.map((value, i) => (i === index ? { ...value, ...part } : value)) });
  const errorOf = (...fields: string[]) =>
    reason && fields.some((field) => reason.startsWith(`${field}:`)) ? problemText(reason) : null;
  const valueError = (index: number, ...problems: string[]) =>
    problems.some((problem) => reason === `variable:${problem}:${index}`)
      ? problemText(reason!)
      : null;

  const save = async () => {
    if (busy || !name.trim()) return;
    setBusy(true);
    setReason(null);
    try {
      const servers = await engineCall<readonly EngineMcpServer[]>("mcp", "saveServer", {
        name: name.trim(),
        folder: start.folder,
        isNew: start.isNew,
        ...(start.isNew ? { on: start.on } : {}),
        setup: {
          ...setup,
          ...(args === null ? {} : { args: args.split("\n").filter((line) => line.trim()) }),
          ...(start.start && isCommand && withChat !== start.start.on
            ? { startsWithChat: withChat }
            : {}),
        },
      });
      onSaved(servers);
    } catch (error) {
      setReason((error instanceof EngineError && error.reason) || "other");
      refuseInvalidFields(form.current);
    } finally {
      setBusy(false);
    }
  };
  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.key === "Enter" && event.target instanceof HTMLInputElement) void save();
    if (event.key === "Escape") {
      // The settings window must stay open.
      event.stopPropagation();
      onCancel();
    }
  };

  return (
    <div ref={form} className="flex flex-col gap-2.5" onKeyDown={onKeyDown}>
      <TextField
        label={msg("connectors.mcp.field.name")}
        placeholder={msg("connectors.mcp.field.name_placeholder")}
        autoFocus={start.isNew}
        disabled={!start.isNew}
        value={name}
        onChange={(event) => {
          setReason(null);
          setName(event.target.value);
        }}
        error={errorOf("name")}
      />
      {start.isNew && (
        <Segmented
          size="sm"
          label={msg("connectors.local_mcp.type")}
          value={setup.kind}
          onChange={(kind) => change({ kind })}
          options={[
            { value: "command", label: msg("connectors.local_mcp.type.stdio") },
            { value: "address", label: msg("connectors.local_mcp.type.http") },
          ]}
        />
      )}
      {isCommand ? (
        <>
          <TextField
            label={msg("connectors.local_mcp.type.stdio")}
            placeholder="npx"
            className="font-mono"
            value={setup.command}
            onChange={(event) => change({ command: event.target.value })}
            error={errorOf("command")}
          >
            <PathPickerButton kind="file" onPick={(command) => change({ command })} />
          </TextField>
          <div className="flex flex-col gap-1">
            <Label htmlFor={`${id}-args`} className="text-xs">
              {msg("connectors.local_mcp.field.args")}
            </Label>
            <Textarea
              id={`${id}-args`}
              dir="ltr"
              rows={2}
              autoComplete="off"
              spellCheck={false}
              value={args ?? setup.args.join("\n")}
              onChange={(event) => setArgs(event.target.value)}
              className="font-mono"
            />
          </div>
        </>
      ) : (
        <TextField
          label={msg("connectors.mcp.field.url")}
          placeholder={msg("connectors.mcp.field.url_placeholder")}
          value={setup.address}
          onChange={(event) => change({ address: event.target.value })}
          error={errorOf("url")}
        />
      )}
      <div
        role="group"
        aria-labelledby={`${id}-values`}
        className="flex flex-col gap-2 border-t border-border/50 pt-2"
      >
        <p id={`${id}-values`} className="text-xs font-medium">
          {isCommand
            ? msg("connectors.engine_mcp.variables")
            : msg("connectors.engine_mcp.headers")}
        </p>
        {values.map((value, index) => {
          const number = index + 1;
          const kept = value.savedAs !== undefined;
          return (
            // The rows have no name of their own while the user types it.
            <div key={index} className="flex items-end gap-2">
              <div className="grid min-w-0 flex-1 gap-2 sm:grid-cols-2">
                <TextField
                  label={formatMsg("connectors.engine_mcp.value_name", { number })}
                  className="font-mono"
                  value={value.name}
                  onChange={(event) => changeValue(index, { name: event.target.value })}
                  error={valueError(index, "name", "duplicate")}
                />
                <TextField
                  label={formatMsg("connectors.engine_mcp.value", { number })}
                  type={value.secret ? "password" : "text"}
                  autoComplete={value.secret ? "new-password" : "off"}
                  placeholder={kept ? msg("connectors.engine_mcp.value_saved") : undefined}
                  className="font-mono"
                  value={value.value}
                  onChange={(event) => changeValue(index, { value: event.target.value })}
                  error={valueError(index, "value")}
                />
              </div>
              <Switch
                checked={value.secret}
                // A saved secret never becomes readable again.
                disabled={kept}
                onCheckedChange={(secret) => changeValue(index, { secret })}
                aria-label={formatMsg("connectors.engine_mcp.value_secret", { number })}
                className="mb-2"
              />
              <RowAction
                label={formatMsg("connectors.engine_mcp.value_remove", { number })}
                onClick={() => change({ values: values.filter((_, i) => i !== index) })}
              >
                <Trash className="size-4" />
              </RowAction>
            </div>
          );
        })}
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className={cn(TOUCH_FIELD_SM, "w-fit")}
          onClick={() => change({ values: [...values, { name: "", value: "", secret: false }] })}
        >
          <Plus className="size-4" aria-hidden="true" />
          {isCommand
            ? msg("connectors.engine_mcp.add_variable")
            : msg("connectors.engine_mcp.add_header")}
        </Button>
      </div>
      {isCommand && start.start && (
        <div className="flex items-center justify-between gap-3 border-t border-border/50 pt-2">
          <div className="flex flex-col gap-0.5">
            <span className="text-xs font-medium">{msg("connectors.engine_mcp.start")}</span>
            <span className="text-xs text-muted-foreground">
              {msg("connectors.engine_mcp.start_hint")}
            </span>
          </div>
          <Switch
            checked={withChat}
            disabled={start.start.locked}
            onCheckedChange={setWithChat}
            aria-label={msg("connectors.engine_mcp.start")}
          />
        </div>
      )}
      {!isCommand && (
        <div className="flex flex-col gap-2 border-t border-border/50 pt-2">
          <p className="text-xs font-medium">{msg("connectors.engine_mcp.client")}</p>
          <Segmented
            size="sm"
            label={msg("connectors.engine_mcp.client")}
            value={client ? "own" : "auto"}
            onChange={(kind) =>
              change({ client: kind === "own" ? (start.setup.client ?? NO_CLIENT) : null })
            }
            options={[
              { value: "auto", label: msg("connectors.engine_mcp.client.auto") },
              { value: "own", label: msg("connectors.engine_mcp.client.own") },
            ]}
          />
          {client && (
            <>
              <TextField
                label={msg("connectors.engine_mcp.client_id")}
                value={client.id}
                onChange={(event) => change({ client: { ...client, id: event.target.value } })}
                error={errorOf("clientId")}
              />
              <TextField
                label={msg("connectors.engine_mcp.client_secret")}
                type="password"
                autoComplete="new-password"
                placeholder={
                  client.secretSaved ? msg("connectors.engine_mcp.value_saved") : undefined
                }
                value={client.secret}
                onChange={(event) => change({ client: { ...client, secret: event.target.value } })}
                error={errorOf("clientSecret")}
              />
              <TextField
                label={msg("connectors.engine_mcp.issuer")}
                value={client.issuer}
                onChange={(event) => change({ client: { ...client, issuer: event.target.value } })}
                error={errorOf("issuer")}
              />
              <TextField
                label={msg("connectors.engine_mcp.token_address")}
                value={client.tokenAddress}
                onChange={(event) =>
                  change({ client: { ...client, tokenAddress: event.target.value } })
                }
                error={errorOf("tokenEndpoint")}
              />
            </>
          )}
        </div>
      )}
      {reason && !problemText(reason) && (
        <p role="alert" className="text-xs text-destructive">
          {msg("connectors.engine_mcp.save_failed")}
        </p>
      )}
      <KeyFormActions
        submitLabel={
          start.isNew ? msg("connectors.engine_mcp.add_new") : msg("connectors.engine_mcp.save")
        }
        submitIcon={
          start.isNew ? (
            <Plus className="size-4" aria-hidden="true" />
          ) : (
            <Check className="size-4" aria-hidden="true" />
          )
        }
        busy={busy}
        busyName="mcp-connect"
        disabled={busy || !name.trim()}
        onSubmit={() => void save()}
        onCancel={onCancel}
      />
    </div>
  );
}
