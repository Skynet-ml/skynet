"use client";

import * as React from "react";

import { EngineError, engineCall } from "@/features/local-engine";
import { isReference, SecretPlace } from "@/features/local-engine/secret-place";
import type {
  SecretReference,
  TextGeneratorInfo,
  TextGeneratorInput,
} from "@/features/local-engine/types";
import { serviceOf, TEXT_SERVICES, type TextService } from "@/features/local-runtime";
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

const SERVICES = Object.keys(TEXT_SERVICES) as TextService[];
const NAME_MAX = 64;
const KEY_MAX = 4096;

/** The engine's rule for an address: plain http or https, with no sign-in, query or fragment in it. */
function isAddress(text: string): boolean {
  if (!URL.canParse(text)) return false;
  const url = new URL(text);
  return /^https?:$/.test(url.protocol) && !url.username && !url.password && !url.search && !url.hash;
}

/** Adds a model API of the user, or changes one. The engine asks it for its models before it saves. */
export function GeneratorDialog({
  generator,
  onClose,
  onSaved,
}: {
  /** Null: a new one. */
  generator: TextGeneratorInfo | null;
  onClose: () => void;
  onSaved: (all: readonly TextGeneratorInfo[]) => void;
}) {
  const id = React.useId();
  const [service, setService] = React.useState<TextService>(generator ? serviceOf(generator) : "openai");
  const [name, setName] = React.useState(generator?.name ?? "");
  const [url, setUrl] = React.useState(generator?.url ?? "");
  const [key, setKey] = React.useState("");
  const [place, setPlace] = React.useState<SecretReference | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const wait = useWait({ key: "text-generator-save", active: busy, failed: !!error });
  const custom = service === "custom";
  const newAddress = !!generator?.hasKey && custom && url.trim() !== generator.url && !key && !place;

  const submit = async () => {
    if (busy || (place && !isReference(place))) return;
    const address = custom ? url.trim() : TEXT_SERVICES[service].url;
    if (!isAddress(address)) return setError(msg("text_generators.url_invalid"));
    if (!custom && !place && !key.trim() && !generator?.hasKey) return setError(msg("text_generators.key_missing"));
    const input: TextGeneratorInput = {
      ...(generator && { id: generator.id }),
      name: name.trim(),
      kind: generator?.kind ?? TEXT_SERVICES[service].kind,
      url: address,
      ...((place ?? key.trim()) && { key: place ?? key.trim() }),
    };
    setBusy(true);
    setError(null);
    try {
      onSaved(await engineCall<readonly TextGeneratorInfo[]>("textGeneration", "saveGenerator", input));
      onClose();
    } catch (failure) {
      const code = failure instanceof EngineError ? failure.code : "";
      setError(msg(code === "refused" ? "text_generators.refused" : "settings.upkeep.save_failed"));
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
          title={msg(generator ? "text_generators.edit" : "text_generators.add")}
          description={msg("text_generators.dialog_description")}
        />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          {!generator && (
            <Segmented<TextService>
              value={service}
              onChange={(next) => {
                setService(next);
                setError(null);
              }}
              label={msg("text_generators.service")}
              options={SERVICES.map((value) => ({
                value,
                label: TEXT_SERVICES[value].name ?? msg("text_generators.other"),
                disabled: busy,
              }))}
            />
          )}
          {custom && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-url`} className="text-xs">
                {msg("settings.keys.field.endpoint")}
              </Label>
              <Input
                {...field}
                id={`${id}-url`}
                dir="ltr"
                value={url}
                placeholder="http://localhost:11434/v1"
                className={TOUCH_FIELD_SM}
                onChange={(event) => {
                  setUrl(event.target.value);
                  setError(null);
                }}
              />
            </div>
          )}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-key`} className="text-xs">
              {msg("settings.keys.field.key")}
            </Label>
            <SecretPlace
              value={place}
              onChange={(next) => {
                setPlace(next);
                setError(null);
              }}
              disabled={busy}
            >
              <Input
                {...field}
                id={`${id}-key`}
                type="password"
                autoComplete="new-password"
                dir="ltr"
                maxLength={KEY_MAX}
                value={key}
                placeholder={
                  generator?.hasKey && !newAddress
                    ? msg("text_generators.key_saved")
                    : custom
                      ? msg("settings.keys.key_optional_placeholder")
                      : undefined
                }
                className={cn(TOUCH_FIELD_SM, "font-mono")}
                onChange={(event) => {
                  setKey(event.target.value);
                  setError(null);
                }}
              />
            </SecretPlace>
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
          <WaitProgress wait={wait} label={msg("text_generators.checking")} className="max-w-none" />
          <KeyFormActions
            submitLabel={msg(generator ? "project_actions.save" : "connectors.local_mcp.add_button")}
            submitIcon={
              generator ? (
                <CheckCircle className="size-4" aria-hidden="true" />
              ) : (
                <Plus className="size-4" aria-hidden="true" />
              )
            }
            busy={busy}
            busyName="text-generator-save"
            disabled={busy || (custom && !url.trim()) || (place !== null && !isReference(place))}
            onSubmit={() => void submit()}
            onCancel={() => !busy && onClose()}
          />
        </form>
      </DialogContent>
    </Dialog>
  );
}
