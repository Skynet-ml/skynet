"use client";

import { useEffect, useRef, useState, type ComponentType, type CSSProperties } from "react";

import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { HelpTip } from "@/shared/ui/help-tip";
import {
  ClockCounterClockwise,
  Hourglass,
  Info,
  Lock,
  Minus,
  Plus,
  Wallet,
  XCircle,
} from "@/shared/ui/icons";
import { formatBudgetUsd, formatCentsUsd, type TokenSourceMode } from "@/features/billing";
import { getSetupBilling } from "@/shared/lib/api";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { FOCUS_RING_INSET } from "@/shared/lib/focus-ring";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { centsToBudgetText, parseBudgetInput } from "@/shared/lib/budget-input";
import { budgetShortfall } from "../lib/budget-limit";
import { startingLimitCents } from "../lib/run-floor";
import type { ExecutionBudget } from "@/shared/types/execution-budget";
import type { WizardV2Context } from "../lib/wizard-v2";
import { useExecutionBudget } from "../hooks/use-execution-budget";
import { Segmented } from "@/shared/ui/segmented";
import { StepCard } from "./blackbox/shared";
import { useFieldRefusal } from "./v2/field-refusal";

/**
 * The one budget surface of both wizards: a spending limit that covers the
 * optimization. By default setup checks bill the account balance, not the
 * limit (SKY-925); an account that turns off wallet setup billing counts them
 * in the limit. The ledger shows the spend the limit counts. A run has no
 * upfront cost estimate; it spends up to the limit and stops at the budget
 * with its best version. The card names the least the limit can be (what the
 * run's boxes hold before the first model call, plus spare for its first
 * calls), and once the budget exists, the server's ledger for it.
 *
 * The limit can also be switched off: the run then draws on the account
 * balance until it finishes, and stops in place if that balance runs out. Each
 * mode explains itself in the tooltip of its option; under "No limit" the card
 * is its header alone, as the floor and the ledger describe a limit.
 *
 * A This Mac run's limit is a usage limit at API value: the user's own plan
 * pays, Skynet charges nothing, and no balance funds it (SKY-1144).
 */
type BudgetContext = Pick<
  WizardV2Context,
  "runFloor" | "maxCostCents" | "setMaxCostCents" | "budgetUncapped" | "setBudgetUncapped"
> &
  Partial<Pick<WizardV2Context, "localRun" | "balanceCents" | "fillMaxCostCents">> & {
    setupSpent?: number;
    availableCents?: number | null;
  };

const BUDGET_STEP_CENTS = 100;

/**
 * The tooltip of the limit option. An account that turns off wallet setup
 * billing counts setup checks in the limit (SKY-925). Until the setting loads,
 * the card shows the default, which bills the balance. Once a budget exists,
 * its own ``setup_in_total`` flag decides, because the server applies that flag.
 */
export function limitExplainerKey(setupFromWallet: boolean | null): MessageKey {
  return setupFromWallet === false
    ? "submit.budget.explainer.setup_in_limit"
    : "submit.budget.explainer";
}

/** Why Continue holds while the spending limit sits under what the run needs to start. */
export function belowFloorMessage(neededCents: number): string {
  return formatMsg("submit.budget.error.below_estimate", {
    amount: formatCentsUsd(neededCents, getActiveIntlLocale()),
  });
}

/** Why Continue holds while the spending limit is above the balance that funds the run. */
export function limitAboveBalanceMessage(limitCents: number): string {
  return formatMsg("submit.budget.error.limit_above_balance", {
    amount: formatCentsUsd(limitCents, getActiveIntlLocale()),
  });
}

/** Why Run holds while the balance is lower than the spending limit: both amounts. */
export function runAboveBalanceMessage(limitCents: number, balanceCents: number): string {
  const locale = getActiveIntlLocale();
  return formatMsg("submit.budget.error.run_above_balance", {
    balance: formatCentsUsd(balanceCents, locale),
    limit: formatCentsUsd(limitCents, locale),
  });
}

