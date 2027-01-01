"use client";

import * as React from "react";
import {
  ArrowCounterClockwise,
  ArrowDown,
  ArrowUp,
  Brain,
  Clock,
  Coins,
  Cpu,
  Crown,
  Envelope,
  FlowArrow,
  Gauge,
  Info,
  Repeat,
  Timer,
} from "@/shared/ui/icons";
import type { Icon } from "@/shared/ui/icons";

import { Button } from "@/shared/ui/primitives/button";
import { InfoRows, type InfoRow } from "@/shared/ui/info-rows";
import { CliModelName } from "@/shared/ui/cli-model-name";
import { CopyGlyph, useCopyToClipboard } from "@/shared/ui/copy-button";
import { ForkButton } from "./fork-button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/shared/ui/primitives/tooltip";
import { cliModelName, HOST_CLI_PROVIDERS } from "@/shared/lib/cli-providers";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { modelDisplayName, modelLabName } from "@/shared/lib/model-provider";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { cn } from "@/shared/lib/utils";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import {
  clockLocale,
  messageTimeText,
  minuteClockNow,
  subscribeMinuteClock,
} from "./message-time";
import { outputTokensPerSecond, turnCostUsd } from "./turn-stats";
import type { TurnAccount, TurnStats } from "./types";

interface MessageActionsProps {
  text: string;
  model?: string | null;
  /** Concrete model the Auto Router picked for this turn, when known. */
  servedModel?: string | null;
  stats?: TurnStats | null;
  /** When the message was sent, in epoch ms; no time shows without it. */
  createdAt?: number;
  onRegenerate?: () => void;
  /** Start a new chat from this message; no button without it. */
  onFork?: () => void;
  /** More actions right after Copy. */
  afterCopy?: React.ReactNode;
  className?: string;
}

function formatSeconds(ms: number, locale: string): string {
  const seconds = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(ms / 1000);
  return `${seconds}${msg("shared.agent.seconds_short")}`;
}

function formatCost(usd: number, locale: string): string {
  const money = new Intl.NumberFormat(locale, { style: "currency", currency: "USD" });
  // Skynet bills in whole cents, so a cheap turn can price to zero.
  return usd >= 0.01 ? money.format(usd) : `< ${money.format(0.01)}`;
}

/** The CLI provider id a model id starts with, or null for a model that no CLI runs. */
function cliOfModel(model: string | null | undefined): string | null {
  const provider = model?.split("/")[0] ?? "";
  return provider in HOST_CLI_PROVIDERS || provider.startsWith("acp:") ? provider : null;
}

/** The email or name that the turn itself holds, where this computer's accounts are not known. */
export const storedAccountText = (account: TurnAccount) => account.email || account.name || null;

/** What to show for a turn's CLI account now; null when nobody can tell. */
export const CliAccountTextContext =
  React.createContext<(account: TurnAccount) => string | null>(storedAccountText);

function accountText(
  account: TurnAccount | null | undefined,
  cliText: (account: TurnAccount) => string | null,
): string | null {
  if (!account) return null;
  if (account.kind === "managed") return msg("agent.model_menu.group_credits");
  if (account.kind === "cli") return cliText(account);
  const slug = account.provider;
  // modelLabName names model labs: OpenRouter is no lab, and a custom endpoint has only the user's name.
  const provider =
    slug === "openrouter"
      ? "OpenRouter"
      : slug && slug !== "custom"
        ? modelLabName(slug)
        : msg("billing.mode.byok");
  return account.label && account.label !== provider ? `${provider} · ${account.label}` : provider;
}

/**
 * The facts of one reply. Every kind of model gives the same rows in the same order. A value that
 * nobody reported reads "Unknown". Two rows depend on the kind: "Routed to" is for Auto, and "Plan"
 * is for a CLI account.
 */
function responseRows(
  model: string | null | undefined,
  servedModel: string | null | undefined,
  stats: TurnStats | null | undefined,
  cliText: (account: TurnAccount) => string | null,
): InfoRow[] {
  const locale = getActiveIntlLocale();
  const row = (
    icon: Icon,
    label: MessageKey,
    value: InfoRow["value"],
    dir: "ltr" | "auto" = "ltr",
  ): InfoRow =>
    // "Unknown" is a word of the page's language, so it takes no direction of its own.
    value
      ? { icon, label: msg(label), value, dir }
      : { icon, label: msg(label), value: msg("localUsage.valueUnknown") };
  const count = (value: number | null | undefined) =>
    value == null ? null : new Intl.NumberFormat(locale).format(value);
  const seconds = (ms: number | null | undefined) => (ms == null ? null : formatSeconds(ms, locale));

  // Turns routed by OpenRouter's Auto Router (the composer's Auto tiers)
  // report the router's own id; read it back as "Auto" and name the pick.
  const isAutoRouted = !!model && model.startsWith("openrouter/openrouter/auto");
  const perSecond = outputTokensPerSecond(stats);
  const cost = turnCostUsd(stats);
  const account = stats?.account;
  const modelCli = cliOfModel(model);
  const isCli = account ? account.kind === "cli" : modelCli !== null;
  return [
    isAutoRouted
      ? row(Cpu, "shared.agent.info.model", msg("agent.model_menu.auto"), "auto")
      : row(
          Cpu,
          "shared.agent.info.model",
          model && modelCli ? (
            <CliModelName
              cli={modelCli}
              model={model}
              name={cliModelName(model, modelDisplayName(model))}
            />
          ) : (
            model
          ),
        ),
    ...(isAutoRouted ? [row(FlowArrow, "shared.agent.info.routed_to", servedModel)] : []),
    // A reader who is not the payer gets no payer and no cost, and no hint that they exist.
    ...(stats?.private
      ? []
      : [
          row(Envelope, "localUsage.account", accountText(account, cliText), "auto"),
          ...(isCli ? [row(Crown, "localUsage.plan", account?.plan, "auto")] : []),
        ]),
    row(ArrowDown, "shared.agent.info.input_tokens", count(stats?.inputTokens)),
    row(Repeat, "usage_tab.cache.cached", count(stats?.cachedInputTokens)),
    row(ArrowUp, "shared.agent.info.output_tokens", count(stats?.outputTokens)),
    row(Brain, "shared.agent.info.reasoning_tokens", count(stats?.reasoningTokens)),
    row(
      Gauge,
      "shared.agent.info.speed",
      perSecond == null
        ? null
        : formatMsg("shared.agent.info.tokens_per_second", {
            value: new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(perSecond),
          }),
    ),
    row(Timer, "shared.agent.info.first_token", seconds(stats?.ttftMs)),
    row(Clock, "shared.agent.info.total_time", seconds(stats?.durationMs)),
    ...(stats?.private
      ? []
      : [row(Coins, "shared.agent.info.cost", cost == null ? null : formatCost(cost, locale))]),
  ];
}

