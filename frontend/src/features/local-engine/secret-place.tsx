"use client";

import * as React from "react";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/primitives/select";
import { Segmented } from "@/shared/ui/segmented";
import { BusyLabel } from "@/shared/ui/spinner";

import { engineCall } from "./lib/client";
import { useEngineRead } from "./lib/use-engine-read";
import type { SecretReference, SecretSourcesApi } from "./types";

type Sources = Awaited<ReturnType<SecretSourcesApi["list"]>>;

const readSources = () => engineCall<Sources>("secretSources", "list");

/** If the reference is complete. The adapter checks the same shape. */
export function isReference(place: SecretReference | null): place is SecretReference {
  return place !== null && place.provider !== "" && /^op:\/\/[^\r\n]{1,1019}$/.test(place.reference);
}

/** The place of a secret in one source, and a test that reads it one time. The value never comes to the page. */
export function ReferenceInput({
  value,
  onChange,
  disabled = false,
}: {
  value: SecretReference;
  onChange: (value: SecretReference) => void;
  disabled?: boolean;
}) {
  const id = React.useId();
  const mayTest = usePairedMay("POST /local/engine/v1/secretSources/check");
  const place = `${value.provider} ${value.reference}`;
  const [test, setTest] = React.useState<{
    place: string;
    /** Null: the answer did not come yet. */
    result: { works: boolean; text: string } | null;
  } | null>(null);
  // An answer for another place than the one on screen says nothing.
  const now = test?.place === place ? test : null;
  const busy = now !== null && now.result === null;
  const check = async () => {
    setTest({ place, result: null });
    let result;
    try {
      const { problem } = await engineCall<{ problem: string | null }>("secretSources", "check", value);
      result = { works: problem === null, text: problem ?? msg("secret_sources.test_works") };
    } catch {
      result = { works: false, text: msg("secret_sources.test_failed") };
    }
    setTest((latest) => (latest?.place === place ? { place, result } : latest));
  };
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center gap-2">
        <Input
          dir="ltr"
          autoComplete="off"
          spellCheck={false}
          maxLength={1024}
          placeholder="op://vault/item/field"
          aria-label={msg("secret_sources.reference")}
          aria-describedby={now?.result ? `${id}-result` : undefined}
          value={value.reference}
          disabled={disabled}
          onChange={(event) => onChange({ ...value, reference: event.target.value.trim() })}
          className="min-w-0 flex-1 font-mono"
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled || !mayTest || busy || !isReference(value)}
          onClick={() => void check()}
        >
          <BusyLabel busy={busy} name="secret-reference-test">
            {msg("secret_sources.test")}
          </BusyLabel>
        </Button>
      </div>
      {now?.result && (
        <p
          id={`${id}-result`}
          role={now.result.works ? "status" : "alert"}
          className={
            now.result.works
              ? "text-xs text-muted-foreground"
              : "text-xs break-words text-destructive"
          }
        >
          <bdi>{now.result.text}</bdi>
        </p>
      )}
    </div>
  );
}

/**
 * A secret that the user types, or its place in a secret source. Without a source it is only `children`.
 *
 * `value` is null while the user types the secret; else the place, which can still be incomplete.
 */
export function SecretPlace({
  value,
  onChange,
  disabled,
  children,
}: {
  value: SecretReference | null;
  onChange: (value: SecretReference | null) => void;
  disabled?: boolean;
  /** The normal input for the secret. */
  children: React.ReactNode;
}) {
  const { data } = useEngineRead(readSources);
  const sources = (data?.sources ?? []).filter(({ account }) => account !== null);
  const [first] = sources;
  if (!first && !value) return children;
  return (
    <div className="flex flex-col gap-2">
      <Segmented<"typed" | "source">
        size="sm"
        value={value ? "source" : "typed"}
        onChange={(next) =>
          onChange(next === "source" && first ? { provider: first.id, reference: "" } : null)
        }
        label={msg("secret_sources.place")}
        options={[
          { value: "typed", label: msg("secret_sources.typed"), disabled },
          { value: "source", label: msg("secret_sources.from_source"), disabled },
        ]}
      />
      {!value ? (
        children
      ) : (
        <>
          {(sources.length > 1 || !sources.some(({ id }) => id === value.provider)) && (
            <Select
              value={value.provider}
              disabled={disabled}
              onValueChange={(provider) => onChange({ ...value, provider })}
            >
              <SelectTrigger className="w-full" aria-label={msg("secret_sources.source")}>
                <SelectValue placeholder={msg("secret_sources.source")} />
              </SelectTrigger>
              <SelectContent>
                {sources.map(({ id, name }) => (
                  <SelectItem key={id} value={id}>
                    <bdi>{name}</bdi>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
          <ReferenceInput value={value} onChange={onChange} disabled={disabled} />
        </>
      )}
    </div>
  );
}
