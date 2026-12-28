"use client";

import * as React from "react";
import { createPortal } from "react-dom";
import { useWizardStateOptional } from "@/features/agent-panel";
import { HardeningVerdictBar } from "@/features/artifacts";
import { getModelCatalog, cachedCatalog } from "@/shared/lib/model-catalog";
import { modelLogoSlug } from "@/shared/lib/model-provider";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import type { CatalogModel, ModelConfig } from "@/shared/types/api";
import type {
  HardeningCheckResult,
  HardeningExploit,
  HardeningFix,
  HardeningJob,
  HardeningStatus,
  HardeningView,
} from "@/shared/types/hardening";
import { hardeningSurvived } from "@/shared/types/hardening";
import { DrawnCheck, IconSwap } from "@/shared/ui/icon-swap";
import { AnimatedNumber } from "@/shared/ui/motion";
import { ArrowLeft, ShieldCheck, XCircle } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { NumberInput } from "@/shared/ui/number-input";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Ghost, Skeleton } from "@/shared/ui/skeleton";
import { Button } from "@/shared/ui/primitives/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { Segmented } from "@/shared/ui/segmented";
import { hardeningDefaultModel, type HardeningState } from "../../hooks/use-hardening";
import { hardeningErrorKey } from "../../lib/hardening-error";
import { v2Msg } from "./ArtifactConfirmCard";
import { DiffBlock } from "./EdgeCaseView";
import { HardenSessionDrawer } from "./HardenSessionDrawer";
import {
  cardKeyStep,
  cardStep,
  focusLost,
  HardenTree,
  LEAD_NODE,
  liveRoundIndex,
  needsReview,
  reviewOrder,
  treeRounds,
  type TreeRound,
} from "./HardenTree";
import { useStepFrameLayer } from "./StepFrame";

const DEFAULT_ROUNDS = 5;
const DEFAULT_CAP_USD = 2;
const MAX_ROUNDS = 20;
const MAX_CAP_USD = 100;
// The judge alone may use this classifier; the catalog does not list it for other roles.
const JEV_ROUTER = "openrouter/typesafe/jev-router";

type T = (key: string, params?: Record<string, string | number>) => string;

const viewOptions = (t: T) =>
  (["black_box", "white_box"] as const).map((value) => ({
    value,
    label: t(`submit.v2.harden.view.${value}`),
  }));

// The job waits for the user only in these; the server stops no other status.
const STOPPABLE: ReadonlySet<HardeningStatus> = new Set(["waiting_review", "waiting_fix"]);
const NOTE_MAX = 4000;
// The statuses that end the worker's work with a result.
const WORK_DONE: ReadonlySet<HardeningStatus> = new Set([
  "waiting_review",
  "waiting_fix",
  "clean_stop",
  "done",
]);

/**
 * What a running job works on, or what it just ended. The worker stops for the
 * user after each part, and each part takes its own time.
 */
function hardeningWork(job: HardeningJob): "round" | "fix" | "finish" {
  if (job.status === "waiting_fix") return "fix";
  if (job.status === "done") return "finish";
  if (job.status !== "running") return "round";
  const last = job.rounds_detail.at(-1);
  if (last?.status === "running") {
    // A round that the worker still judges has no user verdict yet.
    return last.exploits?.some((e) => e.user_verdict === "confirmed") ? "fix" : "round";
  }
  // After the last round only the noise check is left.
  return job.round >= job.rounds ? "finish" : "round";
}

function CheckLine({ name, result, t }: { name: string; result: HardeningCheckResult; t: T }) {
  return (
    <li className="flex items-center gap-2 text-sm">
      <IconSwap id={result}>
        {result === "pending" ? (
          <Spinner className="size-4 text-muted-foreground" />
        ) : result === "pass" ? (
          <DrawnCheck className="size-4" />
        ) : (
          <XCircle className="size-4" aria-hidden />
        )}
      </IconSwap>
      <span>{t(`submit.v2.harden.check.${name}`)}</span>
      <span className="ms-auto text-xs text-muted-foreground">
        {t(`submit.v2.harden.check.result.${result}`)}
      </span>
    </li>
  );
}

