"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { runHref, type ApiSource } from "@/shared/lib/api-route";
import { toast } from "react-toastify";
import {
  ArrowRight,
  CalendarBlank,
  CaretDown,
  Check,
  Eye,
  Hourglass,
  type Icon,
  LinkSimple,
  MinusCircle,
  Pause,
  Play,
  Repeat,
  TrendUp,
  Trophy,
  Warning,
  X,
  XCircle,
} from "@/shared/ui/icons";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone, IconBone, IconButtonBone, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { Button } from "@/shared/ui/primitives/button";
import { Card, CardContent } from "@/shared/ui/primitives/card";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Switch } from "@/shared/ui/primitives/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { EmptyState } from "@/shared/ui/empty-state";
import { formatBlackboxScore, scoreDecimals } from "@/shared/lib/formatters";
import { tI18n } from "@/shared/lib/i18n";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { scheduleShows, type ScheduleShows } from "@/shared/lib/schedule-state";
import { userErrorMessage } from "@/shared/lib/user-error";
import {
  deleteContinuous,
  enableContinuous,
  getContinuousState,
  reviewContinuousCycle,
  runContinuousNow,
  setContinuousPaused,
  updateContinuousSchedule,
  type ConnectorProvider,
} from "@/shared/lib/api";
import { providerMeta, useConnectors } from "@/features/connectors";
import type {
  ContinuousCycle,
  ContinuousPermitted,
  ContinuousPlan,
  ContinuousState,
} from "@/shared/types/continuous";
import { modelProviderSlug } from "@/shared/lib/model-provider";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { cn } from "@/shared/lib/utils";
import { useWait } from "@/shared/hooks/use-wait";
import {
  canReview,
  cycleTone,
  enableProblem,
  gainIsBetter,
  modelChanges,
  modelLabels,
  refreshDelayMs,
  scoreGain,
  type CycleTone,
} from "../lib/continuous";
import { describeSchedule, formatWhen } from "@/shared/ui/schedule/schedule-editor";
import {
  ActionBone,
  DeleteButton,
  RunNowButton,
  ScheduleLoadError,
  ScheduleNote,
  ScheduleState,
  ScheduleStateBone,
  ScheduleTimes,
  SettingRow,
  SettingRowBone,
  StatusLabel,
} from "@/shared/ui/schedule/schedule-parts";
import { checkWords } from "../lib/check-words";
import { rememberRunShape, useRunShapeHint, type RunShape } from "../lib/run-kind-hint";
import { ScheduledRunSetup } from "./ScheduledRunSetup";

const STATUS_KEYS: Record<ContinuousCycle["status"], MessageKey> = {
  checking: "continuous_tab.cycle.checking",
  skipped: "continuous_tab.cycle.skipped",
  failed: "continuous_tab.cycle.failed",
  paused: "continuous_tab.cycle.paused",
  optimizing: "continuous_tab.cycle.optimizing",
  regressed: "continuous_tab.cycle.regressed",
  awaiting_review: "continuous_tab.cycle.awaiting_review",
  approved: "continuous_tab.cycle.approved",
  rejected: "continuous_tab.cycle.rejected",
};

// "checking" and unknown states show the spinner.
const STATUS_ICONS: Partial<Record<ContinuousCycle["status"], Icon>> = {
  skipped: MinusCircle,
  failed: XCircle,
  paused: Pause,
  optimizing: Play,
  regressed: Warning,
  awaiting_review: Hourglass,
  approved: Check,
  rejected: X,
};

const TONE_CLASS: Record<CycleTone, string> = {
  good: "border-[var(--success-border)] bg-[var(--success-dim)] text-[var(--success)]",
  warn: "border-[var(--warning-border)] bg-[var(--warning-dim)] text-[var(--warning)]",
  bad: "border-[var(--danger-border)] bg-[var(--danger-dim)] text-[var(--danger)]",
  muted: "border-border/60 bg-muted text-muted-foreground",
  busy: "border-primary/30 bg-primary/10 text-primary",
};

