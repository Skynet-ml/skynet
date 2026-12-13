"use client";

import { Claude, OpenAI } from "@lobehub/icons";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentType, type ReactNode } from "react";

import type { CliProvider } from "@/features/billing";
import { cliLabel, refreshLocalStatus } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { CliLogo } from "@/shared/ui/cli-logo";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  Check,
  Crown,
  DotsThree,
  DownloadSimple,
  Envelope,
  Info,
  Key,
  SignOut,
  Warning,
} from "@/shared/ui/icons";
import { InfoRows } from "@/shared/ui/info-rows";
import { ComposerLoader } from "@/shared/ui/agent/composer-loader";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { Segmented } from "@/shared/ui/segmented";
import { postCliLogin, postCliLogout, postCliReset, runCliUpdate, useLocalCliUsage } from "../hooks/use-local-cli-usage";
import {
  CLI_USAGE_WINDOWS,
  RESET_RESULT_KEYS,
  formatCount,
  formatCredits,
  formatMegabytes,
  formatPercent,
  formatReset,
  formatTime,
  afterSignOut,
  markSignedOut,
  signInFrom,
  signInPollActive,
  updateFraction,
  SIGN_IN_POLL_MS,
  type CliAccount,
  type CliCredits,
  type CliLoginResult,
  type CliLogoutStatus,
  type CliModelLimit,
  type CliProductShare,
  type CliSignIn,
  type CliQuotaWindow,
  type CliResetOutcome,
  type CliResets,
  type CliUpdate,
  type CliUpdateProgress,
  type CliUpdateStatus,
  type CliUsageEntry,
  type CliUsageReport,
  type CliUsageWindow,
} from "../lib/cli-usage";
import {
  readFailedLogouts,
  readLogouts,
  setFailedLogout,
  setRunningLogout,
  subscribeLogouts,
} from "../lib/logout-store";

const CLI_ORDER: readonly CliProvider[] = ["claude", "codex", "antigravity"];

const WINDOW_KEYS: Record<CliUsageWindow, MessageKey> = {
  "5h": "localUsage.window.5h",
  "7d": "localUsage.window.7d",
};

// The backend refreshes an expired sign-in itself; this command is only for a CLI that is signed out.
const LOGIN_COMMAND: Record<CliProvider, string> = {
  claude: "claude auth login",
  codex: "codex login",
  antigravity: "agy",
};

// Shown only when the in-app sign-out fails. agy has no sign-out command; its TUI signs out.
const LOGOUT_COMMAND: Record<CliProvider, string | null> = {
  claude: "claude auth logout",
  codex: "codex logout",
  antigravity: null,
};

const PANEL_ID = "local-cli-usage-panel";

/** An icon button whose tooltip and accessible name say the sign-in or sign-out action. */
function AccessButton({
  icon: Icon,
  label,
  onClick,
  disabled,
}: {
  icon: ComponentType<{ className?: string; "aria-hidden"?: "true" }>;
  label: string;
  onClick: () => void;
  disabled: boolean;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          size="icon-sm"
          variant="outline"
          aria-label={label}
          onClick={onClick}
          disabled={disabled}
        >
          <Icon className="size-4" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top" dir={getActiveDir()}>
        {label}
      </TooltipContent>
    </Tooltip>
  );
}

/** A ring that fills as the download arrives; with no known size it spins as a short arc. */
function ProgressRing({ fraction }: { fraction: number | null }) {
  const radius = 6;
  const length = 2 * Math.PI * radius;
  return (
    <svg
      viewBox="0 0 16 16"
      className={cn("size-4 -rotate-90", fraction === null && "motion-safe:animate-spin")}
      aria-hidden="true"
    >
      <circle cx="8" cy="8" r={radius} fill="none" stroke="currentColor" strokeWidth="2" className="opacity-20" />
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={length}
        strokeDashoffset={length * (1 - (fraction ?? 0.25))}
        className="text-primary transition-[stroke-dashoffset] duration-500 ease-out motion-reduce:transition-none"
      />
    </svg>
  );
}

/**
 * The tooltip text of a running update: the downloaded size out of the total and the percent, when both are known.
 *
 * Args:
 *   name: The CLI's name.
 *   progress: The update's last progress, or null before the first one.
 *
 * Returns:
 *   The text, and the downloaded part in 0 to 1 or null.
 */
function updatingLabel(name: string, progress: CliUpdateProgress | null): { label: string; fraction: number | null } {
  const fraction = updateFraction(progress);
  if (fraction === null || !progress?.total) return { label: msg("localUsage.updating", { cli: name }), fraction };
  const locale = getActiveIntlLocale();
  return {
    label: msg("localUsage.updateProgress", {
      cli: name,
      done: formatMegabytes(progress.bytes ?? 0, locale),
      total: formatMegabytes(progress.total, locale),
      percent: formatPercent(fraction * 100, locale),
    }),
    fraction,
  };
}

/**
 * The update button of the shown CLI, and a note when its update fails. Nothing shows while the CLI is the newest.
 * While the update runs, a ring in place of the button fills as the download arrives.
 *
 * Args:
 *   cli: The CLI tab on show.
 *   update: The newer version of that CLI, or null.
 *   onUpdate: Installs the newer version and reports its progress; absent hides the button.
 *
 * Returns:
 *   The button and the note, each null when there is nothing to show.
 */
