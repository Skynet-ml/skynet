"use client";

import * as React from "react";

import { EngineError, engineCall } from "@/features/local-engine";
import type { UsageSource, UsageSourceInput, UsageSourceKind } from "@/features/local-engine/types";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { CheckCircle, Plus } from "@/shared/ui/icons";
import { KeyFormActions } from "@/shared/ui/key-form-actions";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Segmented } from "@/shared/ui/segmented";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { WaitProgress } from "@/shared/ui/wait-progress";

const NAME_MAX = 64;
const URL_MAX = 2048;
const KEY_MAX = 4096;

/** Adds an address with limits, or changes one. The engine reads it one time after it saves. */
export function UsageSourceDialog({
  source,
  onClose,
  onSaved,
}: {
  /** Null: a new one. */
  source: UsageSource | null;
  onClose: () => void;
  onSaved: (all: readonly UsageSource[]) => void;
}) {
  const id = React.useId();
  const [kind, setKind] = React.useState<UsageSourceKind>(source?.kind ?? "http");
  const [name, setName] = React.useState(source?.label ?? "");
  const [url, setUrl] = React.useState(source?.url ?? "");
  const [key, setKey] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const wait = useWait({ key: "usage-source-save", active: busy, failed: !!error });
  const newAddress = !!source?.hasKey && url.trim() !== source.url && !key;

  const submit = async () => {
    if (busy) return;
    const address = url.trim();
    if (!URL.canParse(address) || !/^https?:$/.test(new URL(address).protocol))
      return setError(msg("text_generators.url_invalid"));
    if (kind === "cliproxy" && !key.trim() && (!source?.hasKey || newAddress))
      return setError(msg("text_generators.key_missing"));
    const input: UsageSourceInput = {
      ...(source && { id: source.id }),
      name: name.trim(),
      kind,
      url: address,
      ...(key.trim() && { key: key.trim() }),
    };
    setBusy(true);
    setError(null);
    try {
      onSaved(await engineCall<readonly UsageSource[]>("usageSources", "save", input));
      onClose();
    } catch (failure) {
      const code = failure instanceof EngineError ? failure.code : "";
      setError(msg(code === "invalid" ? "localUsage.sources.saveFailed" : "settings.upkeep.save_failed"));
      setBusy(false);
    }
  };
  const field = {
    disabled: busy,
    autoComplete: "off",
    spellCheck: false,
    "aria-describedby": error ? `${id}-error` : undefined,
  } as const;

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogTitleRow
          title={msg(source ? "localUsage.sources.edit" : "localUsage.sources.add")}
          description={msg("localUsage.sources.dialog")}
        />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <Segmented<UsageSourceKind>
              value={kind}
              onChange={(next) => {
                setKind(next);
                setError(null);
              }}
              label={msg("localUsage.sources.kind")}
              options={[
                { value: "http", label: msg("localUsage.sources.kind.http"), disabled: busy },
                { value: "cliproxy", label: msg("localUsage.sources.kind.cliproxy"), disabled: busy },
              ]}
            />
            <p className="text-xs text-muted-foreground">
              {msg(
                kind === "http"
                  ? "localUsage.sources.kind.httpHint"
                  : "localUsage.sources.kind.cliproxyHint",
              )}
            </p>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-url`} className="text-xs">
              {msg("settings.keys.field.endpoint")}
            </Label>
            <Input
              {...field}
              id={`${id}-url`}
              dir="ltr"
              maxLength={URL_MAX}
              value={url}
              className={TOUCH_FIELD_SM}
              onChange={(event) => {
                setUrl(event.target.value);
                setError(null);
              }}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-key`} className="text-xs">
              {msg(kind === "http" ? "settings.keys.field.key" : "localUsage.sources.managementKey")}
            </Label>
            <Input
              {...field}
              id={`${id}-key`}
              type="password"
              autoComplete="new-password"
              dir="ltr"
              maxLength={KEY_MAX}
              value={key}
              placeholder={
                source?.hasKey && !newAddress
                  ? msg("text_generators.key_saved")
                  : kind === "http"
                    ? msg("localUsage.sources.keyOptional")
                    : undefined
              }
              className={cn(TOUCH_FIELD_SM, "font-mono")}
              onChange={(event) => {
                setKey(event.target.value);
                setError(null);
              }}
            />
            {newAddress && (
              <p className="text-xs text-muted-foreground">{msg("text_generators.key_new_address")}</p>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-name`} className="text-xs">
              {msg("text_generators.name")}
            </Label>
            <Input
              {...field}
              id={`${id}-name`}
              dir="auto"
              maxLength={NAME_MAX}
              value={name}
              className={TOUCH_FIELD_SM}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          {error && (
            <p id={`${id}-error`} role="alert" className="text-xs text-destructive">
              {error}
            </p>
          )}
          <WaitProgress wait={wait} label={msg("localUsage.sources.checking")} className="max-w-none" />
          <KeyFormActions
            submitLabel={msg(source ? "project_actions.save" : "connectors.local_mcp.add_button")}
            submitIcon={
              source ? (
                <CheckCircle className="size-4" aria-hidden="true" />
              ) : (
                <Plus className="size-4" aria-hidden="true" />
              )
            }
            busy={busy}
            busyName="usage-source-save"
            disabled={busy || !url.trim()}
            onSubmit={() => void submit()}
            onCancel={() => !busy && onClose()}
          />
        </form>
      </DialogContent>
    </Dialog>
  );
}
