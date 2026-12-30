"use client";

import { useId, useState } from "react";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Code } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { readSource } from "../read-source";
import type { CustomFrontendRowProps } from "../types";


/** The field for a new source. It asks for trust, because the page takes the place of the app. */
function SourceForm({ onUse }: Pick<CustomFrontendRowProps, "onUse">) {
  const id = useId();
  const [written, setWritten] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [asking, setAsking] = useState(false);
  const read = readSource(written);
  return (
    <>
      <form
        noValidate
        className="flex flex-col gap-1.5"
        onSubmit={(event) => {
          event.preventDefault();
          setInvalid(!read);
          setAsking(Boolean(read));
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
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg("custom_frontends.trust_title")}
        description={msg("custom_frontends.trust_text_isolated")}
        confirmLabel={msg("custom_frontends.trust")}
        cancelLabel={msg("custom_frontends.cancel")}
        onConfirm={() => {
          setAsking(false);
          if (read) onUse(read.source);
        }}
      >
        <code
          dir="ltr"
          className="block [overflow-wrap:anywhere] bg-muted px-3 py-2 text-start text-xs"
        >
          {read?.source}
        </code>
        {read?.plainHttp && <InlineErrorRow message={msg("custom_frontends.plain_http")} />}
      </ConfirmDialog>
    </>
  );
}

/** The Developer part of the Mods tab: the app shows an interface that the user builds. */
export function CustomFrontendRow(props: CustomFrontendRowProps) {
  const { source, unavailable, checking, onUse, onRestore, onRetry } = props;
  return (
    <section className="flex flex-col gap-2.5">
      <SettingsHeading icon={Code}>{msg("custom_frontends.title")}</SettingsHeading>
      <div className="flex flex-col gap-0.5">
        <p className="text-sm font-medium">{msg("custom_frontends.label")}</p>
        <p className="text-xs text-pretty text-muted-foreground">{msg("custom_frontends.description")}</p>
      </div>
      {source === null ? (
        <SourceForm onUse={onUse} />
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