const PAUSE_KEYS: Partial<Record<NonNullable<ContinuousPlan["pause_reason"]>, MessageKey>> = {
  user: "continuous_tab.paused.user",
  allowance: "continuous_tab.paused.allowance",
  funds: "continuous_tab.paused.funds",
  failing: "continuous_tab.paused.failing",
};

// Why a one-time check ended without a result; the switch starts it again.
const END_KEYS: Partial<Record<NonNullable<ContinuousPlan["pause_reason"]>, MessageKey>> = {
  missed: "schedule.ended.missed",
  check_failed: "chat_schedule.reason.failed",
  allowance: "schedule.ended.allowance",
  funds: "schedule.ended.balance",
};

type PlanShows = ScheduleShows<NonNullable<ContinuousPlan["pause_reason"]>>;

const LABEL_KEYS: Record<PlanShows["label"], MessageKey> = {
  running: "chat_schedule.running",
  active: "continuous_tab.status.active",
  paused: "continuous_tab.status.paused",
  ended: "chat_schedule.status.ended",
  completed: "continuous_tab.status.completed",
  waiting: "continuous_tab.status.waiting",
  not_started: "continuous_tab.status.ended",
};

function planShows(plan: ContinuousPlan): PlanShows {
  const open = (...kinds: Array<ContinuousCycle["status"]>) =>
    plan.cycles.some((cycle) => kinds.includes(cycle.status));
  return scheduleShows({
    kind: "optimization",
    status: plan.status,
    reason: plan.pause_reason,
    // A one-time plan has no next time until its run has a result.
    running:
      open("checking", "optimizing") || (plan.status === "active" && !plan.next_check_at),
    waits: open("awaiting_review"),
  });
}

const CHANGE_KEYS: Record<string, MessageKey> = {
  task_model: "continuous_tab.permit.task_model",
  reflection_model: "continuous_tab.permit.reflection_model",
};

/** Which of the tab's shapes a loaded state takes, for its next skeleton. */
function tabShape({ plan, eligible }: ContinuousState): RunShape["continuous"] {
  if (!plan) return eligible ? "off" : "message";
  const { label } = planShows(plan);
  return label === "waiting" || label === "not_started" ? "message" : "plan";
}

type Act = (run: () => Promise<ContinuousPlan>, success?: MessageKey) => Promise<void>;
type Remove = () => Promise<void>;

function errorText(err: unknown): string {
  return userErrorMessage(err, msg("continuous_tab.action_failed"));
}

/**
 * Continuous optimization of a successful repository run: enable a plan, see
 * the next check, pause or resume it, and review each cycle. A cycle re-runs
 * the repository from the current best version with a better model. A check
 * that finds no better model starts no run and is left out of the history. A
 * candidate becomes the incumbent only when the owner approves it.
 */
export function ContinuousTab(props: ContinuousTabProps) {
  const [attempt, setAttempt] = useState(0);
  // Another optimization and a new try start from nothing: no old plan and no old error stays.
  return (
    <ContinuousPanel
      key={`${props.source ?? ""}:${props.optimizationId}:${attempt}`}
      {...props}
      reload={() => setAttempt((count) => count + 1)}
    />
  );
}

interface ContinuousTabProps {
  optimizationId: string;
  source?: ApiSource;
  minimize?: boolean;
}

