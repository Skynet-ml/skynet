"use client";

import { useId, useState } from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Code } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { PathPickerButton } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { readSource } from "../read-source";
import type { CustomFrontendRowProps } from "../types";


/** The field for a new source. It asks for trust, because the page takes the place of the app. */
function SourceForm({ recent = [], onUse }: Pick<CustomFrontendRowProps, "recent" | "onUse">) {
  const id = useId();
  const [written, setWritten] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [asking, setAsking] = useState(false);
  const [asked, setAsked] = useState<ReturnType<typeof readSource>>(null);
  const recentId = useId();
  const ask = (source: string) => {
    const read = readSource(source);
    setInvalid(!read);
    setAsked(read);
    setAsking(Boolean(read));
  };
  return (
    <>
      <form
        noValidate
        className="flex flex-col gap-1.5"
        onSubmit={(event) => {
          event.preventDefault();
          ask(written);
        }}
      >
        <label htmlFor={id} className="text-xs text-muted-foreground">
          {msg("custom_frontends.field")}
        </label>
        <div className="flex items-center gap-2">
          <Input
            id={id}
            dir="ltr"
            className="min-w-0 flex-1 text-start"
            autoComplete="off"
            spellCheck={false}
            value={written}
            aria-invalid={invalid}
            aria-describedby={invalid ? `${id}-error` : undefined}
            onChange={(event) => {
              setWritten(event.target.value);
              setInvalid(false);
            }}
          />
          <PathPickerButton
            kind="folder"
            reader="computer"
            onPick={(folder) => {
              setWritten(folder);
              setInvalid(false);
            }}
          />
          <Button type="submit" variant="outline" disabled={!written.trim()}>
            {msg("custom_frontends.use")}
          </Button>
        </div>
        {invalid && (
          <p id={`${id}-error`} role="alert" className="text-xs text-[var(--danger)]">
            {msg("custom_frontends.invalid")}
          </p>
        )}
      </form>
      {recent.length > 0 && (
        <div className="flex flex-col gap-1.5">
          <p id={recentId} className="text-xs text-muted-foreground">
            {msg("custom_frontends.recent")}
          </p>
          <ul
            aria-labelledby={recentId}
            className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50"
          >
            {recent.map((source) => (
              <li key={source} className="flex items-center justify-between gap-3 px-3 py-2">
                <code dir="ltr" className="min-w-0 truncate text-start text-xs" title={source}>
                  {source}
                </code>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  className="shrink-0"
                  aria-label={formatMsg("custom_frontends.use_source", { source })}
                  onClick={() => ask(source)}
                >
                  {msg("custom_frontends.use")}
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg("custom_frontends.trust_title")}
        description={msg("custom_frontends.trust_text_access")}
        confirmLabel={msg("custom_frontends.trust")}
        cancelLabel={msg("custom_frontends.cancel")}
        onConfirm={() => {
          setAsking(false);
          if (asked) onUse(asked.source);
        }}
      >
        <code
          dir="ltr"
          className="block [overflow-wrap:anywhere] bg-muted px-3 py-2 text-start text-xs"
        >
          {asked?.source}
        </code>
        {asked?.plainHttp && <InlineErrorRow message={msg("custom_frontends.plain_http")} />}
      </ConfirmDialog>
    </>
  );
}

/** The Developer part of the Mods tab: the app shows an interface that the user builds. */
export function CustomFrontendRow(props: CustomFrontendRowProps) {
  const { source, unavailable, recent, checking, onUse, onRestore, onRetry } = props;
  return (
    <section className="flex flex-col gap-2.5">
      <SettingsHeading icon={Code}>{msg("custom_frontends.title")}</SettingsHeading>
      <div className="flex flex-col gap-0.5">
        <p className="text-sm font-medium">{msg("custom_frontends.label")}</p>
        <p className="text-xs text-pretty text-muted-foreground">{msg("custom_frontends.description")}</p>
        <p className="text-xs text-pretty text-muted-foreground">{msg("t3_connect.frontends")}</p>
      </div>
      {source === null ? (
        <SourceForm recent={recent} onUse={onUse} />
      ) : (
        <div className="flex flex-col gap-2.5">
          {unavailable && (
            <InlineErrorRow
              className="items-center"
              message={msg("custom_frontends.unavailable")}
              action={
                <RetryIconButton label={msg("custom_frontends.retry")} loading={checking} onClick={onRetry} />
              }
            />
          )}
          <div className="flex flex-col items-start justify-between gap-3 sm:flex-row sm:items-center">
            <div className="min-w-0">
              {!unavailable && <p className="text-xs text-muted-foreground">{msg("custom_frontends.active")}</p>}
              <code dir="ltr" className="block [overflow-wrap:anywhere] text-start text-sm">
                {source}
              </code>
            </div>
            <Button size="sm" variant="outline" className="shrink-0" onClick={onRestore}>
              {msg("custom_frontends.restore")}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