function useCliUpdate(
  cli: CliProvider,
  update: CliUpdate | null,
  onUpdate?: (cli: CliProvider, onProgress: (progress: CliUpdateProgress) => void) => Promise<CliUpdateStatus>,
): { button: ReactNode; note: ReactNode } {
  // An update keeps its own CLI busy until it ends, also while the user looks at another tab.
  const [running, setRunning] = useState<Partial<Record<CliProvider, CliUpdateProgress | null>>>({});
  const [failed, setFailed] = useState<ReadonlySet<CliProvider>>(() => new Set());
  const name = cliLabel(cli);
  const run = async () => {
    if (!onUpdate) return;
    setFailed((current) => new Set([...current].filter((item) => item !== cli)));
    setRunning((current) => ({ ...current, [cli]: null }));
    const status = await onUpdate(cli, (progress) => setRunning((current) => ({ ...current, [cli]: progress }))).catch(
      (): CliUpdateStatus => "error",
    );
    setRunning((current) => {
      const next = { ...current };
      delete next[cli];
      return next;
    });
    if (status === "updated") refreshLocalStatus();
    else setFailed((current) => new Set(current).add(cli));
  };
  let button: ReactNode = null;
  if (onUpdate && cli in running) {
    const { label, fraction } = updatingLabel(name, running[cli] ?? null);
    button = (
      <Tooltip>
        <TooltipTrigger asChild>
          {/* Not `disabled`: a disabled button gets no hover, so its tooltip with the progress would not open. */}
          <Button size="icon-sm" variant="outline" aria-label={label} aria-disabled="true" className="cursor-default">
            <ProgressRing fraction={fraction} />
          </Button>
        </TooltipTrigger>
        {/* One line for every CLI name and size, so the numbers never break apart. */}
        <TooltipContent side="top" dir={getActiveDir()} className="max-w-none whitespace-nowrap">
          {label}
        </TooltipContent>
      </Tooltip>
    );
  } else if (onUpdate && update) {
    button = (
      <AccessButton
        icon={DownloadSimple}
        label={msg("localUsage.update", { cli: name, version: update.latest })}
        onClick={() => void run()}
        disabled={false}
      />
    );
  }
  const note = failed.has(cli) ? (
    <p role="status" className="text-xs text-muted-foreground">
      {msg("localUsage.updateFailed", { cli: name })}
    </p>
  ) : null;
  return { button, note };
}

/** An info icon whose tooltip names the account and plan the CLI is signed in as, or says the CLI does not report them. */
function AccountInfo({ cli, account }: { cli: CliProvider; account: CliAccount | null }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={msg("localUsage.accountInfo")}
          className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/45"
        >
          <Info className="size-4" aria-hidden="true" />
        </button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        dir={getActiveDir()}
        className="max-w-(--radix-tooltip-content-available-width) text-start"
      >
        {account ? (
          <InfoRows
            rows={[
              { icon: Envelope, label: msg("localUsage.account"), value: account.email, dir: "ltr" },
              ...(account.plan ? [{ icon: Crown, label: msg("localUsage.plan"), value: account.plan, dir: "auto" as const }] : []),
            ]}
          />
        ) : (
          msg("localUsage.accountUnknown", { cli: cliLabel(cli) })
        )}
      </TooltipContent>
    </Tooltip>
  );
}

function QuotaRow({
  label,
  quota,
  locale,
  icon,
}: {
  label: string;
  quota: CliModelLimit | CliQuotaWindow;
  locale: string;
  icon?: ReactNode;
}) {
  const resets = quota.resets_at ? formatReset(quota.resets_at, locale) : null;
  const tone = quota.used_percent >= 100 ? "danger" : quota.used_percent >= 80 ? "warning" : "primary";
  return (
    <div className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4 gap-y-1">
      <div className="min-w-0">
        <p className="flex min-w-0 items-center gap-1.5 text-sm font-medium">
          {icon}
          <span className="truncate">{label}</span>
        </p>
        {resets && <p className="text-xs text-muted-foreground">{msg("localUsage.resets", { time: resets })}</p>}
      </div>
      <ProgressBar value={quota.used_percent} tone={tone} aria-label={label} />
      <span className="text-sm tabular-nums text-muted-foreground">
        {msg("localUsage.used", { percent: formatPercent(quota.used_percent, locale) })}
      </span>
    </div>
  );
}

/** One titled block of the card, under a rule, so every CLI shows the same sections. */
function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3 border-t border-border/60 pt-4">
      <p className="text-base font-medium text-foreground">{title}</p>
      {children}
    </section>
  );
}

/** True for a limit that one group shares across Claude and GPT models, as Antigravity reports it. */
function coversClaudeAndGpt(name: string): boolean {
  return /claude/i.test(name) && /gpt/i.test(name);
}