function ContinuousPanel({
  optimizationId,
  source,
  minimize = false,
  reload,
}: ContinuousTabProps & { reload: () => void }) {
  const [state, setState] = useState<ContinuousState | null>(null);
  const [turnedOn, setTurnedOn] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [busy, setBusy] = useState(false);
  const shapeHint = useRunShapeHint(optimizationId)?.continuous;
  const wait = useWait({ key: "run-plan", active: !state && !loadError, failed: loadError });

  useEffect(() => {
    if (state) rememberRunShape(optimizationId, { continuous: tabShape(state) });
  }, [optimizationId, state]);

  useEffect(() => {
    let cancelled = false;
    getContinuousState(optimizationId, source)
      .then((next) => {
        if (!cancelled) setState(next);
      })
      .catch(() => {
        if (!cancelled) setLoadError(true);
      });
    return () => {
      cancelled = true;
    };
  }, [optimizationId, source]);

  useEffect(() => {
    const delay = state?.plan ? refreshDelayMs(state.plan, Date.now()) : null;
    if (delay === null) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      getContinuousState(optimizationId, source)
        .then((next) => {
          if (!cancelled) setState(next);
        })
        // A failed refresh keeps what is shown and, as a new state, schedules the next try.
        .catch(() => {
          if (!cancelled) setState((prev) => (prev ? { ...prev } : prev));
        });
    }, delay);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [state, optimizationId, source]);

  const act: Act = async (run, success) => {
    setBusy(true);
    try {
      const plan = await run();
      if (success) toast.success(msg(success));
      // A new plan flags its runs as automations in the sidebar.
      if (!state?.plan) window.dispatchEvent(new Event("optimizations-changed"));
      setState({ plan, eligible: true });
    } catch (err) {
      toast.error(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const remove: Remove = async () => {
    if (!state?.plan) return;
    setBusy(true);
    try {
      await deleteContinuous(state.plan.id, source);
      toast.success(msg("continuous_tab.toast.deleted"));
      rememberRunShape(optimizationId, { continuous: "off" });
      window.dispatchEvent(new Event("optimizations-changed"));
      reload();
    } catch (err) {
      toast.error(errorText(err));
      setBusy(false);
    }
  };

  if (loadError) {
    return <ScheduleLoadError text={msg("continuous_tab.load_error")} onRetry={reload} />;
  }
  if (!state) {
    return (
      <div className="relative">
        <SkeletonStatus>
          {shapeHint === "message" ? (
            <EmptyState
              icon={IconBone}
              title={<TextBone>{msg("continuous_tab.not_eligible.title")}</TextBone>}
            >
              <Bone className="h-3.5 w-64 max-w-full" />
            </EmptyState>
          ) : (
            <PlanBone on={shapeHint === "plan"} />
          )}
        </SkeletonStatus>
        <WaitProgress floating wait={wait} label={msg("share.loading")} />
      </div>
    );
  }
  if (!state.plan) {
    if (!state.eligible) {
      const noTestSplit = state.held_out === false;
      return (
        <EmptyState
          icon={Repeat}
          title={msg(
            noTestSplit
              ? "continuous_tab.no_test_split.title"
              : "continuous_tab.not_eligible.title",
          )}
          description={msg(
            noTestSplit
              ? "continuous_tab.no_test_split.description"
              : "continuous_tab.not_eligible.description",
          )}
        />
      );
    }
    return (
      <Card className="mt-4 overflow-hidden py-0">
        <CardContent className="divide-y divide-border/50 p-0">
          <div className="p-5 sm:p-6">
            <ScheduleState
              tone="muted"
              label={msg(turnedOn ? "continuous_tab.status.setup" : "continuous_tab.status.off")}
              hint={msg(turnedOn ? "continuous_tab.setup_hint" : "continuous_tab.off_hint")}
            >
              <Switch
                checked={turnedOn}
                disabled={busy}
                onCheckedChange={setTurnedOn}
                aria-label={msg("continuous_tab.toggle")}
              />
            </ScheduleState>
          </div>
          {turnedOn && (
            <ScheduledRunSetup
              busy={busy}
              idPrefix="continuous-schedule"
              finishLabel="continuous_tab.walk.start"
              onFinish={(body) =>
                act(() => enableContinuous(optimizationId, body, source), "continuous_tab.toast.enabled")
              }
            />
          )}
        </CardContent>
      </Card>
    );
  }
  const shows = planShows(state.plan);
  if (shows.label === "waiting" || shows.label === "not_started") {
    return <NotStartedView plan={state.plan} label={shows.label} busy={busy} remove={remove} />;
  }
  return (
    <PlanView
      plan={state.plan}
      shows={shows}
      busy={busy}
      act={act}
      remove={remove}
      source={source}
      minimize={minimize}
    />
  );
}

/** The bones of the tab: the switch alone, or all of a plan that is on. */
function PlanBone({ on }: { on: boolean }) {
  return (
    <Card className="mt-4 overflow-hidden py-0">
      <CardContent className="divide-y divide-border/50 p-0">
        <div className="p-5 sm:p-6">
          <ScheduleStateBone
            label={msg(on ? "continuous_tab.status.active" : "continuous_tab.status.off")}
            runNow={on}
          />
        </div>
        {on && (
          <>
            <dl className="divide-y divide-border/50">
              <SettingRowBone label={checkWords().label} />
              <SettingRow
                icon={IconBone}
                label={<TextBone>{msg("continuous_tab.version_label")}</TextBone>}
              >
                <span className="inline-flex items-center gap-1.5 text-sm font-medium">
                  <Skeleton width="18rem" />
                  <IconButtonBone />
                </span>
              </SettingRow>
            </dl>
            <div className="flex items-center gap-2 bg-muted/30 px-5 py-4 sm:px-6">
              <IconBone />
              <SectionTitle>
                <TextBone>{msg("continuous_tab.history")}</TextBone>
              </SectionTitle>
              <span className="text-xs tabular-nums">
                <TextBone>0</TextBone>
              </span>
            </div>
            <div className="flex flex-wrap items-center px-5 py-3 sm:px-6">
              <ActionBone label={msg("continuous_tab.delete")} />
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  // The global h3 size is unlayered and outranks a plain utility, so the size is forced here.
  return <h3 className="text-sm! leading-6! font-semibold!">{children}</h3>;
}

/**
 * A plan set up in the submit wizard before its first run finished: it
 * waits for that run, or ended because the run did not succeed.
 */
function NotStartedView({
  plan,
  label,
  busy,
  remove,
}: {
  plan: ContinuousPlan;
  label: "waiting" | "not_started";
  busy: boolean;
  remove: Remove;
}) {
  return (
    <Card className="mt-4 overflow-hidden py-0">
      <CardContent className="divide-y divide-border/50 p-0">
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4 p-5 sm:p-6">
          <div className="min-w-0 space-y-1">
            <StatusLabel tone="muted">
              {msg(LABEL_KEYS[label])}
            </StatusLabel>
            <p className="max-w-prose text-lg font-semibold">
              {msg(
                label === "waiting"
                  ? "continuous_tab.waiting.description"
                  : plan.pause_reason === "no_test_split"
                    ? "continuous_tab.no_test_split.description"
                    : "continuous_tab.ended.description",
              )}
            </p>
          </div>
          <DeleteButton
            busy={busy}
            note={msg("continuous_tab.delete.note")}
            onDelete={() => void remove()}
          />
        </div>
        <dl>
          <SettingRow icon={CalendarBlank} label={msg("continuous_tab.schedule.label")}>
            <p className="text-sm font-medium">{describeSchedule(plan.schedule)}</p>
          </SettingRow>
        </dl>
      </CardContent>
    </Card>
  );
}

function PlanView({ plan, shows, busy, act, remove, source, minimize }: {
  plan: ContinuousPlan;
  shows: PlanShows;
  busy: boolean;
  act: Act;
  remove: Remove;
  source?: ApiSource;
  minimize: boolean;
}) {
  const [historyOpen, setHistoryOpen] = useState(false);
  const pending = plan.cycles.filter(canReview);
  // A loop's end is the only "expired", and a plan is no loop.
  // One precision for the whole history, so its scores line up.
  const decimals = scoreDecimals(
    plan.cycles.flatMap((cycle) => [cycle.incumbent_score, cycle.candidate_score]),
  );
  const why = shows.why === "expired" ? null : shows.why;
  const noteKey = why && (plan.status === "ended" ? END_KEYS : PAUSE_KEYS)[why];
  return (
    <Card className="mt-4 overflow-hidden py-0">
      <CardContent className="divide-y divide-border/50 p-0">
        {pending.map((cycle) => (
          <ReviewCard
            key={cycle.id}
            plan={plan}
            cycle={cycle}
            busy={busy}
            act={act}
            source={source}
            minimize={minimize}
            decimals={decimals}
          />
        ))}

        <div className="space-y-2 p-5 sm:p-6">
          <ScheduleState
            tone={shows.live ? "success" : "muted"}
            label={msg(LABEL_KEYS[shows.label])}
            hint={
              shows.next && plan.next_check_at
                ? formatMsg("continuous_tab.next_check_on", {
                    when: formatWhen(plan.next_check_at),
                  })
                : null
            }
          >
            <span className="flex shrink-0 items-center gap-2">
              <RunNowButton
                disabled={busy || !shows.runNow}
                onRun={() =>
                  void act(() => runContinuousNow(plan.id, source), "continuous_tab.toast.run_now")
                }
              />
              {shows.toggle && (
                <Switch
                  checked={shows.toggle === "on"}
                  disabled={busy}
                  onCheckedChange={(on) =>
                    act(
                      () => setContinuousPaused(plan.id, !on, source),
                      on ? "continuous_tab.toast.resumed" : "continuous_tab.toast.paused",
                    )
                  }
                  aria-label={msg("continuous_tab.toggle")}
                />
              )}
            </span>
          </ScheduleState>
          {noteKey && <ScheduleNote>{msg(noteKey)}</ScheduleNote>}
        </div>

        <dl className="divide-y divide-border/50">
          <ScheduleTimes
            words={checkWords()}
            text={describeSchedule(plan.schedule)}
            rule={plan.schedule}
            busy={busy}
            idPrefix="continuous-edit"
            onSave={(rule, close) =>
              void act(async () => {
                const next = await updateContinuousSchedule(plan.id, rule, source);
                close();
                return next;
              }, "continuous_tab.toast.schedule_saved")
            }
          />

          <SettingRow icon={Trophy} label={msg("continuous_tab.version_label")}>
            <span className="inline-flex items-center gap-1.5 text-sm font-medium">
              <bdi className="font-mono text-[0.8125rem] break-all">
                {plan.incumbent_optimization_id}
              </bdi>
              <RunLink id={plan.incumbent_optimization_id} source={source} />
            </span>
          </SettingRow>
        </dl>

        <section className="bg-muted/30">
          <button
            type="button"
            aria-expanded={historyOpen}
            onClick={() => setHistoryOpen((open) => !open)}
            aria-controls="continuous-history"
            className="flex w-full items-center gap-2 px-5 py-4 text-start transition-colors hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:px-6"
          >
            <CaretDown
              aria-hidden
              className={cn(
                "size-4 text-muted-foreground transition-transform duration-200 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none",
                !historyOpen && "-rotate-90 rtl:rotate-90",
              )}
            />
            <SectionTitle>{msg("continuous_tab.history")}</SectionTitle>
            <span className="text-xs text-muted-foreground tabular-nums">{plan.cycles.length}</span>
          </button>
          {/* The rows stay mounted so the list can open by height; inert keeps them out of tab order while shut. */}
          <div
            id="continuous-history"
            inert={!historyOpen}
            className={cn(
              "grid transition-[grid-template-rows,opacity] duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none",
              historyOpen ? "grid-rows-[1fr] opacity-100" : "grid-rows-[0fr] opacity-0",
            )}
          >
            <div className="min-h-0 overflow-hidden">
              {plan.cycles.length === 0 ? (
                <p className="px-5 pb-5 text-sm text-muted-foreground sm:px-6">
                  {msg("continuous_tab.history_empty")}
                </p>
              ) : (
                <ol className="divide-y divide-border/50 border-t border-border/50">
                  {plan.cycles.map((cycle) => (
                    <CycleRow
                      key={cycle.id}
                      cycle={cycle}
                      source={source}
                      minimize={minimize}
                      decimals={decimals}
                    />
                  ))}
                </ol>
              )}
            </div>
          </div>
        </section>

        <div className="flex flex-wrap items-center px-5 py-3 sm:px-6">
          <DeleteButton
            busy={busy}
            note={msg("continuous_tab.delete.note")}
            onDelete={() => void remove()}
          />
        </div>
      </CardContent>
    </Card>
  );
}

/** An icon link to a run, named by its tooltip. */
function RunLink({ id, source }: { id: string; source?: ApiSource }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="ghost" size="icon-sm" asChild aria-label={msg("continuous_tab.open_run")}>
          <Link href={runHref(id, source)}>
            <LinkSimple className="size-4" aria-hidden />
          </Link>
        </Button>
      </TooltipTrigger>
      <TooltipContent>{msg("continuous_tab.open_run")}</TooltipContent>
    </Tooltip>
  );
}

/** Why a check ended as it did, and the models it swapped from their old names to their new ones. */
function CycleChanges({ cycle }: { cycle: ContinuousCycle }) {
  const changes = modelChanges(cycle);
  const reason = cycle.detail_code ? tI18n(cycle.detail_code, cycle.detail_params) : null;
  if (changes.length === 0 && !reason) return null;
  return (
    <Popover>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label={msg("continuous_tab.details")}>
              <Eye className="size-4" aria-hidden />
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>{msg("continuous_tab.details")}</TooltipContent>
      </Tooltip>
      <PopoverContent
        align="end"
        className="w-auto max-w-[min(28rem,calc(100vw-2rem))] min-w-64 p-0 text-sm"
      >
        {reason && <p className="px-4 py-3 leading-relaxed">{reason}</p>}
        {changes.length > 0 && (
          <dl className="space-y-3 border-border/60 px-4 py-3 [p+&]:border-t">
            {changes.map(({ role, from, to }) => {
              const [fromLabel, toLabel] = modelLabels(from, to);
              return (
                <div key={role} className="space-y-1">
                  <dt className="text-xs text-muted-foreground">
                    {CHANGE_KEYS[role] ? msg(CHANGE_KEYS[role]) : role}
                  </dt>
                  <dd className="flex min-w-0 items-center gap-2 font-medium whitespace-nowrap">
                    {from && (
                      <>
                        <ModelName id={from} label={fromLabel!} muted />
                        <ArrowRight
                          aria-hidden
                          className="size-3.5 shrink-0 text-muted-foreground rtl:-scale-x-100"
                        />
                      </>
                    )}
                    <ModelName id={to} label={toLabel} />
                  </dd>
                </div>
              );
            })}
          </dl>
        )}
      </PopoverContent>
    </Popover>
  );
}

/** A model's short name after its company's logo; the full id shows on hover. */
function ModelName({ id, label, muted }: { id: string; label: string; muted?: boolean }) {
  return (
    <span className={cn("flex min-w-0 items-center gap-1.5", muted && "text-muted-foreground")}>
      <span className={cn("inline-flex shrink-0", muted && "opacity-50")}>
        <ProviderLogo slug={modelProviderSlug(id)} size={16} />
      </span>
      <bdi title={id} className="truncate">
        {label}
      </bdi>
    </span>
  );
}

function ScoreChange({
  cycle,
  size,
  minimize,
  decimals,
}: {
  cycle: ContinuousCycle;
  size: "lg" | "sm";
  minimize: boolean;
  decimals: number;
}) {
  const gain = scoreGain(cycle, decimals);
  if (gain == null) return null;
  const incumbent = formatBlackboxScore(cycle.incumbent_score, decimals);
  const candidate = formatBlackboxScore(cycle.candidate_score, decimals);
  return (
    <span
      className={cn(
        "inline-flex items-center gap-2 tabular-nums",
        size === "lg" ? "text-xl font-semibold" : "text-sm font-medium",
      )}
    >
      <span className="sr-only">
        {formatMsg("continuous_tab.scores", { incumbent, candidate })}
      </span>
      <span aria-hidden className="font-medium text-muted-foreground">
        {incumbent}
      </span>
      <ArrowRight aria-hidden className="size-4 text-muted-foreground rtl:-scale-x-100" />
      <span aria-hidden>{candidate}</span>
      {gain !== 0 && (
        <span
          dir="ltr"
          className={cn(
            "text-sm font-medium",
            gainIsBetter(gain, minimize) ? "text-[var(--success)]" : "text-[var(--danger)]",
          )}
        >
          {gain > 0 ? "+" : "−"}
          {formatBlackboxScore(Math.abs(gain), decimals)}
        </span>
      )}
    </span>
  );
}

function ReviewCard({
  plan,
  cycle,
  busy,
  act,
  source,
  minimize,
  decimals,
}: {
  plan: ContinuousPlan;
  cycle: ContinuousCycle;
  busy: boolean;
  act: Act;
  source?: ApiSource;
  minimize: boolean;
  decimals: number;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3 bg-primary/[0.05] p-5 animate-in fade-in-0 slide-in-from-top-2 [animation-duration:400ms] [animation-timing-function:cubic-bezier(0.16,1,0.3,1)] motion-reduce:animate-none sm:p-6">
      {/* Sized like the scores beside it; the global h3 size outranks a plain utility. */}
      <h3 className="flex items-center gap-2.5 text-lg! leading-7! font-semibold tracking-tight">
        <TrendUp className="size-5 shrink-0 text-primary rtl:-scale-x-100" aria-hidden />
        {msg("continuous_tab.review.title")}
      </h3>
      <div className="flex flex-wrap items-center gap-2">
        <ScoreChange cycle={cycle} size="lg" minimize={minimize} decimals={decimals} />
        <span className="flex items-center">
          <CycleChanges cycle={cycle} />
          {cycle.optimization_id && <RunLink id={cycle.optimization_id} source={source} />}
        </span>
        <span className="flex gap-2 ps-2">
          <Button
            size="icon-sm" className="text-muted-foreground hover:text-foreground"
            variant="ghost"
            aria-label={msg("continuous_tab.reject")}
            disabled={busy}
            onClick={() =>
              act(
                () => reviewContinuousCycle(plan.id, cycle.id, false, source),
                "continuous_tab.toast.rejected",
              )
            }
          >
            <X className="size-4" aria-hidden />
          </Button>
          <Button
            size="icon-sm"
            aria-label={msg("continuous_tab.approve")}
            disabled={busy}
            onClick={() =>
              act(
                () => reviewContinuousCycle(plan.id, cycle.id, true, source),
                "continuous_tab.toast.approved",
              )
            }
          >
            <Check className="size-4" aria-hidden />
          </Button>
        </span>
      </div>
    </div>
  );
}

function CycleRow({
  cycle,
  source,
  minimize,
  decimals,
}: {
  cycle: ContinuousCycle;
  source?: ApiSource;
  minimize: boolean;
  decimals: number;
}) {
  const StatusIcon = STATUS_ICONS[cycle.status];
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1.5 px-5 py-2.5 sm:grid-cols-[8.5rem_9rem_minmax(0,1fr)_auto] sm:px-6">
      <span
        className={cn(
          "flex w-fit items-center gap-1 border py-0.5 ps-1.5 pe-2 text-xs font-medium",
          TONE_CLASS[cycleTone(cycle.status)],
        )}
      >
        {StatusIcon ? <StatusIcon className="size-3.5" aria-hidden /> : <Spinner now className="size-3.5" />}
        {msg(STATUS_KEYS[cycle.status] ?? "continuous_tab.cycle.checking")}
      </span>
      <span className="col-start-1 text-xs text-muted-foreground tabular-nums sm:col-start-auto">
        {formatWhen(cycle.created_at)}
      </span>
      <span className="col-start-1 min-w-0 sm:col-start-auto">
        <ScoreChange cycle={cycle} size="sm" minimize={minimize} decimals={decimals} />
      </span>
      <span className="col-start-2 row-span-3 row-start-1 flex items-center sm:col-start-auto sm:row-span-1 sm:row-start-auto">
        <CycleChanges cycle={cycle} />
        {cycle.optimization_id && <RunLink id={cycle.optimization_id} source={source} />}
      </span>
    </li>
  );
}