/**
 * The round's fix: its diff, its checks, and the approve and reject controls.
 *
 * Args:
 *   fix: The drafted fix.
 *   h: The hardening state and its actions.
 *   bar: The job has an artifact (SKY-1056), so the controls are Skynet's
 *     decision bar at the bottom of the screen.
 *   t: The translator.
 */
function FixPanel({ fix, h, bar, t }: { fix: HardeningFix; h: HardeningState; bar: boolean; t: T }) {
  const { checks } = fix;
  const results = [checks.suite_replay, checks.base_score_unchanged, checks.reference_not_lower];
  const blocked = results.some((r) => r !== null && r !== "pass");
  const [noting, setNoting] = React.useState(false);
  const [note, setNote] = React.useState("");
  const noteId = React.useId();
  return (
    <section className="space-y-3">
      <div>
        <h4 className="text-base font-semibold">{t("submit.v2.harden.fix.title")}</h4>
        <p className="text-sm text-muted-foreground">{t("submit.v2.harden.fix.desc")}</p>
      </div>
      <DiffBlock diff={fix.diff} label="metric.py" />
      <ul className="space-y-1.5 rounded-lg border border-border/60 p-3">
        <CheckLine name="suite_replay" result={checks.suite_replay} t={t} />
        <CheckLine name="base_score_unchanged" result={checks.base_score_unchanged} t={t} />
        {checks.reference_not_lower !== null && (
          <CheckLine name="reference_not_lower" result={checks.reference_not_lower} t={t} />
        )}
      </ul>
      {blocked && (
        <p className="text-sm text-muted-foreground">{t("submit.v2.harden.fix.blocked")}</p>
      )}
      {bar ? (
        <HardeningVerdictBar
          mode="fix"
          busy={h.busy}
          blocked={blocked}
          labels={{
            bar: t("submit.v2.harden.bar.fix"),
            approve: t("submit.v2.harden.fix.approve"),
            reject: t("submit.v2.harden.fix.reject"),
            noteLabel: t("submit.v2.harden.fix.note_label"),
            sendNote: t("submit.v2.harden.fix.send_note"),
            cancel: t("submit.v2.harden.fix.cancel"),
          }}
          onDecide={(approve, note) => void h.decideFix(approve, note)}
        />
      ) : noting ? (
        <div className="space-y-2">
          <label htmlFor={noteId} className="text-sm font-medium">
            {t("submit.v2.harden.fix.note_label")}
          </label>
          <Textarea
            id={noteId}
            autoFocus
            rows={3}
            maxLength={NOTE_MAX}
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={h.busy || !note.trim()}
              onClick={() => void h.decideFix(false, note.trim())}
            >
              {t("submit.v2.harden.fix.send_note")}
            </Button>
            <Button variant="ghost" disabled={h.busy} onClick={() => setNoting(false)}>
              {t("submit.v2.harden.fix.cancel")}
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button disabled={blocked || h.busy} onClick={() => void h.decideFix(true)}>
            {t("submit.v2.harden.fix.approve")}
          </Button>
          <Button variant="ghost" disabled={h.busy} onClick={() => setNoting(true)}>
            {t("submit.v2.harden.fix.reject")}
          </Button>
        </div>
      )}
    </section>
  );
}

