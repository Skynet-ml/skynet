"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
// The shared icon set has no ArrowsLeftRight yet, so this file wraps it in bold itself.
import { ArrowsLeftRight as ArrowsLeftRightBase } from "@phosphor-icons/react/dist/ssr/ArrowsLeftRight";

import type { CliProvider } from "@/shared/lib/cli-providers";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CliLogo } from "@/shared/ui/cli-logo";
import {
  ArrowCounterClockwise,
  ArrowDown,
  Check,
  CircleNotch,
  CreditCard,
  X,
  type Icon,
} from "@/shared/ui/icons";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** One usage bar of the capped CLI: "name · note" at the start and "N% used" at the end. */
export interface LimitBar {
  name: string;
  note?: string | null;
  percent: number;
  usedLabel: string;
}

/** An option the card can offer, in the order the action row shows them. */
export type LimitAction = "lower" | "switch" | "buy" | "reset";

// Buy sits just before reset, so the primary (last) button is reset when the
// account has one, and buy more otherwise.
const ACTION_ORDER: readonly LimitAction[] = ["lower", "switch", "buy", "reset"];

/** The options the card shows, in row order. The last one is the primary button. */
export function limitActions(available: Readonly<Record<LimitAction, boolean>>): LimitAction[] {
  return ACTION_ORDER.filter((action) => available[action]);
}

// Tailwind reads only whole class strings, so each CLI's tint is one literal.
const TINT: Record<CliProvider, string> = {
  claude: "[--tint:#c15f3c] dark:[--tint:#e08560]",
  codex: "[--tint:#2b2622] dark:[--tint:#e6dfd7]",
  antigravity: "[--tint:#3b6fd6] dark:[--tint:#86a9ee]",
};

interface LimitCardProps {
  cli: CliProvider;
  /** The CLI's display name, for the tooltips. */
  cliName: string;
  title: string;
  /** One line on the card; the tooltip shows all of it. */
  message: string;
  bars: readonly LimitBar[];
  /** A model of the same CLI that the full limit does not cover; absent hides the option. */
  lower?: { name: string; onSelect: () => void } | null;
  /** Another signed-in CLI that can take the chat; absent hides the option. */
  switchTo?: { name: string; onSelect: () => void } | null;
  /** The https page that sells more use of this CLI; absent hides the option. */
  buyUrl?: string | null;
  /** The CLI's usable limit resets; absent hides the option. Only Codex has them (SKY-1209). */
  reset?: { left: number; onUse: () => Promise<void> } | null;
}

/** The site a buy-more page is on, for its tooltip: "claude.ai", "chatgpt.com". */
function siteOf(url: string): string {
  return new URL(url).hostname.replace(/^www\./, "");
}

const ACTION_BUTTON =
  "flex h-8 min-w-0 items-center justify-center rounded-md border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45 disabled:opacity-60 [@media(hover:none)_and_(pointer:coarse)]:h-[44px]";
const SECONDARY_BUTTON = `${ACTION_BUTTON} border-[color-mix(in_oklab,var(--tint)_22%,var(--border))] bg-card text-foreground/80 hover:bg-[color-mix(in_oklab,var(--tint)_7%,var(--card))] hover:text-foreground`;
const PRIMARY_BUTTON = `${ACTION_BUTTON} border-transparent bg-[var(--tint)] text-[var(--card)] hover:opacity-90`;

/** A full-width icon button of the action row, with an app tooltip that names it. */
function ActionButton({
  icon: ActionIcon,
  label,
  onClick,
  primary,
  pending,
}: {
  icon: Icon;
  label: string;
  onClick: () => void;
  primary: boolean;
  pending?: boolean;
}) {
  return (
    <TooltipButton tooltip={label} side="top">
      <button
        type="button"
        aria-label={label}
        aria-busy={pending || undefined}
        disabled={pending}
        onClick={onClick}
        className={primary ? PRIMARY_BUTTON : SECONDARY_BUTTON}
      >
        {pending ? (
          <CircleNotch
            className="size-4 animate-spin motion-reduce:animate-none"
            aria-hidden="true"
          />
        ) : (
          <ActionIcon className="size-4" aria-hidden="true" />
        )}
      </button>
    </TooltipButton>
  );
}

/** The bold ArrowsLeftRight, typed like the shared icons. */
const ArrowsLeftRight: Icon = React.forwardRef((props, ref) => (
  <ArrowsLeftRightBase ref={ref} weight="bold" {...props} />
));
ArrowsLeftRight.displayName = "ArrowsLeftRight";

/**
 * The chat's card for a subscription CLI that hit its usage limit: the CLI's
 * usage bars and only the options that can help now (a model the limit does
 * not cover, another CLI, more use bought on the CLI's own site, or one of
 * the CLI's limit resets).
 */