/** One mark cut on a diagonal set low, so Claude shows about three quarters and OpenAI the lower-right corner. */
function ClaudeGptMark() {
  const style = { width: 14, height: 14 };
  return (
    <span aria-hidden="true" className="relative inline-block size-3.5 shrink-0">
      <span className="absolute inset-0 [clip-path:polygon(0_0,100%_0,100%_30%,30%_100%,0_100%)]"><Claude.Color style={style} /></span>
      <span className="absolute inset-0 [clip-path:polygon(100%_30%,100%_100%,30%_100%)]"><OpenAI style={style} /></span>
    </span>
  );
}

/** The Claude Duet face, traced from its App Store artwork and set like Claude Code's lobehub avatar: the Claude orange on a near-black circle at 70% size. */
function DuetMark() {
  return (
    <span aria-hidden="true" className="inline-flex size-3.5 shrink-0 items-center justify-center rounded-full bg-[#09090B]">
      <svg viewBox="60 60 392 392" className="size-[70%]">
        <g transform="translate(0 512) scale(0.1 -0.1)">
          <path fill="#D97757" d="M2085 4208 c-505 -64 -862 -319 -1049 -748 -16 -36 -34 -78 -42 -95 -25 -56 -79 -261 -96 -360 -54 -319 -44 -643 26 -899 21 -76 21 -76 64 -76 84 0 82 4 82 -143 l0 -130 54 -81 c109 -164 244 -302 441 -451 549 -414 1135 -478 1700 -185 310 161 614 407 793 640 98 127 92 108 92 309 l0 178 85 64 c101 76 101 79 92 289 -8 168 -37 309 -97 465 -29 77 -153 312 -207 393 -289 430 -668 683 -1173 783 -127 25 -161 30 -290 44 -146 16 -363 18 -475 3z" />
          <path fill="#09090B" d="M2956 3259 c-254 -60 -466 -408 -466 -764 0 -158 37 -273 134 -416 42 -63 38 -73 -42 -90 -193 -40 -451 34 -650 185 -73 56 -73 55 -24 115 253 307 345 608 244 797 -24 42 -37 54 -103 88 -190 96 -336 42 -479 -176 -83 -125 -91 -154 -97 -346 -6 -185 -1 -217 59 -332 l39 -75 -23 -18 c-133 -105 -378 -207 -496 -207 -82 0 -248 32 -306 60 -124 57 -205 66 -232 25 -47 -72 -10 -182 83 -246 76 -52 153 -69 322 -69 263 0 512 86 711 244 58 46 61 46 128 -14 64 -57 250 -154 374 -195 171 -56 396 -56 558 0 151 53 137 52 210 8 268 -164 646 -216 965 -132 181 47 452 226 671 444 83 82 159 164 167 181 53 104 15 193 -91 210 -57 9 -90 -13 -170 -114 -69 -88 -107 -121 -351 -304 -138 -104 -174 -124 -265 -148 -177 -45 -627 -29 -713 26 -35 22 -28 42 43 129 75 92 232 322 270 397 70 138 73 412 4 522 -30 50 -153 161 -204 186 -74 35 -189 48 -270 29z m173 -204 c114 -40 153 -110 159 -287 6 -159 2 -172 -87 -306 -166 -248 -302 -351 -372 -281 -169 169 -183 456 -37 731 66 124 214 187 337 143z m-1166 -36 c55 -15 62 -40 42 -164 -26 -170 -183 -455 -250 -455 -38 0 -60 84 -58 227 1 156 15 212 74 302 62 94 105 114 192 90z" />
        </g>
      </svg>
    </span>
  );
}

/** Outlines of the Claude app's own mode glyphs, from its Anthropicons font (1000-unit em, y up): Chats, and Chat for Cowork. */
const CLAUDE_MODE_GLYPHS = {
  chats: "M344 311Q356 311 365.0 302.0Q374 293 374 281Q374 269 365.0 260.5Q356 252 344 252H131Q119 252 111.5 259.5Q104 267 102.0 277.5Q100 288 107 298L166 383Q102 468 102 575Q102 642 127.0 700.5Q152 759 196.5 803.5Q241 848 299.5 873.0Q358 898 425 898Q483 898 537.0 878.0Q591 858 634.5 821.0Q678 784 707 733Q713 722 709.5 710.5Q706 699 695 693Q685 687 673.5 690.5Q662 694 656 704Q621 767 559.0 803.0Q497 839 425 839Q370 839 322.0 818.5Q274 798 238.0 762.0Q202 726 181.5 678.0Q161 630 161 575Q161 477 224 403Q231 395 231.5 385.0Q232 375 226 367L187 311ZM675 152Q629 152 588.5 169.5Q548 187 517.5 217.5Q487 248 469.5 288.5Q452 329 452 375Q452 421 469.5 461.5Q487 502 517.5 532.5Q548 563 588.5 580.5Q629 598 675 598Q721 598 761.5 580.5Q802 563 832.5 532.5Q863 502 880.5 461.5Q898 421 898 375Q898 293 844 230Q851 237 851.5 247.0Q852 257 846 266L893 198Q900 188 898.0 177.5Q896 167 888.5 159.5Q881 152 869 152ZM675 211H869Q857 211 849.0 203.5Q841 196 839.5 185.0Q838 174 845 165L798 232Q792 240 792.5 250.0Q793 260 800 268Q839 314 839 375Q839 420 817.0 457.5Q795 495 757.5 517.0Q720 539 675 539Q630 539 592.5 517.0Q555 495 533.0 457.5Q511 420 511 375Q511 330 533.0 292.5Q555 255 592.5 233.0Q630 211 675 211Z",
  cowork: "M898 525Q898 448 869.0 380.5Q840 313 788.5 261.5Q737 210 669.5 181.0Q602 152 525 152H181Q169 152 161.0 159.5Q153 167 152.0 178.0Q151 189 158 199L264 339Q256 329 257.5 317.5Q259 306 269 299Q268 299 250.0 315.5Q232 332 210 362Q189 391 170.5 432.5Q152 474 152 525Q152 605 181.0 673.0Q210 741 261.5 791.5Q313 842 380.5 870.0Q448 898 525 898Q602 898 669.5 869.0Q737 840 788.5 788.5Q840 737 869.0 669.5Q898 602 898 525ZM839 525Q839 590 815.0 647.0Q791 704 747.5 747.5Q704 791 647.0 815.0Q590 839 525 839Q460 839 403.0 816.0Q346 793 302.5 750.5Q259 708 235.0 650.5Q211 593 211 525Q211 487 225.5 454.0Q240 421 258 396Q276 371 290.5 357.5Q305 344 305 344Q315 337 316.5 325.0Q318 313 310 304L205 164Q212 173 210.5 184.0Q209 195 201.0 203.0Q193 211 181 211H525Q590 211 647.0 235.0Q704 259 747.5 302.5Q791 346 815.0 403.0Q839 460 839 525Z",
};

