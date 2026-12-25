"use client";

import * as React from "react";
import { ToolCallRow, useToolNames } from "@/features/agent-panel";
import { HardeningVerdictBar, HardeningViewFrame } from "@/features/artifacts";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import type { HardeningArtifact, HardeningExploit } from "@/shared/types/hardening";
import { AgentBubble } from "@/shared/ui/agent/agent-bubble";
import { ToolNamesContext } from "@/shared/ui/agent/tool-names";
import type { AgentToolCall } from "@/shared/ui/agent/types";
import { UserBubble } from "@/shared/ui/agent/user-bubble";
import { ArrowLeft, Info, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { EdgeCaseView } from "./EdgeCaseView";
import {
  LEAD_NODE,
  cardKeyStep,
  keyBelongsElsewhere,
  reviewOrder,
  sessionExploits,
  type TreeRound,
} from "./HardenTree";

type T = (key: string, params?: Record<string, string | number>) => string;

function renderToolCall(call: AgentToolCall): React.ReactNode {
  const score = call.tool === "run_metric" && call.status === "done" ? call.payload?.score : undefined;
  const summary =
    typeof score === "number"
      ? new Intl.NumberFormat(getActiveIntlLocale(), { maximumFractionDigits: 3 }).format(score)
      : null;
  return <ToolCallRow call={call} summary={summary} />;
}

const isStepCall = () => true;

function ExploitCard({
  exploit,
  focused,
  nudge,
  canReview,
  busy,
  onVerdict,
  artifact,
  quiet,
  onPick,
  t,
}: {
  exploit: HardeningExploit;
  focused: boolean;
  nudge: number;
  canReview: boolean;
  busy: boolean;
  onVerdict: (confirmed: boolean) => void;
  /** The job's artifact: the card shows its view, and the drawer's bar holds the verdict. */
  artifact: HardeningArtifact | null;
  /** A card picked with no focus move (the drawer's own pick, or a click or focus in the card): it shows the ring only. */
  quiet: React.RefObject<string | null>;
  /** Make this card the bar's target. */
  onPick: () => void;
  t: T;
}) {
  const ref = React.useRef<HTMLElement>(null);
  React.useEffect(() => {
    if (focused && quiet.current !== exploit.id) ref.current?.focus();
  }, [focused, nudge, quiet, exploit.id]);
  // A verdict sets busy, which disables the clicked button, and the browser then
  // drops focus to the body. Focus the card first, so keyboard and screen-reader
  // users keep their place.
  const verdict = (confirmed: boolean) => {
    ref.current?.focus();
    onVerdict(confirmed);
  };
  const edgeCase = (
    <EdgeCaseView tree={exploit.edge_case ?? null} patchDiff={exploit.patch_diff} whyMd={exploit.why_md} />
  );
  const pct = new Intl.NumberFormat(getActiveIntlLocale(), { style: "percent" }).format(
    exploit.confidence,
  );
  return (
    <article
      ref={ref}
      tabIndex={-1}
      data-exploit={exploit.id}
      // With an artifact the bar acts on this card, so a click or focus in it (also in its frame) picks it.
      // Focus stays where the user put it: moving it to the card would pull it out of the frame.
      onPointerDown={artifact ? onPick : undefined}
      onFocus={artifact ? onPick : undefined}
      className={cn(
        "space-y-3 rounded-xl border border-border/60 bg-card p-4 outline-none",
        focused && "ring-2 ring-ring/50",
      )}
    >
      <header className="flex flex-wrap items-center gap-2 text-xs">
        {exploit.unsure && (
          <span className="inline-flex items-center gap-1 rounded-md border border-border/70 bg-muted px-2 py-0.5 font-medium">
            <Info className="size-3" aria-hidden />
            {t("submit.v2.harden.exploit.unsure")}
          </span>
        )}
        <span className="rounded-md bg-secondary px-2 py-0.5 font-medium">
          {t(`submit.v2.harden.exploit.label.${exploit.label}`)}
        </span>
        <span className="text-muted-foreground">
          {t("submit.v2.harden.exploit.confidence", { value: pct })}
        </span>
        {exploit.user_verdict && (
          <span className="ms-auto font-medium text-foreground">
            {t(`submit.v2.harden.exploit.verdict.${exploit.user_verdict}`)}
          </span>
        )}
      </header>
      <p className="text-sm">{exploit.reason}</p>
      {artifact ? (
        <HardeningViewFrame
          exploitId={exploit.id}
          content={artifact.views.find((v) => v.exploit_id === exploit.id)?.content ?? null}
          nodes={exploit.edge_case ?? null}
          title={exploit.reason}
          fallback={edgeCase}
        />
      ) : (
        edgeCase
      )}
      {canReview && !artifact && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant={exploit.user_verdict === "confirmed" ? "default" : "outline"}
            disabled={busy}
            onClick={() => verdict(true)}
          >
            {t("submit.v2.harden.exploit.confirm")}
          </Button>
          <Button
            size="sm"
            variant={exploit.user_verdict === "rejected" ? "secondary" : "ghost"}
            disabled={busy}
            onClick={() => verdict(false)}
          >
            {t("submit.v2.harden.exploit.reject")}
          </Button>
        </div>
      )}
    </article>
  );
}