export function MessageActions({
  text,
  model,
  servedModel,
  stats,
  createdAt,
  onRegenerate,
  onFork,
  afterCopy,
  className,
}: MessageActionsProps) {
  const { copied, copy } = useCopyToClipboard();
  const cliText = React.useContext(CliAccountTextContext);

  // An older message can hold neither, and a card of "Unknown" alone says nothing.
  const rows = model || stats ? responseRows(model, servedModel, stats, cliText) : [];

  // An aria-label only, so the retry audit's visible-text rule does not apply.
  const regenerateLabel = msg("shared.agent.regenerate");

  return (
    // The row brings its own provider, as an auto-tooltip Button does, so it
    // works in any tree.
    <TooltipProvider>
      <div className={cn("flex items-center gap-1 -ms-1.5", className)}>
        {/* Each tooltip opens only on a real hover; a hoverable one stayed open
          while the pointer moved on to the next button. */}
        {text.length > 0 && (
          <Tooltip>
            {/* The tooltip repeats the label, so screen readers must not read it twice. */}
            <TooltipTrigger asChild aria-describedby={undefined}>
              <Button
                variant="ghost"
                size="icon-xs"
                autoTooltip={false}
                onClick={() => void copy(text)}
                aria-label={msg(copied ? "shared.agent.copied" : "shared.agent.copy")}
              >
                <CopyGlyph copied={copied} className="size-3.5" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="top" dir={getActiveDir()}>
              {msg(copied ? "shared.agent.copied" : "shared.agent.copy")}
            </TooltipContent>
          </Tooltip>
        )}
        {afterCopy}
        {onRegenerate && (
          <Tooltip>
            {/* The tooltip repeats the label, so screen readers must not read it twice. */}
            <TooltipTrigger asChild aria-describedby={undefined}>
              <Button
                variant="ghost"
                size="icon-xs"
                autoTooltip={false}
                onClick={onRegenerate}
                aria-label={regenerateLabel}
              >
                <ArrowCounterClockwise className="size-3.5" />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="top" dir={getActiveDir()}>
              {regenerateLabel}
            </TooltipContent>
          </Tooltip>
        )}
        {onFork && <ForkButton onFork={onFork} />}
        <span className="sr-only" role="status" aria-live="polite">
          {copied ? msg("shared.agent.copied") : ""}
        </span>
        {rows.length > 0 && (
          // The card is wide and sits over the row. A hoverable card kept it open
          // while the pointer moved under it to the next button.
          <Tooltip>
            <TooltipTrigger asChild>
              <Button variant="ghost" size="icon-xs" aria-label={msg("shared.agent.info.label")}>
                <Info className="size-3.5" />
              </Button>
            </TooltipTrigger>
            <TooltipContent
              side="top"
              dir={getActiveDir()}
              className="max-w-(--radix-tooltip-content-available-width) text-start text-pretty"
            >
              <InfoRows rows={rows} />
            </TooltipContent>
          </Tooltip>
        )}
        <MessageTime createdAt={createdAt} />
      </div>
    </TooltipProvider>
  );
}

/** The secondary "5m ago" or "3:04 PM" beside a message's actions; nothing when unknown. */
export function MessageTime({ createdAt }: { createdAt?: number }) {
  const now = React.useSyncExternalStore(subscribeMinuteClock, minuteClockNow, minuteClockNow);
  const locale = clockLocale(getActiveIntlLocale(), useDevicePrefs().timeFormat);
  const text = messageTimeText(createdAt, now, locale);
  if (!text) return null;
  // Its own provider: the user bubble renders it outside the actions row.
  return (
    <TooltipProvider>
      <Tooltip>
        {/* The hidden text gives screen readers the full date. An explicit undefined
          replaces the aria-describedby that Radix sets while open, so it is not read twice. */}
        <TooltipTrigger asChild aria-describedby={undefined}>
          {/* dir="auto" keeps "3:04 PM" and "5m ago" in order inside an RTL page.
            Focus opens the tooltip. */}
          <time
            dir="auto"
            tabIndex={0}
            dateTime={new Date(createdAt as number).toISOString()}
            className="rounded-sm px-1 text-xs font-medium tabular-nums text-foreground/70 outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {text.label}
            <span className="sr-only">, {text.spoken}</span>
          </time>
        </TooltipTrigger>
        <TooltipContent
          side="top"
          sideOffset={6}
          arrow={false}
          dir={getActiveDir()}
          className="max-w-none whitespace-nowrap px-2 py-0.5 text-[11px] leading-4 tabular-nums"
        >
          {text.tooltip}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