/** Why Continue holds while the account's balance can't fund the run's opening hold. */
export function shortBalanceMessage(neededCents: number): string {
  return formatMsg("submit.budget.error.balance", {
    amount: formatCentsUsd(neededCents, getActiveIntlLocale()),
  });
}
const BUDGET_STEP_BUTTON_CLASS = `${FOCUS_RING_INSET} flex h-full w-12 shrink-0 cursor-pointer items-center justify-center text-muted-foreground transition-colors duration-150 ease-out hover:bg-accent/60 hover:text-foreground disabled:cursor-not-allowed disabled:opacity-30 motion-reduce:transition-none`;
const ISOLATE_START = "⁦";
const ISOLATE_END = "⁩";

/**
 * The spend and holds the limit counts, as the server reports them for
 * ``available_cents``: ``run_spent_cents`` includes setup only for a
 * ``setup_in_total`` budget (SKY-925). Before the budget is attached to a run,
 * every hold is a setup check's, so the limit counts it only for a
 * ``setup_in_total`` budget. The budget's own flag decides, not the account
 * setting, which can change after the budget exists.
 */
export function runLedger(budget: ExecutionBudget): { spent: string; reserved: string } {
  const countsHolds = budget.job_id != null || budget.setup_in_total;
  return { spent: budget.run_spent_cents, reserved: countsHolds ? budget.reserved_cents : "0" };
}

const isZero = (amount: string) => !/[1-9]/.test(amount);