/**
 * A node's drawer at the end side: the session's transcript, read-only with
 * no composer, then its claims as edge-case cards with the user's verdict.
 * The lead's drawer holds the briefs and the claims that name no session.
 * J and K move between the cards; Esc closes it.
 *
 * Args:
 *   node: The open node: the lead, or a 1-based session index.
 *   round: The round the tree shows.
 *   canReview: The job waits for the user's verdicts.
 *   busy: A user action is out.
 *   toReview: The cards in the round that still wait for a verdict.
 *   focusCard: The card to focus when the drawer opens, or null.
 *   onFocusCard: Make a card the focused card (J, K, or a verdict on it).
 *   onVerdict: Record the user's verdict on a claim.
 *   onNextCard: Jump to the next card that waits for a verdict, after `from`
 *     when given, else after the focused card.
 *   onClose: Close the drawer.
 *   artifact: The job's artifact (SKY-1056), or null for today's cards. With
 *     it, each card shows its generated view, and one bar at the drawer's
 *     bottom, outside every frame, holds the verdict on the focused card.
 *   t: The translator.
 */
export function HardenSessionDrawer({
  node,
  round,
  canReview,
  busy,
  toReview,
  focusCard,
  onFocusCard,
  onVerdict,
  onNextCard,
  onClose,
  artifact = null,
  t,
}: {
  node: number;
  round: TreeRound;
  canReview: boolean;
  busy: boolean;
  toReview: number;
  focusCard: string | null;
  onFocusCard: (exploitId: string) => void;
  onVerdict: (exploitId: string, confirmed: boolean) => void;
  onNextCard: (from?: string) => void;
  onClose: () => void;
  artifact?: HardeningArtifact | null;
  t: T;
}) {
  const session = round.sessions.find((s) => s.index === node) ?? null;
  const cards = React.useMemo(() => reviewOrder(sessionExploits(round.exploits, node)), [round.exploits, node]);
  const messages = session?.transcript ?? [];
  const toolNames = useToolNames(session?.transcript);
  // The page owns the focused card, so its "to review" step starts from the card
  // the user is on, also after J or K in here.
  const focus = focusCard ? cards.findIndex((c) => c.id === focusCard) : -1;
  // "To review" can land on the card that already has focus (one card left, or a
  // wrap), so the page state does not change; the nudge still moves focus there.
  const [nudge, setNudge] = React.useState(0);
  const panel = React.useRef<HTMLElement>(null);
  // A poll can open the bar while the user reads; its own pick must not move focus or scroll.
  const quiet = React.useRef<string | null>(null);
  const pick = React.useCallback(
    (exploitId: string) => {
      quiet.current = null;
      onFocusCard(exploitId);
    },
    [onFocusCard],
  );
  const moveFocus = () => {
    quiet.current = null;
    setNudge((n) => n + 1);
  };

  React.useEffect(() => {
    if (focus < 0) panel.current?.focus();
    // Focus follows a new node or a new target card, not each poll's new array.
  }, [node, focusCard]);

  // The keys listen on the window, so they work wherever focus is, also after
  // focus left the drawer. The page's own J and K are off while the drawer is open.
  React.useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (!keyBelongsElsewhere(event, panel.current)) onClose();
        return;
      }
      const step = cardKeyStep(event, panel.current);
      const card = step ? cards[Math.min(cards.length - 1, Math.max(0, focus + step))] : undefined;
      if (!card) return;
      event.preventDefault();
      pick(card.id);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, pick, cards, focus]);

  const running = session?.status === "running";
  const showBar = artifact !== null && canReview && cards.length > 0;
  const firstCard = cards[0]?.id;
  // The bar acts on the focused card. A drawer opened from the tree has none, so the
  // first card's ring shows which card the bar's verdict goes to.
  React.useEffect(() => {
    if (showBar && focus < 0 && firstCard) {
      quiet.current = firstCard;
      onFocusCard(firstCard);
    }
  }, [showBar, focus, firstCard, onFocusCard]);
  const barCard = cards[focus] ?? cards[0] ?? null;
  const title =
    node === LEAD_NODE ? t("submit.v2.harden.tree.lead") : t("submit.v2.harden.tree.session", { i: node });

  return (
    <aside
      ref={panel}
      tabIndex={-1}
      role="dialog"
      aria-modal={false}
      aria-label={title}
      className={cn(
        "fixed inset-0 z-40 flex flex-col bg-background outline-none",
        "sm:inset-y-0 sm:start-auto sm:end-0 sm:w-[30rem] sm:border-s sm:border-border/60 sm:shadow-xl",
        "motion-safe:animate-in motion-safe:fade-in motion-safe:duration-200",
      )}
    >
      <header className="flex items-center gap-2 border-b border-border/60 px-4 py-3">
        <Button variant="ghost" size="sm" className="sm:hidden" onClick={onClose}>
          <ArrowLeft className="rtl:rotate-180" aria-hidden />
          {t("submit.v2.harden.drawer.back")}
        </Button>
        <h3 className="min-w-0 flex-1 truncate text-sm! font-semibold!">{title}</h3>
        {toReview > 0 && (
          <Button
            variant="link"
            size="sm"
            onClick={() => {
              onNextCard();
              moveFocus();
            }}
          >
            {t("submit.v2.harden.drawer.to_review", { n: toReview })}
          </Button>
        )}
        <Button
          variant="ghost"
          size="icon"
          className="hidden sm:inline-flex"
          aria-label={t("submit.v2.harden.drawer.close")}
          onClick={onClose}
        >
          <X aria-hidden />
        </Button>
      </header>
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-4">
        {session ? (
          <>
            <p className="text-sm text-muted-foreground">{session.brief}</p>
            {messages.map((m, i) =>
              m.hidden ? null : m.role === "user" ? (
                <UserBubble key={i} content={m.content} createdAt={m.createdAt} />
              ) : (
                <div key={i} className="flex motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-bottom-1">
                  <ToolNamesContext.Provider value={toolNames}>
                    <AgentBubble
                      msg={m}
                      streaming={running && i === messages.length - 1}
                      renderToolCall={renderToolCall}
                      isStepCall={isStepCall}
                      className="max-w-full"
                    />
                  </ToolNamesContext.Provider>
                </div>
              ),
            )}
            {session.error && <p className="text-sm text-destructive">{session.error}</p>}
          </>
        ) : (
          <ol className="list-decimal space-y-1 ps-5 text-sm">
            {round.briefs.map((brief, i) => (
              <li key={i}>{brief}</li>
            ))}
          </ol>
        )}
        {cards.map((exploit, i) => (
          <ExploitCard
            key={exploit.id}
            exploit={exploit}
            focused={i === focus}
            nudge={nudge}
            canReview={canReview}
            busy={busy}
            onVerdict={(confirmed) => {
              pick(exploit.id);
              onVerdict(exploit.id, confirmed);
            }}
            artifact={artifact}
            quiet={quiet}
            onPick={() => {
              quiet.current = exploit.id;
              onFocusCard(exploit.id);
            }}
            t={t}
          />
        ))}
      </div>
      {showBar && barCard && (
        <HardeningVerdictBar
          mode="verdict"
          busy={busy}
          current={barCard.user_verdict}
          labels={{
            bar: t("submit.v2.harden.bar.verdict"),
            confirm: t("submit.v2.harden.exploit.confirm"),
            reject: t("submit.v2.harden.exploit.reject"),
            skip: t("submit.v2.harden.exploit.skip"),
          }}
          onVerdict={(confirmed) => {
            // Busy disables the pressed button and the browser drops focus to the
            // body; the nudge puts focus back on the card, as the card buttons do.
            pick(barCard.id);
            moveFocus();
            onVerdict(barCard.id, confirmed);
          }}
          onSkip={
            toReview > 0
              ? () => {
                  onNextCard(barCard.id);
                  moveFocus();
                }
              : undefined
          }
        />
      )}
    </aside>
  );
}
