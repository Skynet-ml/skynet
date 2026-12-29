"use client";

/* One menu for a CLI and its account: the first step picks the CLI, the second step picks the account. */

import * as React from "react";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CaretDown, CaretLeft, CaretRight, Check } from "@/shared/ui/icons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { StatusPill } from "@/shared/ui/status-badge";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import type { CliPickerOption } from "./CliPicker";

export interface CliAccountPickerOption extends CliPickerOption {
  /** The accounts to choose from; with fewer than two, the CLI is the full choice. */
  accounts?: ReadonlyArray<{
    id: string;
    name: string;
    /** The name on the closed menu, when it is shorter than `name`. */
    short?: string;
    plan?: string | null;
  }>;
}

const NAME = "min-w-0 flex-1 truncate text-start rtl:text-right";
const CARET = "size-4 shrink-0 text-muted-foreground rtl:-scale-x-100";

export function CliAccountPicker({
  value,
  account,
  options,
  onChange,
}: {
  value: string;
  account: string;
  options: readonly CliAccountPickerOption[];
  onChange: (id: string, account?: string) => void;
}) {
  const [open, setOpen] = React.useState(false);
  // The CLI whose accounts show; null for the list of CLIs.
  const [step, setStep] = React.useState<string | null>(null);
  // The CLI that the user came back from, which takes the focus again.
  const [left, setLeft] = React.useState<string | null>(null);
  const accountsOf = (option?: CliAccountPickerOption) =>
    option?.accounts && option.accounts.length > 1 ? option.accounts : [];
  const shown = options.find((option) => option.id === value);
  const shownAccount = accountsOf(shown).find((each) => each.id === account);
  const parent = options.find((option) => option.id === step);
  const accounts = accountsOf(parent);
  const focused = accounts.find((each) => step === value && each.id === account) ?? accounts[0];
  const focusRow = React.useRef<HTMLDivElement>(null);
  // Once per step. Radix attaches a row's ref again on each render, so a focus in a ref callback
  // takes the highlight back from the row under the pointer.
  React.useLayoutEffect(() => focusRow.current?.focus(), [step]);

  return (
    <DropdownMenu
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) {
          setStep(null);
          setLeft(null);
        }
      }}
    >
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={[
            msg("localUsage.cliToggle"),
            shown?.name,
            shownAccount?.short ?? shownAccount?.name,
          ]
            .filter(Boolean)
            .join(", ")}
          className={cn(
            TOUCH_FIELD_SM,
            "flex w-full min-w-0 cursor-pointer select-none items-center gap-2 rounded-xl border border-input/90 bg-background/75 px-3 text-sm outline-none transition-[background-color,border-color,box-shadow] duration-120 hover:border-foreground/40 hover:bg-foreground/8 focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 data-[state=open]:border-foreground/40 data-[state=open]:bg-foreground/8 motion-reduce:transition-none",
          )}
        >
          {shown?.logo}
          <span className="flex min-w-0 flex-1 items-center gap-1.5">
            <bdi className="truncate">{shown?.name}</bdi>
            {shownAccount && (
              <>
                <span aria-hidden className="text-muted-foreground">
                  ·
                </span>
                <bdi className="truncate text-muted-foreground">
                  {shownAccount.short ?? shownAccount.name}
                </bdi>
              </>
            )}
          </span>
          {shown?.state && <StatusPill tone={shown.state.tone}>{shown.state.text}</StatusPill>}
          <CaretDown className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className="max-h-[min(var(--radix-dropdown-menu-content-available-height),24rem)] w-(--radix-dropdown-menu-trigger-width) overflow-y-auto"
      >
        {parent && accounts.length > 0 ? (
          <React.Fragment key={parent.id}>
            <DropdownMenuItem
              aria-label={`${msg("local_providers.wizard.back")}: ${parent.name}`}
              onSelect={(event) => {
                event.preventDefault();
                setLeft(parent.id);
                setStep(null);
              }}
            >
              <CaretLeft className={CARET} aria-hidden />
              {parent.logo}
              <bdi className={cn(NAME, "font-medium")}>{parent.name}</bdi>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            {accounts.map((each) => (
              <DropdownMenuItem
                key={each.id}
                ref={each === focused ? focusRow : undefined}
                aria-current={(parent.id === value && each.id === account) || undefined}
                onSelect={() => onChange(parent.id, each.id)}
              >
                <span className="flex min-w-0 flex-1 flex-col">
                  <bdi className={cn(NAME, "flex-none")}>{each.name}</bdi>
                  {each.plan && (
                    <bdi className={cn(NAME, "flex-none text-xs text-muted-foreground")}>
                      {each.plan}
                    </bdi>
                  )}
                </span>
                {parent.id === value && each.id === account && (
                  <Check className="size-4 shrink-0" aria-hidden />
                )}
              </DropdownMenuItem>
            ))}
          </React.Fragment>
        ) : (
          options.map((option) => {
            const more = accountsOf(option).length > 0;
            return (
              <DropdownMenuItem
                key={option.id}
                ref={option.id === left ? focusRow : undefined}
                aria-current={option.id === value || undefined}
                onSelect={(event) => {
                  if (!more) {
                    onChange(option.id);
                    return;
                  }
                  event.preventDefault();
                  setStep(option.id);
                }}
              >
                {option.logo}
                <span className={NAME} dir="auto">
                  {option.name}
                </span>
                {option.state && (
                  <StatusPill tone={option.state.tone}>{option.state.text}</StatusPill>
                )}
                {option.id === value && <Check className="size-4 shrink-0" aria-hidden />}
                {more && <CaretRight className={CARET} aria-hidden />}
              </DropdownMenuItem>
            );
          })
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