/** The spend against the reserve, the round counter and the quiet stop. */
function LiveBar({
  job,
  h,
  t,
  usd,
}: {
  job: HardeningJob;
  h: HardeningState;
  t: T;
  usd: (n: number) => string;
}) {
  // The amount rolls inside a translated sentence, so the sentence splits where its place is.
  const [beforeSpent, afterSpent] = t("submit.v2.harden.spend", {
    spent: "\u0000",
    reserved: usd(job.reserved_usd),
  }).split("\u0000");
  const share = job.reserved_usd > 0 ? Math.min(1, job.spent_usd / job.reserved_usd) : 0;
  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border border-border/60 bg-card/60 px-4 py-3 text-sm">
      <span className="font-medium tabular-nums">
        {t("submit.v2.harden.round", { k: liveRoundIndex(job), n: job.rounds })}
      </span>
      {job.place === "local" ? (
        <span className="text-muted-foreground">{t("submit.v2.harden.estimate_local_short")}</span>
      ) : (
        <span className="flex min-w-48 flex-1 items-center gap-2">
          <span
            role="meter"
            aria-valuemin={0}
            aria-valuemax={job.reserved_usd}
            aria-valuenow={job.spent_usd}
            aria-label={t("submit.v2.harden.spend_label")}
            className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted"
          >
            <span
              className="block h-full rounded-full bg-primary/70 motion-safe:transition-[width] motion-safe:duration-500"
              style={{ width: `${share * 100}%` }}
            />
          </span>
          <span className="shrink-0 tabular-nums text-muted-foreground">
            {beforeSpent}
            {/* As long as the bar's own move, so the two arrive together. */}
            <AnimatedNumber value={job.spent_usd} duration={0.5} format={usd} />
            {afterSpent}
          </span>
        </span>
      )}
      {STOPPABLE.has(job.status) && (
        <Button
          variant="link"
          size="sm"
          className="ms-auto text-muted-foreground"
          disabled={h.busy}
          onClick={() => void h.stop()}
        >
          {t("submit.v2.harden.stop")}
        </Button>
      )}
    </div>
  );
}