export function LimitCard({
  cli,
  cliName,
  title,
  message,
  bars,
  lower,
  switchTo,
  buyUrl,
  reset,
}: LimitCardProps) {
  const reduceMotion = useReducedMotion();
  const [confirming, setConfirming] = React.useState(false);
  const [pending, setPending] = React.useState(false);
  const actions = limitActions({
    lower: !!lower,
    switch: !!switchTo,
    buy: !!buyUrl,
    reset: !!reset,
  });
  const primary = actions.at(-1);

  const redeem = async () => {
    if (!reset) return;
    setPending(true);
    try {
      await reset.onUse();
    } finally {
      setPending(false);
      setConfirming(false);
    }
  };

  const buttons: Record<LimitAction, React.ReactNode> = {
    lower: lower && (
      <ActionButton
        key="lower"
        icon={ArrowDown}
        label={msg("agent.limit.lower", { model: lower.name })}
        onClick={lower.onSelect}
        primary={primary === "lower"}
      />
    ),
    switch: switchTo && (
      <ActionButton
        key="switch"
        icon={ArrowsLeftRight}
        label={msg("agent.limit.switch", { cli: switchTo.name })}
        onClick={switchTo.onSelect}
        primary={primary === "switch"}
      />
    ),
    buy: buyUrl && (
      <ActionButton
        key="buy"
        icon={CreditCard}
        label={msg("agent.limit.buy", { site: siteOf(buyUrl) })}
        // The desktop app opens a new window's page in the system browser; the web opens a tab.
        onClick={() => window.open(buyUrl, "_blank", "noopener,noreferrer")}
        primary={primary === "buy"}
      />
    ),
    reset: reset && (
      <ActionButton
        key="reset"
        icon={ArrowCounterClockwise}
        label={msg("agent.limit.reset_tip", { cli: cliName, count: reset.left })}
        onClick={() => setConfirming(true)}
        primary={primary === "reset"}
      />
    ),
  };
  const fade = { duration: reduceMotion ? 0 : 0.16 };

  return (
    <motion.div
      role="alert"
      data-cli={cli}
      initial={{ opacity: 0, y: reduceMotion ? 0 : 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.26, ease: "easeOut" }}
      className={cn(
        TINT[cli],
        "overflow-hidden rounded-lg border border-[color-mix(in_oklab,var(--tint)_22%,var(--border))] bg-[color-mix(in_oklab,var(--tint)_2%,var(--card))]",
      )}
    >
      <div className="flex items-center gap-2.5 bg-[color-mix(in_oklab,var(--tint)_7%,var(--card))] px-3 py-2">
        <span className="flex size-[18px] shrink-0 items-center justify-center overflow-hidden rounded-full bg-card">
          <CliLogo cli={cli} size={12} />
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-foreground" dir="auto">
            {title}
          </p>
          <TooltipButton tooltip={message} side="top" contentClassName="max-w-80 px-2 py-1">
            <p
              tabIndex={0}
              className="truncate whitespace-nowrap text-xs text-muted-foreground"
              dir="auto"
            >
              {message}
            </p>
          </TooltipButton>
        </div>
      </div>
      {bars.length > 0 && (
        <div className="flex flex-col gap-2 px-3 pt-2.5">
          {bars.map((bar, index) => (
            <div key={bar.name} className="flex flex-col gap-1">
              <div className="flex items-baseline justify-between gap-3 text-xs">
                <span className="min-w-0 truncate text-foreground/85" dir="auto">
                  {bar.note ? `${bar.name} · ${bar.note}` : bar.name}
                </span>
                <span className="shrink-0 tabular-nums text-muted-foreground">{bar.usedLabel}</span>
              </div>
              <div
                role="progressbar"
                aria-label={bar.name}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(bar.percent)}
                className="h-1 overflow-hidden rounded-full bg-[color-mix(in_oklab,var(--tint)_12%,var(--muted))]"
              >
                <motion.div
                  className="h-full rounded-full bg-[var(--tint)]"
                  initial={reduceMotion ? false : { width: 0 }}
                  animate={{ width: `${Math.max(0, Math.min(100, bar.percent))}%` }}
                  transition={{
                    duration: 0.4,
                    ease: "easeOut",
                    delay: reduceMotion ? 0 : index * 0.07,
                  }}
                />
              </div>
            </div>
          ))}
        </div>
      )}
      <AnimatePresence mode="wait" initial={false}>
        {confirming && reset ? (
          <motion.div
            key="confirm"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={fade}
            className="flex flex-col gap-2 px-3 py-2.5"
          >
            <p className="text-xs text-foreground/85" dir="auto">
              {msg("agent.limit.confirm", { count: reset.left })}
            </p>
            <div className="grid grid-cols-2 gap-2">
              <ActionButton
                icon={X}
                label={msg("agent.limit.keep")}
                onClick={() => setConfirming(false)}
                primary={false}
              />
              <ActionButton
                icon={Check}
                label={msg("agent.limit.use", { count: reset.left - 1 })}
                onClick={() => void redeem()}
                primary
                pending={pending}
              />
            </div>
          </motion.div>
        ) : actions.length > 0 ? (
          <motion.div
            key="actions"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={fade}
            className="grid gap-2 px-3 py-2.5"
            style={{ gridTemplateColumns: `repeat(${actions.length}, minmax(0, 1fr))` }}
          >
            {actions.map((action) => buttons[action])}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </motion.div>
  );
}
