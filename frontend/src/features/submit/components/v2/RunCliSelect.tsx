"use client";

import * as React from "react";

import { CLI_MODEL_DEFAULT, cliModelOptions, ProviderSignIn } from "@/features/local-runtime";
import { runCliId } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { modelLogoSlug } from "@/shared/lib/model-provider";
import { cn } from "@/shared/lib/utils";
import { Cpu } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { TOUCH_FIELD } from "@/shared/ui/touch";

import type { RunClis } from "../../hooks/use-run-clis";
import type { RunCliRow } from "../../lib/run-cli";

// The item text fills its row, so the state of a CLI sits at the end.
const FILL = "[&>span:first-child]:min-w-0 [&>span:first-child]:flex-1";

const ready = (row: RunCliRow) => row.available && row.signed_in !== false;

/** One line of a run setup menu: a logo, a name and an optional state. */
function OptionLine({
  icon,
  name,
  state,
}: {
  icon: React.ReactNode;
  name: string;
  state?: string | null;
}) {
  return (
    <span className="flex w-full min-w-0 items-center gap-2">
      {icon}
      <span className="min-w-0 flex-1 truncate text-start rtl:text-right" dir="auto">
        {name}
      </span>
      {state && <span className="shrink-0 text-xs font-normal text-muted-foreground">{state}</span>}
    </span>
  );
}

export interface FixedOption {
  value: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
}

function FixedItem({ option }: { option: FixedOption }) {
  const Icon = option.icon;
  return (
    <SelectItem value={option.value} className={FILL}>
      <OptionLine
        icon={<Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
        name={option.label}
      />
    </SelectItem>
  );
}

/**
 * The menu of the CLIs on this Mac. A CLI that is not signed in, or not
 * installed, opens the sign-in of Add provider, and the pick applies when it
 * is ready. A saved CLI that cannot run stays picked, with a line that says why.
 */
export function RunCliSelect({
  id,
  value,
  clis,
  before,
  after = [],
  onPick,
}: {
  id: string;
  /** A CLI id, or the value of a fixed option. */
  value: string;
  clis: RunClis;
  before: readonly FixedOption[];
  after?: readonly FixedOption[];
  onPick: (value: string) => void;
}) {
  const [signIn, setSignIn] = React.useState<RunCliRow | null>(null);
  const fixed = [...before, ...after].some((option) => option.value === value);
  const picked = fixed ? value : runCliId(value);
  const row = clis.rows.find((each) => each.id === picked);
  const listed = clis.status === "ready";

  let problem: string | null = null;
  if (!fixed && listed) {
    if (!row) problem = msg("submit.v2.run_cli.unknown", { cli: picked });
    else if (!row.available) problem = msg("submit.v2.run_cli.not_installed", { cli: row.label });
    else if (row.signed_in === false)
      problem = msg("submit.v2.run_cli.signed_out", { cli: row.label });
  }

  return (
    <>
      <Select
        value={picked}
        onValueChange={(next) => {
          const target = clis.rows.find((each) => each.id === next);
          if (target && !ready(target)) setSignIn(target);
          else onPick(next);
        }}
      >
        <SelectTrigger id={id} className={cn("w-full", TOUCH_FIELD, FILL)}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {before.map((option) => (
            <FixedItem key={option.value} option={option} />
          ))}
          {clis.rows.map((each) => (
            <SelectItem key={each.id} value={each.id} className={FILL}>
              <OptionLine
                icon={<ProviderLogo slug={each.id} size={16} />}
                name={each.label}
                state={
                  !each.available
                    ? msg("local_providers.state.install")
                    : each.signed_in !== false
                      ? null
                      : msg("local_providers.wizard.step.sign_in")
                }
              />
            </SelectItem>
          ))}
          {!fixed && !row && (
            <SelectItem value={picked} className={FILL}>
              <OptionLine icon={<ProviderLogo slug={picked} size={16} />} name={picked} />
            </SelectItem>
          )}
          {after.map((option) => (
            <FixedItem key={option.value} option={option} />
          ))}
        </SelectContent>
      </Select>
      {clis.status === "error" && (
        <InlineErrorRow
          message={msg("submit.v2.run_cli.list_failed")}
          action={
            <Button type="button" variant="outline" size="sm" onClick={clis.reload}>
              {msg("local_providers.retry")}
            </Button>
          }
        />
      )}
      {problem && (
        <InlineErrorRow
          message={problem}
          action={
            row && (
              <Button type="button" variant="outline" size="sm" onClick={() => setSignIn(row)}>
                {msg(
                  row.available
                    ? "local_providers.wizard.step.sign_in"
                    : "submit.v2.run_cli.install",
                )}
              </Button>
            )
          }
        />
      )}
      {signIn && (
        <Dialog open onOpenChange={(open) => !open && setSignIn(null)}>
          <DialogContent className="sm:max-w-[min(36rem,92vw)]" aria-describedby={undefined}>
            <DialogHeader>
              <DialogTitle className="sr-only">{signIn.label}</DialogTitle>
            </DialogHeader>
            <ProviderSignIn
              id={signIn.id}
              autoStart
              onReady={() => {
                // The same CLI again only repairs its sign-in.
                if (signIn.id !== picked) onPick(signIn.id);
                setSignIn(null);
              }}
            />
          </DialogContent>
        </Dialog>
      )}
    </>
  );
}

/** The menu of one CLI's own models. A saved model that it no longer lists stays. */
export function RunCliModelSelect({
  id,
  models,
  value,
  onPick,
}: {
  id: string;
  models: RunCliRow["models"];
  value: string | null | undefined;
  onPick: (model: string | null) => void;
}) {
  return (
    <Select
      value={value ?? CLI_MODEL_DEFAULT}
      onValueChange={(next) => onPick(next === CLI_MODEL_DEFAULT ? null : next)}
    >
      <SelectTrigger id={id} className={cn("w-full", TOUCH_FIELD, FILL)}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <FixedItem
          option={{
            value: CLI_MODEL_DEFAULT,
            label: msg("subscription.proposer.model_default"),
            icon: Cpu,
          }}
        />
        {cliModelOptions(models, value).map((model) => (
          <SelectItem key={model.id} value={model.id} className={FILL}>
            <OptionLine
              icon={<ProviderLogo slug={modelLogoSlug(model.id)} size={16} />}
              name={model.label}
            />
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