function SettingsForm({
  reflectionModel,
  local,
  onCli,
  busy,
  hasScorer,
  onStart,
  onSkip,
  t,
  usd,
}: {
  reflectionModel: ModelConfig | null;
  local: boolean;
  /** The user's CLI attacks and judges, so there is no API model to pick. */
  onCli: boolean;
  busy: boolean;
  hasScorer: boolean;
  onStart: (s: {
    rounds: number;
    cap: number;
    attacker: string;
    judge: string;
    view: HardeningView;
  }) => void;
  onSkip: () => void;
  t: T;
  usd: (n: number) => string;
}) {
  const [models, setModels] = React.useState<CatalogModel[]>(() => cachedCatalog()?.models ?? []);
  React.useEffect(() => {
    if (models.length) return;
    let live = true;
    getModelCatalog()
      .then((c) => live && setModels(c.models))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [models.length]);
  const fallback = hardeningDefaultModel(reflectionModel, models);
  const [rounds, setRounds] = React.useState(DEFAULT_ROUNDS);
  const [cap, setCap] = React.useState(DEFAULT_CAP_USD);
  const fieldId = React.useId();
  const [attacker, setAttacker] = React.useState<string | null>(null);
  const [judge, setJudge] = React.useState<string | null>(null);
  const [view, setView] = React.useState<HardeningView>("black_box");
  const pickedAttacker = attacker ?? fallback;
  const pickedJudge = judge ?? fallback;
  const judgeModels = models.some((m) => m.value === JEV_ROUTER)
    ? models
    : [...models, { value: JEV_ROUTER, label: "TypeSafe Jev" } as CatalogModel];
  const valid =
    Number.isInteger(rounds) &&
    rounds >= 1 &&
    rounds <= MAX_ROUNDS &&
    cap > 0 &&
    cap <= MAX_CAP_USD;

  return (
    <section className="space-y-4">
      <p className="text-sm">
        {local
          ? t("submit.v2.harden.estimate_local")
          : t("submit.v2.harden.estimate", {
              rounds,
              cap: usd(cap),
              total: usd(rounds * cap),
            })}
      </p>
      <div className="grid gap-3 rounded-xl border border-border/60 p-4 sm:grid-cols-2">
        {/* A wrapping <label> would send its clicks to the picker's first
            button, so each label points at the field by id instead. */}
        <div className="space-y-1 text-sm">
          <label htmlFor={`${fieldId}-rounds`} className="text-muted-foreground">
            {t("submit.v2.harden.rounds")}
          </label>
          <NumberInput
            id={`${fieldId}-rounds`}
            min={1}
            max={MAX_ROUNDS}
            value={rounds}
            onChange={setRounds}
          />
        </div>
        <div className="space-y-1 text-sm">
          <label htmlFor={`${fieldId}-cap`} className="text-muted-foreground">
            {t("submit.v2.harden.cap")}
          </label>
          <NumberInput
            id={`${fieldId}-cap`}
            min={0.5}
            step={0.5}
            max={MAX_CAP_USD}
            value={cap}
            onChange={setCap}
          />
        </div>
        {!onCli && (
          <>
            <ModelSelect
              label={t("submit.v2.harden.attacker")}
              value={pickedAttacker}
              models={models}
              onChange={setAttacker}
            />
            <ModelSelect
              label={t("submit.v2.harden.judge")}
              value={pickedJudge}
              models={judgeModels}
              onChange={setJudge}
            />
          </>
        )}
        <div className="space-y-1 text-sm sm:col-span-2">
          <span className="text-muted-foreground">{t("submit.v2.harden.view")}</span>
          <div>
            <Segmented<HardeningView>
              size="sm"
              label={t("submit.v2.harden.view")}
              value={view}
              onChange={setView}
              options={viewOptions(t)}
            />
          </div>
        </div>
      </div>
      {!hasScorer && <p className="text-sm text-destructive">{t("submit.v2.harden.no_scorer")}</p>}
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={busy || !hasScorer || !valid || (!onCli && (!pickedAttacker || !pickedJudge))}
          onClick={() =>
            onStart({ rounds, cap, attacker: pickedAttacker, judge: pickedJudge, view })
          }
        >
          <ShieldCheck aria-hidden />
          {t("submit.v2.harden.start")}
        </Button>
        <Button variant="ghost" onClick={onSkip}>
          {t("submit.v2.harden.skip")}
        </Button>
      </div>
    </section>
  );
}

/** The bones of `SettingsForm`: its known labels are real, its values are not known yet. */
function SettingsFormSkeleton({ onCli, t }: { onCli: boolean; t: T }) {
  // On a CLI the form asks for no models, so its bones hold no model fields.
  const fields = onCli
    ? (["rounds", "cap"] as const)
    : (["rounds", "cap", "attacker", "judge"] as const);
  return (
    <SkeletonStatus>
      <div className="space-y-4">
        <p className="text-sm">
          <Skeleton width="70%" />
        </p>
        <div className="grid gap-3 rounded-xl border border-border/60 p-4 sm:grid-cols-2">
          {fields.map((field) => (
            <div key={field} className="space-y-1 text-sm">
              <span className="text-muted-foreground">{t(`submit.v2.harden.${field}`)}</span>
              <Skeleton height={36} borderRadius={12} containerClassName="block leading-none" />
            </div>
          ))}
          <div className="space-y-1 text-sm sm:col-span-2">
            <span className="text-muted-foreground">{t("submit.v2.harden.view")}</span>
            <div inert>
              <Ghost>
                <Segmented<HardeningView>
                  size="sm"
                  value={null}
                  onChange={() => {}}
                  options={viewOptions(t)}
                />
              </Ghost>
            </div>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Ghost>
            <Button tabIndex={-1}>
              <ShieldCheck aria-hidden />
              {t("submit.v2.harden.start")}
            </Button>
          </Ghost>
          <Ghost>
            <Button variant="ghost" tabIndex={-1}>
              {t("submit.v2.harden.skip")}
            </Button>
          </Ghost>
        </div>
      </div>
    </SkeletonStatus>
  );
}

function ModelSelect({
  label,
  value,
  models,
  onChange,
}: {
  label: string;
  value: string;
  models: CatalogModel[];
  onChange: (value: string) => void;
}) {
  const id = React.useId();
  return (
    <div className="space-y-1 text-sm">
      <label htmlFor={id} className="text-muted-foreground">
        {label}
      </label>
      <Select value={value || undefined} onValueChange={onChange}>
        <SelectTrigger id={id} className="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {models.map((m) => (
            <SelectItem key={m.value} value={m.value}>
              <span className="flex min-w-0 items-center gap-2">
                <ProviderLogo slug={modelLogoSlug(m.value)} size={16} />
                <span className="truncate" dir="ltr">
                  {m.label}
                </span>
              </span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

/** Every claim of the round, by session and then in each drawer's review order. */
function cardOrder(round: TreeRound): HardeningExploit[] {
  const bySession = new Map<number, HardeningExploit[]>();
  for (const e of round.exploits) {
    const at = e.session ?? LEAD_NODE;
    bySession.set(at, [...(bySession.get(at) ?? []), e]);
  }
  return [...bySession.keys()]
    .sort((a, b) => a - b)
    .flatMap((at) => reviewOrder(bySession.get(at) ?? []));
}

/**
 * J and K on the page move between the cards that wait for a verdict, so the
 * review hint holds while no drawer is open. The open drawer has its own keys.
 *
 * Args:
 *   onStep: Open the next (1) or previous (-1) card.
 */
function CardKeys({ onStep }: { onStep: (step: 1 | -1) => void }) {
  React.useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const step = cardKeyStep(event);
      if (!step) return;
      event.preventDefault();
      onStep(step);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onStep]);
  return null;
}

/**
 * The page after the code: a lead agent briefs K attacker sessions that try
 * to game the metric, drawn as a live tree. The user reviews each claim in
 * its session's drawer, and an approved fix hardens metric.py. The job runs
 * on the server, so the user may leave and come back.
 *
 * Args:
 *   active: The screen is on view.
 *   guided: Use the guided wording where it exists.
 *   onBack: Go back to the code editor.
 *   hardening: The draft's hardening job and its actions.
 *   reflectionModel: The run's reflection model, the default attacker and judge when it can serve.
 */
export function HardenMetricScreen({
  active,
  guided,
  onBack,
  hardening: h,
  reflectionModel,
}: {
  active: boolean;
  guided: boolean;
  onBack: () => void;
  hardening: HardeningState;
  reflectionModel: ModelConfig | null;
}) {
  const t: T = (key, params) => v2Msg(key, guided, params);
  const locale = getActiveIntlLocale();
  const usd = (n: number) =>
    new Intl.NumberFormat(locale, { style: "currency", currency: "USD" }).format(n);
  const wizard = useWizardStateOptional();
  const next = () => wizard?.navigateScreen({ action: "continue", from: "harden" });
  const { job } = h;
  const [picked, setPicked] = React.useState<number | null>(null);
  const [node, setNode] = React.useState<number | null>(null);
  const [focusCard, setFocusCard] = React.useState<string | null>(null);
  const close = React.useCallback(() => setNode(null), []);
  // Hidden wizard screens stay mounted, so the drawer and its keys live only on view.
  const drawerNode = active ? node : null;
  const openedNode = React.useRef<number | null>(null);
  // The step frame's backdrop blur would trap the fixed drawer inside the card.
  const layer = useStepFrameLayer();
  const portal = (drawer: React.ReactNode) => (layer ? createPortal(drawer, layer) : drawer);

  // Esc or the close button drops focus to the body with the drawer; give it
  // back to the tree node that opened it. A round tab click or a key typed in
  // the agent panel also closes the drawer, and that focus stays where it is.
  React.useEffect(() => {
    if (
      drawerNode === null &&
      openedNode.current !== null &&
      active &&
      focusLost(document.activeElement, document.body)
    ) {
      document.querySelector<HTMLElement>(`[data-node="${openedNode.current}"]`)?.focus();
    }
    openedNode.current = drawerNode;
  }, [drawerNode, active]);

  // A screen that leaves view stops the read, so that wait has no result.
  const loadWait = useWait({
    key: "harden-load",
    active: h.loading,
    failed: h.loadFailed || !active,
  });
  const preflight = job?.status === "preflight";
  const jobId = job?.id ?? null;
  const preflightWait = useWait({
    key: "harden-preflight",
    active: preflight,
    subject: jobId,
    startedAt: preflight ? h.since : null,
    failed: !h.timed || job?.status !== "running",
  });
  const running = job?.status === "running";
  const workWait = useWait({
    key: `harden-${job ? hardeningWork(job) : "round"}`,
    active: running,
    subject: jobId,
    startedAt: running ? h.since : null,
    failed: !h.timed || !job || !WORK_DONE.has(job.status),
  });

  if (h.loading || !job) {
    return (
      <div className="mx-auto w-full max-w-5xl space-y-5 py-2">
        {h.loading ? (
          <div className="relative">
            <SettingsFormSkeleton onCli={!!h.cli} t={t} />
            <WaitProgress floating wait={loadWait} label={msg("share.loading")} />
          </div>
        ) : (
          <SettingsForm
            reflectionModel={reflectionModel}
            local={isLocalMode()}
            onCli={!!h.cli}
            busy={h.busy}
            hasScorer={h.hasScorer}
            t={t}
            usd={usd}
            onSkip={next}
            onStart={(s) =>
              void h.start({
                rounds: s.rounds,
                round_cap_usd: s.cap,
                ...(!h.cli && { attacker_model: s.attacker, judge_model: s.judge }),
                view: s.view,
              })
            }
          />
        )}
      </div>
    );
  }

  const rounds = treeRounds(job);
  const latest: TreeRound = rounds.at(-1) ?? {
    index: liveRoundIndex(job),
    sessions: [],
    exploits: [],
    briefs: [],
    live: true,
  };
  const round = rounds.find((r) => r.index === picked) ?? latest;
  const lastRound = job.rounds_detail.at(-1) ?? null;
  const reviewing = job.status === "waiting_review" && round.index === lastRound?.index;
  const order = reviewing ? cardOrder(round) : [];
  const pending = order.filter(needsReview);
  const redrafting =
    job.status === "running" &&
    lastRound !== null &&
    lastRound.fix === null &&
    (lastRound.fix_notes?.length ?? 0) > 0;

  const moveCard = (step: 1 | -1, from: string | null = focusCard) => {
    const card = cardStep(order, from, step);
    if (!card) return;
    setFocusCard(card.id);
    setNode(card.session ?? LEAD_NODE);
  };
  const nextCard = (from?: string) => moveCard(1, from ?? focusCard);
  const openNode = (id: number) => {
    setFocusCard(null);
    setNode(id);
  };

  // A job stored before SKY-1056 has no artifact and keeps the screen as before.
  const artifact = job.artifact ?? null;
  const k = job.round;
  const survived = hardeningSurvived(job);
  const summary: Record<string, string | null> = {
    clean_stop: t("submit.v2.harden.clean", { k }),
    budget_stop: t("submit.v2.harden.budget", { k, m: job.fixed_count }),
    done: survived
      ? t("submit.v2.harden.done", { n: survived, m: job.fixed_count, s: job.suite_count })
      : t("submit.v2.harden.clean", { k }),
    rejected: t("submit.v2.harden.rejected"),
  };

  return (
    <div
      className={cn(
        "mx-auto w-full max-w-5xl space-y-5 py-2",
        drawerNode !== null && "lg:max-w-none lg:pe-[31rem]",
      )}
    >
      <LiveBar job={job} h={h} t={t} usd={usd} />
      {(job.status === "preflight" || job.status === "running") && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Spinner className="size-4" />
          {t(
            job.status === "preflight"
              ? "submit.v2.harden.preflight"
              : redrafting
                ? "submit.v2.harden.fix.redrafting"
                : "submit.v2.harden.running",
          )}
        </p>
      )}
      <WaitProgress
        wait={preflight ? preflightWait : workWait}
        label={
          job.status === "preflight"
            ? msg("submit.v2.harden.preflight_short")
            : t("submit.v2.harden.round", { k: liveRoundIndex(job), n: job.rounds })
        }
      />
      {job.status === "preflight_failed" && (
        <section className="space-y-2">
          <h4 className="text-base font-semibold">{t("submit.v2.harden.preflight_failed")}</h4>
          <ul className="list-disc space-y-1 ps-5 text-sm">
            {job.preflight_failures.map((f, i) => (
              <li key={i}>{f}</li>
            ))}
          </ul>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={onBack}>
              <ArrowLeft className="rtl:rotate-180" aria-hidden />
              {t("submit.v2.harden.back_to_editor")}
            </Button>
            <Button variant="ghost" disabled={h.busy} onClick={() => void h.retry()}>
              {t("submit.v2.harden.retry")}
            </Button>
          </div>
        </section>
      )}
      {reviewing && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">{t("submit.v2.harden.review.hint")}</span>
          {pending.length > 0 && (
            <Button size="sm" variant="outline" onClick={() => nextCard()}>
              {t("submit.v2.harden.drawer.to_review", { n: pending.length })}
            </Button>
          )}
        </div>
      )}
      {rounds.length > 1 && (
        <div
          role="group"
          aria-label={t("submit.v2.harden.rounds")}
          className="flex flex-wrap gap-1.5"
        >
          {rounds.map((r) => (
            <Button
              key={r.index}
              size="sm"
              variant={r.index === round.index ? "secondary" : "ghost"}
              aria-pressed={r.index === round.index}
              onClick={() => {
                setPicked(r.index === latest.index ? null : r.index);
                setNode(null);
              }}
            >
              {t("submit.v2.harden.round_tab", { k: r.index })}
            </Button>
          ))}
        </div>
      )}
      {active && drawerNode === null && pending.length > 0 && <CardKeys onStep={moveCard} />}
      {(rounds.length > 0 || job.status === "running") && (
        <HardenTree
          round={round}
          job={job}
          selected={drawerNode}
          noise={round.index === latest.index ? (job.noise ?? null) : null}
          onOpen={openNode}
          t={t}
        />
      )}
      {job.status === "waiting_fix" && lastRound?.fix && (
        <FixPanel fix={lastRound.fix} h={h} bar={artifact !== null} t={t} />
      )}
      {(job.status === "failed" || job.status === "stale") && (
        <section className="space-y-2">
          <h4 className="text-base font-semibold">
            {t(job.status === "stale" ? "submit.v2.harden.stale_title" : "submit.v2.harden.failed")}
          </h4>
          {job.status === "stale" ? (
            <p className="text-sm">{t("submit.v2.harden.stale")}</p>
          ) : (
            job.error && <p className="text-sm">{t(hardeningErrorKey(job.error))}</p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button disabled={h.busy} onClick={() => void h.retry()}>
              {t("submit.v2.harden.retry")}
            </Button>
            <Button variant="ghost" onClick={next}>
              {t("submit.v2.harden.continue")}
            </Button>
          </div>
        </section>
      )}
      {summary[job.status] && (
        <section className="space-y-3">
          <p className="flex items-center gap-2 text-sm">
            <ShieldCheck className="size-4" aria-hidden />
            {summary[job.status]}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button onClick={next}>{t("submit.v2.harden.continue")}</Button>
            {job.status === "rejected" && (
              <Button variant="ghost" disabled={h.busy} onClick={() => void h.retry()}>
                {t("submit.v2.harden.retry")}
              </Button>
            )}
          </div>
        </section>
      )}
      {drawerNode !== null &&
        portal(
          <HardenSessionDrawer
            node={drawerNode}
            round={round}
            canReview={reviewing}
            busy={h.busy}
            toReview={pending.length}
            focusCard={focusCard}
            onFocusCard={setFocusCard}
            onVerdict={(id, confirmed) => void h.verdict(id, confirmed)}
            onNextCard={nextCard}
            onClose={close}
            artifact={artifact}
            t={t}
          />,
        )}
    </div>
  );
}