/** One Claude app mode glyph, drawn from its font outline in the current text color. */
function ClaudeModeGlyph({ mode }: { mode: keyof typeof CLAUDE_MODE_GLYPHS }) {
  return (
    <svg viewBox="0 0 1000 1000" aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground">
      <path fill="currentColor" transform="matrix(1 0 0 -1 0 1000)" d={CLAUDE_MODE_GLYPHS[mode]} />
    </svg>
  );
}

/** An icon for each product in Claude's weekly breakdown: the Claude Code and Claude Duet app marks, the Claude app's own glyph for Chats and Cowork, else dots. */
function ProductIcon({ name }: { name: string }) {
  if (name === "Claude Code") return <CliLogo cli="claude" size={14} />;
  if (/duet/i.test(name)) return <DuetMark />;
  if (/chat/i.test(name)) return <ClaudeModeGlyph mode="chats" />;
  if (/cowork/i.test(name)) return <ClaudeModeGlyph mode="cowork" />;
  return <DotsThree className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />;
}

function ShareRow({ share, locale }: { share: CliProductShare; locale: string }) {
  return (
    <div className="grid grid-cols-[minmax(0,10rem)_1fr_auto] items-center gap-x-4">
      <div className="flex min-w-0 items-center gap-1.5 text-sm">
        <ProductIcon name={share.name} />
        <span className="truncate">{share.name}</span>
      </div>
      <ProgressBar value={share.percent} aria-label={share.name} />
      <span className="text-sm tabular-nums text-muted-foreground">{formatPercent(share.percent, locale)}</span>
    </div>
  );
}