export function TotalBudgetCard({ w, mode }: { w: BudgetContext; mode: TokenSourceMode }) {
  const { runFloor, maxCostCents, setMaxCostCents, budgetUncapped, setBudgetUncapped } = w;
  // The default fill is not the user's edit, so it does not save a chat's draft.
  const fillMaxCostCents = w.fillMaxCostCents ?? setMaxCostCents;
  const { budget, budgetBusy, budgetError, minimumTotalCents } = useExecutionBudget();
  const locale = getActiveIntlLocale();
  const [limitEdited, setLimitEdited] = useState(maxCostCents != null);
  const localRun = w.localRun === true;
  const title = msg(localRun ? "submit.budget.local_label" : "submit.budget.label");
  const [setupFromWallet, setSetupFromWallet] = useState<boolean | null>(null);
  useEffect(() => {
    // Setup billing names who pays setup checks; a This Mac run pays nothing to Skynet.
    if (localRun) return;
    let cancelled = false;
    getSetupBilling()
      .then((result) => {
        if (!cancelled) setSetupFromWallet(result.from_wallet);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [localRun]);

  // The field is typed in dollars; the wizard state stays in cents. The field
  // owns its text so the user can clear it or leave a typo visible with its
  // error; an unreadable value stays unset instead of snapping to zero.
  const [text, setText] = useState(
    maxCostCents == null ? "" : centsToBudgetText(maxCostCents, locale),
  );
  useEffect(() => {
    setText((prev) => {
      const parsed = parseBudgetInput(prev, locale);
      const current = parsed.kind === "value" ? parsed.value : null;
      if (current === maxCostCents) return prev;
      return maxCostCents == null ? "" : centsToBudgetText(maxCostCents, locale);
    });
  }, [maxCostCents, locale]);

  // What the user types now. Its error waits until the user leaves the field; a value
  // from anywhere else is not this text, so its error shows at once.
  const [typed, setTyped] = useState<string | null>(null);
  if (budgetUncapped && typed !== null) setTyped(null);
  const typing = typed !== null;
  useEffect(() => {
    if (!typing) return;
    // On iOS a tap on a button, such as Continue, leaves the focus in the field.
    const leave = (event: Event) => {
      if ((event.target as Element).id !== "totalBudgetInput") setTyped(null);
    };
    document.addEventListener("click", leave, true);
    return () => document.removeEventListener("click", leave, true);
  }, [typing]);

  const isolate = (value: string) => `${ISOLATE_START}${value}${ISOLATE_END}`;
  const dollars = (value: number) => isolate(formatCentsUsd(value, locale));
  const unit = msg("submit.cost_ceiling.cap_unit");
  const ledgerAmount = (amount: string) => formatBudgetUsd(amount, locale);
  const minimum = minimumTotalCents == null ? null : Math.ceil(minimumTotalCents);
  const floorCents = runFloor?.floorCents ?? null;
  // Until the user edits it, an unset limit starts at the default, never below
  // what the run needs to start or a minimum the server reports.
  const startingLimit = startingLimitCents(floorCents ?? 0, minimum);
  const suggested = centsToBudgetText(startingLimit, locale);
  const placeholder = formatMsg("submit.budget.placeholder", { suggested });
  // The room the shown text needs, in digits: direction marks need none, an East Asian character two.
  const shownLength = (text || placeholder)
    .replace(/[\u2066-\u2069]/g, "")
    .replace(/[\u2e80-\uffef]/g, "00").length;

  const parsed = parseBudgetInput(text, locale);
  // The +/- nudge the limit by a dollar and never below one cent; an empty
  // field steps from the suggested limit rather than from zero.
  const nudge = (direction: 1 | -1) => {
    const base = parsed.kind === "value" ? parsed.value : startingLimit;
    const next = Math.max(1, base + direction * BUDGET_STEP_CENTS);
    setLimitEdited(true);
    setTyped(null);
    setMaxCostCents(next);
    setText(centsToBudgetText(next, locale));
  };
  const atFloor = parsed.kind === "value" && parsed.value <= 1;
  // Only a limit this card filled in follows the floor: one the agent wrote,
  // or one restored with the draft, is kept, and if it sits under the floor
  // the field says so.
  const autoLimitRef = useRef<number | null>(null);
  useEffect(() => {
    if (limitEdited || budgetUncapped || maxCostCents === startingLimit) return;
    if (maxCostCents != null && maxCostCents !== autoLimitRef.current) return;
    autoLimitRef.current = startingLimit;
    fillMaxCostCents(startingLimit);
  }, [limitEdited, startingLimit, maxCostCents, budgetUncapped, fillMaxCostCents]);
  const minimumMessage =
    minimum == null
      ? null
      : formatMsg("submit.budget.minimum_total", { amount: formatCentsUsd(minimum, locale) });
  // The field names only the limit's own faults: under the floor, or above
  // the balance. A short balance is the toast's to say, with its add-funds button.
  const limitShort =
    parsed.kind === "value" && floorCents != null
      ? budgetShortfall(floorCents, {
          uncapped: budgetUncapped,
          limit: parsed.value,
          balance: localRun ? null : (w.balanceCents ?? null),
        })
      : null;
  const refused = useFieldRefusal("budget", "totalBudgetInput");
  const fieldError =
    refused && parsed.kind === "empty"
      ? msg("submit.budget.error.empty")
      : parsed.kind === "invalid"
      ? formatMsg("submit.budget.error.invalid", { suggested })
      : parsed.kind === "fraction"
        ? msg("submit.budget.error.fraction")
        : parsed.kind === "below_one"
          ? msg("submit.budget.error.below_one")
          : parsed.kind === "value" && minimum != null && parsed.value < minimum
            ? minimumMessage
            : limitShort?.kind === "limit"
              ? belowFloorMessage(limitShort.needed)
              : limitShort?.kind === "above_balance"
                ? limitAboveBalanceMessage(limitShort.needed)
                : null;
  const fieldHint = fieldError == null && parsed.kind === "empty" ? minimumMessage : null;
  const fieldMessage = fieldError ?? fieldHint;
  const errorWaits = typed === text && parsed.kind !== "empty";
  const shownError = errorWaits ? null : fieldError;
  const shownMessage = errorWaits ? null : fieldMessage;

  const ledger = budget ? runLedger(budget) : null;
  const showLedger = !budgetUncapped && budget != null && ledger != null;
  const pendingTotal =
    budget != null &&
    (budget.uncapped !== budgetUncapped ||
      (!budgetUncapped && budget.total_cents !== maxCostCents));
  const showStatus = budgetBusy || budgetError || pendingTotal;

  return (
    <StepCard
      title={title}
      trailing={
        <Segmented<"limit" | "uncapped">
          size="sm"
          label={title}
          value={budgetUncapped ? "uncapped" : "limit"}
          onChange={(value) => setBudgetUncapped(value === "uncapped")}
          options={[
            {
              value: "limit",
              label: msg("submit.budget.mode.limit"),
              tip: msg(
                localRun
                  ? "submit.budget.local_explainer"
                  : limitExplainerKey(budget ? !budget.setup_in_total : setupFromWallet),
              ),
            },
            {
              value: "uncapped",
              label: msg("submit.budget.mode.uncapped"),
              tip: msg(localRun ? "submit.budget.local_uncapped_tip" : "submit.budget.uncapped.warning"),
            },
          ]}
        />
      }
    >
      {!budgetUncapped && (
        // A waiting error holds its line, so nothing moves under the press that leaves the field.
        <div className={cn("space-y-2", errorWaits && "[&_#totalBudgetMessage]:invisible")}>
          <Label htmlFor="totalBudgetInput" className="sr-only">
            {title}
          </Label>
          <div
            data-field-bar
            className={cn(
              // The step buttons mark their own focus, so the box marks only the field.
              "[&:has(button:focus)]:ring-0 [&:has(button:focus):not(:has([aria-invalid=true]))]:border-input/90",
              "overflow-hidden rounded-xl border bg-background/75 backdrop-blur-sm transition-[border-color,box-shadow] focus-within:ring-[3px]",
              shownError
                ? "border-destructive focus-within:border-destructive focus-within:ring-destructive/20"
                : "border-input/90 focus-within:border-ring focus-within:ring-ring/50",
            )}
          >
            <div dir="ltr" className="flex h-12 items-center">
              <TooltipButton tooltip={msg("shared.number_input.decrease")}>
                <button
                  type="button"
                  onClick={() => nudge(-1)}
                  disabled={atFloor}
                  className={cn(BUDGET_STEP_BUTTON_CLASS, "rounded-s-xl")}
                  aria-label={msg("shared.number_input.decrease")}
                >
                  <Minus className="size-3" />
                </button>
              </TooltipButton>
              <div className="relative h-full min-w-0 flex-1">
                {/* The field fills the space between the buttons, under the unit. Equal room
                    on both sides centers the amount; a long one takes the room on its left. */}
                <Input
                  id="totalBudgetInput"
                  inputMode="numeric"
                  autoComplete="off"
                  aria-invalid={shownError ? true : undefined}
                  aria-describedby={cn(shownMessage && "totalBudgetMessage", "totalBudgetUnit")}
                  value={text}
                  onChange={(e) => {
                    setLimitEdited(true);
                    setTyped(e.target.value);
                    setText(e.target.value);
                    const next = parseBudgetInput(e.target.value, locale);
                    setMaxCostCents(next.kind === "value" ? next.value : null);
                  }}
                  onBlur={() => setTyped(null)}
                  placeholder={placeholder}
                  dir="ltr"
                  style={{ "--amount": `${shownLength}ch` } as CSSProperties}
                  className="h-full rounded-none border-0 bg-transparent pr-(--unit) pl-[clamp(0.5rem,100%-var(--unit)-var(--amount),var(--unit))] text-center text-lg tabular-nums shadow-none backdrop-blur-none [--unit:2.58rem] md:text-lg focus-visible:border-transparent focus-visible:ring-0"
                />
                <span
                  id="totalBudgetUnit"
                  className="pointer-events-none absolute inset-y-0 right-0 flex items-center pe-1 text-muted-foreground"
                  dir="auto"
                >
                  {unit}
                </span>
              </div>
              <TooltipButton tooltip={msg("shared.number_input.increase")}>
                <button
                  type="button"
                  onClick={() => nudge(1)}
                  className={cn(BUDGET_STEP_BUTTON_CLASS, "rounded-e-xl")}
                  aria-label={msg("shared.number_input.increase")}
                >
                  <Plus className="size-3" />
                </button>
              </TooltipButton>
            </div>
          </div>
          {/* One line stays free, so a message does not move the buttons under the card. */}
          <div className="min-h-[1lh] text-xs leading-snug">
            {fieldMessage && (
              <p
                id="totalBudgetMessage"
                aria-live="polite"
                className={cn(
                  "flex items-start gap-1.5",
                  fieldError ? "text-destructive" : "text-muted-foreground",
                )}
                dir="auto"
              >
                {fieldError ? (
                  <XCircle className="mt-px size-3.5 shrink-0" aria-hidden="true" />
                ) : (
                  <Info className="mt-px size-3.5 shrink-0" aria-hidden="true" />
                )}
                {fieldMessage}
              </p>
            )}
          </div>
        </div>
      )}

      {(showLedger || showStatus) && (
        <div className="space-y-2">
          {showLedger && (
            <dl>
              <Row
                icon={Wallet}
                label={msg("submit.budget.remaining")}
                value={ledgerAmount(budget.available_cents)}
              />
              {!isZero(ledger.spent) && (
                <Row
                  icon={ClockCounterClockwise}
                  label={msg("submit.budget.spent")}
                  value={ledgerAmount(ledger.spent)}
                />
              )}
              {!isZero(ledger.reserved) && (
                <Row
                  icon={Lock}
                  label={msg("submit.budget.reserved")}
                  tip={msg("submit.budget.reserved_tip")}
                  value={ledgerAmount(ledger.reserved)}
                />
              )}
            </dl>
          )}
          {budgetBusy && (
            <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
              <Hourglass className="size-3.5 shrink-0" aria-hidden="true" />
              {msg("submit.budget.syncing")}
            </p>
          )}
          {budgetError && (
            <p
              role="alert"
              className="flex items-start gap-1.5 text-xs leading-snug text-destructive"
              dir="auto"
            >
              <XCircle className="mt-px size-3.5 shrink-0" aria-hidden="true" />
              {budgetError}
            </p>
          )}
          {pendingTotal && (
            <p className="text-xs text-muted-foreground" dir="auto">
              {msg("submit.budget.pending_total")}
            </p>
          )}
        </div>
      )}

      {!localRun && !budgetUncapped && mode === "byok" && (
        <p className="text-xs leading-relaxed text-muted-foreground" dir="auto">
          {msg("submit.budget.byok_note")}
        </p>
      )}
      {localRun && (
        <p className="text-xs leading-relaxed text-muted-foreground" dir="auto">
          {msg("submit.budget.local_note")}
          {!budgetUncapped && ` ${msg("submit.budget.local_note_limit")}`}
        </p>
      )}
    </StepCard>
  );
}

/** One hairline row in the summary step's style: small icon, muted label, value at the end. */
function Row({
  icon: Icon,
  label,
  value,
  tip,
}: {
  icon: ComponentType<{ className?: string }>;
  label: string;
  value: string;
  tip?: string;
}) {
  const name = (
    <span className="flex items-center gap-2 text-xs text-muted-foreground">
      <Icon className="size-3.5 shrink-0" />
      {label}
    </span>
  );
  const valueClass =
    "max-w-[55%] shrink-0 text-end text-sm font-medium wrap-break-word tabular-nums text-foreground";
  return (
    <div className="flex items-center justify-between gap-3 border-b border-border/40 py-2.5">
      <dt className="min-w-0">{tip ? <HelpTip text={tip}>{name}</HelpTip> : name}</dt>
      <dd className={cn(valueClass, "flex justify-end")}>
        <span dir="auto">{value}</span>
      </dd>
    </div>
  );
}