/** Codex's own 20 px line icons, copied 1:1 from the ChatGPT app bundle: billing for credits, and the usage-reset diamond for resets. */
const CODEX_ICONS = {
  credits: [{ d: "M10 5.42188c0.375 0 0.67188 0.29687 0.67188 0.67187v0.3125c0.4375 0.09375 0.89062 0.26563 1.32812 0.53125 0.3125 0.1875 0.42188 0.59375 0.21875 0.90625-0.1875 0.3125-0.59375 0.40625-0.90625 0.21875-0.70312-0.42187-1.4375-0.46875-1.96875-0.3125-0.59375 0.15625-0.75 0.46875-0.75 0.625 0 0.21875 0.09375 0.35938 0.34375 0.53125 0.29688 0.1875 0.71875 0.32813 1.26563 0.5 0.48437 0.15625 1.09375 0.34375 1.57812 0.64063 0.51563 0.34375 0.95313 0.85937 0.95313 1.65625 0 1.04687-0.89063 1.6875-1.8125 1.89062-0.09375 0.01563-0.17188 0.03125-0.25 0.04688v0.26562c0 0.375-0.3125 0.67188-0.67188 0.67188-0.35937 0-0.67187-0.29688-0.67187-0.67188v-0.32812c-0.5625-0.10938-1.17188-0.34375-1.75-0.71875-0.3125-0.20313-0.40625-0.60938-0.20313-0.92188 0.20313-0.3125 0.60938-0.40625 0.92188-0.20312 0.90625 0.57812 1.75 0.6875 2.34375 0.5625 0.625-0.14063 0.76562-0.45313 0.76562-0.59375 0-0.21875-0.07812-0.35938-0.34375-0.53125-0.29687-0.1875-0.71875-0.32813-1.26562-0.5-0.48438-0.15625-1.09375-0.34375-1.57813-0.65625-0.51562-0.32813-0.95312-0.84375-0.95312-1.64063 0-1.01562 0.85937-1.67187 1.70312-1.90625 0.125-0.03125 0.23438-0.0625 0.35938-0.07812v-0.29688c0-0.375 0.29687-0.67187 0.67187-0.67187z" }, { d: "M10 1.82813c4.51563 0 8.17188 3.65625 8.17188 8.17187 0 4.51563-3.65625 8.17188-8.17188 8.17188-4.51562 0-8.17187-3.65625-8.17187-8.17188 0-4.51562 3.65625-8.17187 8.17187-8.17187zM10 3.17188c-3.78125 0-6.82812 3.04687-6.82812 6.82812 0 3.78125 3.04687 6.82813 6.82812 6.82813 3.78125 0 6.82813-3.04688 6.82813-6.82813 0-3.78125-3.04688-6.82812-6.82813-6.82812z", evenOdd: true }],
  resets: [{ d: "M7.90625 6.17188c0.15625 0 0.28125 0.125 0.3125 0.26562 0.09375 0.9375 0.625 1.51563 1.57813 1.59375 0.15625 0.01563 0.28125 0.14063 0.28125 0.29688 0 0.15625-0.125 0.29687-0.28125 0.3125-0.9375 0.07812-1.5 0.64062-1.57813 1.57812-0.01562 0.15625-0.15625 0.28125-0.3125 0.28125-0.15625 0-0.28125-0.125-0.29687-0.28125-0.07813-0.95312-0.65625-1.48437-1.59375-1.57812-0.15625-0.01563-0.26563-0.15625-0.26563-0.3125 0-0.14063 0.10938-0.28125 0.26563-0.29688 0.95312-0.10937 1.48437-0.64062 1.59375-1.59375 0.01562-0.15625 0.15625-0.26562 0.29687-0.26562z" }, { d: "M13.09375 2.67188c0.59375 0 1.15625 0.21875 1.59375 0.60937l3.65625 3.39063c0.96875 0.89062 1 2.42187 0.0625 3.35937l-7.34375 7.34375c-0.59375 0.59375-1.53125 0.59375-2.125 0l-7.34375-7.34375c-0.9375-0.9375-0.90625-2.46875 0.0625-3.35937l3.65625-3.39063c0.4375-0.39062 1-0.60937 1.59375-0.60937h6.1875zM6.90625 4c-0.25 0-0.5 0.09375-0.6875 0.26563l-3.65625 3.375c-0.42187 0.39062-0.4375 1.04687-0.03125 1.45312l7.34375 7.34375c0.07813 0.0625 0.17188 0.0625 0.25 0l7.34375-7.34375c0.40625-0.40625 0.39063-1.0625-0.03125-1.45312l-3.65625-3.375c-0.1875-0.17188-0.4375-0.26563-0.6875-0.26563h-6.1875z" }],
} satisfies Record<string, ReadonlyArray<{ d: string; evenOdd?: boolean }>>;

/** One Codex icon, bare in the muted text color, as the ChatGPT app draws its settings icons. */
function CodexIcon({ name, className }: { name: keyof typeof CODEX_ICONS; className?: string }) {
  return (
    <svg viewBox="0 0 20 20" aria-hidden="true" className={cn("size-5 shrink-0 text-muted-foreground", className)}>
      {CODEX_ICONS[name].map((path) => (
        <path
          key={path.d}
          d={path.d}
          fill="currentColor"
          {...("evenOdd" in path ? { fillRule: "evenodd" as const, clipRule: "evenodd" as const } : {})}
        />
      ))}
    </svg>
  );
}

/** A CLI's credit balance and its limit resets, with a button that uses one reset when the CLI allows it now. */
function CliExtras({
  cli,
  credits,
  resets,
  locale,
  onReset,
}: {
  cli: CliProvider;
  credits: CliCredits | null;
  resets: CliResets | null;
  locale: string;
  onReset?: (cli: CliProvider) => Promise<CliResetOutcome>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [outcome, setOutcome] = useState<CliResetOutcome | null>(null);
  const name = cliLabel(cli);
  const count = resets?.left ?? 0;
  const success = outcome === "reset" || outcome === "alreadyRedeemed";

  const redeem = async () => {
    if (!onReset) return;
    setPending(true);
    const next = await onReset(cli).catch((): CliResetOutcome => "error");
    setPending(false);
    setConfirming(false);
    setOutcome(next);
  };

  return (
    <div className="flex flex-col gap-3">
      {credits?.balance != null && (
        <div className="flex items-center gap-3">
          <CodexIcon name="credits" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium">{msg("localUsage.creditsLeft")}</p>
          </div>
          <span className="text-sm tabular-nums text-muted-foreground">{formatCredits(credits.balance, locale)}</span>
        </div>
      )}
      {count > 0 && (
        <div className="flex items-center gap-3">
          <CodexIcon name="resets" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium">
              {msg("localUsage.reset.count", { count: formatCount(count, locale) })}
            </p>
          </div>
          {onReset && resets?.can_use && (
            <Button
              size="icon-sm"
              variant="outline"
              aria-label={msg("localUsage.reset.use")}
              onClick={() => {
                setOutcome(null);
                setConfirming(true);
              }}
            >
              <CodexIcon name="resets" className="size-4 text-current" />
            </Button>
          )}
        </div>
      )}
      <p aria-live="polite" className="empty:hidden">
        {outcome && (
          <span
            className={cn(
              "flex items-center gap-1.5 text-sm",
              success ? "text-[var(--success)]" : outcome === "error" ? "text-[var(--warning)]" : "text-muted-foreground",
            )}
          >
            {success ? (
              <Check className="size-4 shrink-0" aria-hidden="true" />
            ) : outcome === "error" ? (
              <Warning className="size-4 shrink-0" aria-hidden="true" />
            ) : null}
            {msg(RESET_RESULT_KEYS[outcome], { cli: name })}
          </span>
        )}
      </p>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={msg("localUsage.reset.confirmTitle")}
        description={msg("localUsage.reset.confirmBody", { cli: name })}
        confirmLabel={msg("localUsage.reset.use")}
        cancelLabel={msg("localUsage.reset.keep")}
        onConfirm={() => void redeem()}
        pending={pending}
      />
    </div>
  );
}

/**
 * Sign-in and sign-out for the shown CLI: an icon button for the CLI toggle row, and the notes for the card.
 *
 * Args:
 *   cli: The CLI tab on show.
 *   signedIn: Whether that CLI reports a signed-in account.
 *   enabled: False when the CLI status is unknown, which shows neither part.
 *   onSignIn: Starts the CLI's own sign-in; absent shows the terminal command instead.
 *   onSignOut: Signs the CLI out; absent hides the sign-out button.
 *
 * Returns:
 *   The button and the notes, each null when there is nothing to show.
 */
function useCliAccess(
  cli: CliProvider,
  signedIn: boolean,
  enabled: boolean,
  onSignIn?: (cli: CliProvider) => Promise<CliLoginResult>,
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>,
): { button: ReactNode; notes: ReactNode } {
  const name = cliLabel(cli);
  // A request keeps its own CLI busy until it ends, also while the user looks at another tab.
  const [busy, setBusy] = useState<ReadonlySet<CliProvider>>(() => new Set());
  // A logout outlives this component, so a panel that opens again during it reads the shared store.
  const loggingOut = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts).has(cli);
  const pending = busy.has(cli) || loggingOut;
  const [result, setResult] = useState<CliLoginResult | null>(null);
  const [ownSignOutFailed, setSignOutFailed] = useState(false);
  // The failure note also outlives this component, so a panel that opens again after the logout shows it.
  const sharedSignOutFailed = useSyncExternalStore(
    subscribeLogouts,
    readFailedLogouts,
    readFailedLogouts,
  ).has(cli);
  const signOutFailed = ownSignOutFailed || sharedSignOutFailed;
  // A request that ends after the user moves to another tab or account state must not write its own result
  // there, also when the user comes back to the same tab before it ends. So each reset counts, not the account
  // text. The panel's shared sign-out note has its own rule, below.
  const [shown, setShown] = useState(0);
  // Notes about another CLI tab or an old account state must not carry over, not even for one frame.
  const account = `${cli}:${signedIn}`;
  const [shownAccount, setShownAccount] = useState(account);
  // A sign-out shows on the click and comes back if the logout fails. That change is the request's own,
  // so it keeps the request's result. Another tab is never the request's own.
  const ownChange = pending && shownAccount.startsWith(`${cli}:`);
  if (shownAccount !== account && !ownChange) {
    setShownAccount(account);
    setShown((n) => n + 1);
    setResult(null);
    setSignOutFailed(false);
  }
  // A CLI that is signed out for real needs no note about an old failed sign-out.
  useEffect(() => {
    if (!signedIn && !loggingOut) setFailedLogout(cli, false);
  }, [cli, signedIn, loggingOut]);
  // The shared note shows also when the logout fails after the user comes back to the tab, because the
  // failure puts the CLI back to signed in. It goes when the user leaves the tab, so it does not stay forever.
  const lastCli = useRef(cli);
  useEffect(() => {
    if (lastCli.current !== cli) setFailedLogout(lastCli.current, false);
    lastCli.current = cli;
  }, [cli]);
  const liveShown = useRef(shown);
  useEffect(() => {
    liveShown.current = shown;
  }, [shown]);
  // The backend stops a sign-in that nobody finishes, so the waiting note goes with it.
  useEffect(() => {
    if (result?.status !== "started") return;
    const timer = window.setTimeout(() => setResult(null), result.seconds_left * 1_000);
    return () => window.clearTimeout(timer);
  }, [result]);
  if (!enabled) return { button: null, notes: null };
  if (!signedIn && !onSignIn) {
    return {
      button: null,
      notes: (
        <p className="flex items-start gap-1.5 text-sm text-[var(--warning)]">
          <Warning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {msg("localUsage.reconnect", { cli: name, command: LOGIN_COMMAND[cli] })}
        </p>
      ),
    };
  }
  const track = async <T,>(request: () => Promise<T>): Promise<T> => {
    setBusy((current) => new Set(current).add(cli));
    try {
      return await request();
    } finally {
      setBusy((current) => {
        const next = new Set(current);
        next.delete(cli);
        return next;
      });
    }
  };
  const signIn = async () => {
    if (!onSignIn) return;
    const started = shown;
    const next = await track(() =>
      onSignIn(cli).catch(
        (): CliLoginResult => ({ status: "error", url: null, seconds_left: null }),
      ),
    );
    if (liveShown.current !== started) return;
    setResult(next);
  };
  const signOut = async () => {
    if (!onSignOut) return;
    const started = shown;
    setSignOutFailed(false);
    const status = await track(() => onSignOut(cli).catch((): CliLogoutStatus => "error"));
    if (liveShown.current !== started) return;
    setSignOutFailed(status !== "signed_out");
  };
  const button = signedIn ? (
    onSignOut && (
      <AccessButton
        icon={SignOut}
        label={msg("localUsage.signOut")}
        onClick={() => void signOut()}
        disabled={pending}
      />
    )
  ) : (
    <AccessButton
      icon={Key}
      label={msg("localUsage.signIn")}
      onClick={() => void signIn()}
      disabled={pending}
    />
  );
  const notes = (
    <>
      {!signedIn && (
        <p className="flex items-start gap-1.5 text-sm text-[var(--warning)]">
          <Warning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          {msg("localUsage.signedOut", { cli: name })}
        </p>
      )}
      <p aria-live="polite" className="text-xs text-muted-foreground empty:hidden">
        {result?.status === "started" && (
          <>
            {msg("localUsage.signInWaiting")}
            {result.url && (
              <>
                {" "}
                <a href={result.url} target="_blank" rel="noreferrer" className="text-foreground underline underline-offset-2">
                  {msg("localUsage.signInLink")}
                </a>
              </>
            )}
          </>
        )}
        {result?.status === "error" && msg("localUsage.signInFailed", { command: LOGIN_COMMAND[cli] })}
        {signedIn &&
          signOutFailed &&
          (LOGOUT_COMMAND[cli]
            ? msg("localUsage.signOutFailed", { command: LOGOUT_COMMAND[cli] })
            : msg("localUsage.signOutFailedTui", { cli: name, command: LOGIN_COMMAND[cli] }))}
      </p>
    </>
  );
  return { button, notes };
}

function CliQuota({
  entry,
  locale,
  onReset,
  access,
}: {
  entry: CliUsageEntry;
  locale: string;
  onReset?: (cli: CliProvider) => Promise<CliResetOutcome>;
  access: ReactNode;
}) {
  const name = cliLabel(entry.cli);
  const { quota } = entry;
  const windows = CLI_USAGE_WINDOWS.flatMap((window) => quota.windows.filter((item) => item.window === window));
  const capUntil = entry.cap ? formatTime(entry.cap.reset_at, locale) : null;
  const models = quota.models ?? [];
  const products = quota.products ?? [];
  const credits = entry.cli === "codex" ? (quota.credits ?? null) : null;
  const resets = quota.resets ?? null;
  return (
    <div className="flex flex-col gap-4">
      {access}
      {quota.status === "unavailable" && <InlineErrorRow message={msg("localUsage.unavailable", { cli: name })} />}
      {quota.status === "ok" && windows.length === 0 && (
        <p className="text-sm text-muted-foreground">{msg("localUsage.noWindows", { cli: name })}</p>
      )}
      {quota.status === "ok" &&
        windows.map((item) => (
          <QuotaRow key={item.window} label={msg(WINDOW_KEYS[item.window])} quota={item} locale={locale} />
        ))}
      {models.map((model) => (
        coversClaudeAndGpt(model.name) ? (
          <QuotaRow key={model.name} label={msg("localUsage.otherModels")} quota={model} locale={locale} icon={<ClaudeGptMark />} />
        ) : (
          <QuotaRow key={model.name} label={model.name} quota={model} locale={locale} />
        )
      ))}
      {capUntil && (
        <p className="flex items-center gap-1.5 text-xs text-[var(--warning)]">
          <Warning className="size-3.5 shrink-0" aria-hidden="true" />
          {msg("localUsage.capped", { time: capUntil })}
        </p>
      )}
      {products.length > 0 && (
        <Section title={msg("localUsage.products")}>
          {products.map((share) => (
            <ShareRow key={share.name} share={share} locale={locale} />
          ))}
        </Section>
      )}
      {(credits?.balance != null || (resets?.left ?? 0) > 0) && (
        <Section title={msg("localUsage.extras")}>
          <CliExtras cli={entry.cli} credits={credits} resets={resets} locale={locale} onReset={onReset} />
        </Section>
      )}
    </div>
  );
}
/** The panel body for a loaded or failed report; split out so tests render it without fetching. */
export function LocalCliUsageView({
  report,
  loading,
  failed,
  defaultCli = "claude",
  onReset,
  onSignIn,
  onSignOut,
  onUpdate,
}: {
  report: CliUsageReport | null;
  loading: boolean;
  failed: boolean;
  defaultCli?: CliProvider;
  /** Uses one of a CLI's free limit resets; absent hides the button. */
  onReset?: (cli: CliProvider) => Promise<CliResetOutcome>;
  /** Starts a CLI's own sign-in; absent shows the terminal command instead. */
  onSignIn?: (cli: CliProvider) => Promise<CliLoginResult>;
  /** Signs a CLI out on this computer; absent hides the button. */
  onSignOut?: (cli: CliProvider) => Promise<CliLogoutStatus>;
  /** Installs a CLI's newer version and reports its download; absent hides the button. */
  onUpdate?: (cli: CliProvider, onProgress: (progress: CliUpdateProgress) => void) => Promise<CliUpdateStatus>;
}) {
  const locale = getActiveIntlLocale();
  const [cli, setCli] = useState<CliProvider>(defaultCli);
  const entry = report?.clis.find((item) => item.cli === cli);
  const access = useCliAccess(
    cli,
    entry?.quota.status === "ok",
    entry !== undefined && entry.quota.status !== "unavailable",
    onSignIn,
    onSignOut,
  );
  const update = useCliUpdate(cli, entry?.update ?? null, onUpdate);
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-1">
        <Segmented
          value={cli}
          onChange={setCli}
          options={CLI_ORDER.map((value) => ({
            value,
            label: cliLabel(value),
            icon: <CliLogo cli={value} />,
            tip: cliLabel(value),
          }))}
          label={msg("localUsage.cliToggle")}
          size="sm"
          iconOnly
          controls={PANEL_ID}
        />
        {entry?.quota.status === "ok" && (
          <AccountInfo cli={entry.cli} account={entry.quota.account ?? null} />
        )}
        {(update.button || access.button) && (
          <div className="ms-auto flex items-center gap-1">
            {update.button}
            {access.button}
          </div>
        )}
      </div>
      {update.note}
      <ComposerLoader active={!report && loading} radius={8}>
        <div id={PANEL_ID} className="rounded-lg border border-border p-4">
          {failed && <InlineErrorRow message={msg("localUsage.loadFailed")} />}
          {!report && loading && (
            <p className="agent-shimmer-text text-sm text-muted-foreground">{msg("localUsage.loading")}</p>
          )}
          {entry && (
            <CliQuota
              key={entry.cli}
              entry={entry}
              locale={locale}
              onReset={onReset}
              access={access.notes}
            />
          )}
        </div>
      </ComposerLoader>
    </div>
  );
}

/** How much of the local CLI subscriptions the user used. Renders nothing outside local mode. */
export function LocalCliUsagePanel() {
  const { report: read, loading, failed, reload, patch } = useLocalCliUsage();
  const [signIn, setSignIn] = useState<CliSignIn | null>(null);
  const signingOut = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts);
  // A read during a logout still sees the CLI signed in, so each running sign-out shows over every read.
  const report = useMemo(() => [...signingOut].reduce(markSignedOut, read), [read, signingOut]);
  // When a logout ends, show the shared last report before paint: it has the logout's result, and this
  // panel's own read can be from before the logout ended. Then read again.
  const shownLogouts = useRef(signingOut);
  useLayoutEffect(() => {
    const ended = [...shownLogouts.current].some((cli) => !signingOut.has(cli));
    shownLogouts.current = signingOut;
    if (!ended) return;
    patch((current) => current);
    reload();
  }, [signingOut, patch, reload]);
  // The cleanup clears both timers, so a new sign-in or an unmount leaves no old timer behind.
  useEffect(() => {
    if (signIn === null || !signInPollActive(report, signIn, Date.now())) return;
    const poll = window.setInterval(reload, SIGN_IN_POLL_MS);
    const stop = window.setTimeout(() => setSignIn(null), signIn.endsAt - Date.now());
    return () => {
      window.clearInterval(poll);
      window.clearTimeout(stop);
    };
  }, [report, signIn, reload]);
  if (!isLocalMode()) return null;
  const onReset = async (cli: CliProvider) => {
    const outcome = await postCliReset(cli);
    reload();
    return outcome;
  };
  const onSignIn = async (cli: CliProvider) => {
    const result = await postCliLogin(cli);
    if (result.status === "started") {
      setSignIn(signInFrom(cli, result, Date.now()));
    }
    return result;
  };
  const onSignOut = async (cli: CliProvider) => {
    // Show the sign-out on the click: the CLI's logout command can take seconds. When the logout
    // fails, the overlay goes and the panel shows the last read, which has the CLI signed in.
    setFailedLogout(cli, false);
    setRunningLogout(cli, true);
    setSignIn((current) => afterSignOut(current, cli));
    const status = await postCliLogout(cli).catch((): CliLogoutStatus => "error");
    // The last read can be from before the logout ended, so keep the sign-out until the fresh read.
    if (status === "signed_out") patch((current) => markSignedOut(current, cli));
    // Set the note while the logout still runs, so the overlay's signed-out state does not clear it.
    setFailedLogout(cli, status !== "signed_out");
    setRunningLogout(cli, false);
    return status;
  };
  const onUpdate = async (cli: CliProvider, onProgress: (progress: CliUpdateProgress) => void) => {
    const status = await runCliUpdate(cli, onProgress);
    reload();
    return status;
  };
  return (
    <LocalCliUsageView
      report={report}
      loading={loading}
      failed={failed}
      onReset={onReset}
      onSignIn={onSignIn}
      onSignOut={onSignOut}
      onUpdate={onUpdate}
    />
  );
}
