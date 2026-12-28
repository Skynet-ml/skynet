"use client";

import { Spinner } from "@/shared/ui/spinner";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { motion } from "motion/react";
import { toast } from "react-toastify";

import { useWizardStateOptional } from "@/features/agent-panel";
import { ChatSetupContext } from "@/features/artifacts";
import { useAddFundsAction } from "@/features/billing";
import { useSettingsActions } from "@/features/settings";
import { ascentTomlDiagnosticLines, checkAscentToml } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { LoadingState } from "@/shared/ui/loading-state";
import { Button } from "@/shared/ui/primitives/button";
import { WaitProgress, waitText } from "@/shared/ui/wait-progress";

import { slideVariants } from "../../constants";
import { ExecutionBudgetProvider } from "../../hooks/use-execution-budget";
import { WizardV2Provider, useWizardV2Shell, v2Text } from "../../hooks/use-unified-wizard";
import {
  budgetContinueBlock,
  limitHoldsContinue,
  metricStepHeld,
  type BudgetShortfall,
} from "../../lib/budget-limit";
import { contractMissing } from "../../lib/repo-run";
import {
  WIZARD_SCREEN_KEY,
  keepSessionValue,
  readSessionValue,
  reopenedPage,
} from "../../lib/session-state";
import { draftReadOnly } from "../../lib/setup-draft-sync";
import { stepPages } from "../../lib/wizard-pages";
import {
  WIZARD_V2_STEPS,
  objectiveIssue,
  repoCheckIssue,
  type WizardStepId,
} from "../../lib/wizard-v2";
import { closedSetupScreen, setupSummaryOf } from "../../lib/setup-summary";
import { WIZARD_STAGE, canMoveForward } from "../../lib/wizard-steps";
import { watchToastClearance } from "../../lib/toast-clearance";
import { SubmitNav } from "../SubmitNav";
import { SubmitSplash } from "../SubmitSplash";
import { SubmitStepper } from "../SubmitStepper";
import { belowFloorMessage, limitAboveBalanceMessage, shortBalanceMessage } from "../TotalBudgetCard";
import { shortfallToast } from "./shortfall-toast";
import { InputsStep } from "./InputsStep";
import { MetricStep } from "./MetricStep";
import { OptimizerStep } from "./OptimizerStep";
import { TaskStep } from "./TaskStep";
import { FieldRefusalContext, type FieldRefusal } from "./field-refusal";

const STEP_VIEWS: Record<WizardStepId, (page: number, back: () => void, pane: boolean) => ReactNode> = {
  task: (page) => <TaskStep page={page} />,
  inputs: () => <InputsStep />,
  optimizer: (page) => <OptimizerStep page={page} />,
  metric: (page, back, pane) => <MetricStep page={page} onBack={back} pane={pane} />,
};

const FIRST_PAGES: Record<WizardStepId, number> = { task: 0, inputs: 0, optimizer: 0, metric: 0 };

// The screens that set the spending limit, as `budgetContinueBlock` knows them.
const LIMIT_SCREENS = ["budget"] as const;

// One toast per shortfall, however often Continue is pressed.
const SHORTFALL_TOAST_ID = "submit-budget-shortfall";
const OBJECTIVE_TOAST_ID = "submit-objective-empty";
// A stalled check must not hold Continue silently; the timeout shows a toast.
const SETUP_CHECK_TIMEOUT_MS = 15_000;
const SETUP_CHECK_TOAST_ID = "submit-setup-check";
const SETUP_WARNINGS_TOAST_ID = "submit-setup-warnings";
const ASCENT_TOML = "ascent.toml";

// A second press shows its own text in place of the first one's, not a second toast.
// An undefined autoClose takes the container's default, also on an update.
function setupToast(
  text: string,
  id = SETUP_CHECK_TOAST_ID,
  show = toast.error,
  autoClose?: false,
) {
  // A check can give many diagnostics, one on each line of the text (SKY-763).
  const render = <span className="whitespace-pre-line">{text}</span>;
  if (toast.isActive(id)) toast.update(id, { render, autoClose });
  else show(render, { toastId: id, autoClose });
}

function shortfallMessage(shortfall: BudgetShortfall): string {
  if (shortfall.kind === "balance") return shortBalanceMessage(shortfall.needed);
  if (shortfall.kind === "above_balance") return limitAboveBalanceMessage(shortfall.needed);
  return belowFloorMessage(shortfall.needed);
}

// Arrow keys page the wizard only when they have no job where focus sits:
// fields, editors, radio groups, tabs, menus and open dialogs keep them.
const ARROW_OWNERS =
  'input, textarea, select, [contenteditable="true"], .cm-editor, [role="radio"], [role="radiogroup"], [role="tab"], [role="slider"], [role="listbox"], [role="option"], [role="menu"], [role="menuitem"], [role="combobox"], [role="dialog"]';

function arrowsBelongElsewhere(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(ARROW_OWNERS) !== null;
}

const DRAFT_LINE =
  "flex shrink-0 items-center gap-3 rounded-md border border-border/60 bg-muted/40 px-3 py-1.5 text-sm";

/** A wait in the slim line. The time stays outside the status, so a screen reader does not hear each tick. */
function DraftWaitLine({
  wait,
  text,
  className,
}: {
  wait: Wait | null;
  text: string;
  className?: string;
}) {
  const shown = wait && waitText(wait);
  return (
    <div className={cn(DRAFT_LINE, className)}>
      <p role="status" className="flex min-w-0 flex-1 items-center gap-3">
        <Spinner size="sm" />
        {text}
      </p>
      {shown && (
        <span className="flex shrink-0 gap-2 text-xs tabular-nums text-muted-foreground">
          {shown.percent && <span>{shown.percent}</span>}
          <span>{shown.time}</span>
        </span>
      )}
    </div>
  );
}

/**
 * The slim line above a chat's setup: the agent writes, another tab edits
 * (with Take over), a newer draft waits (with Reload), the draft still
 * loads, or the run starts.
 */
export function SetupDraftBar({ startWait }: { startWait: Wait | null }) {
  const w = useWizardV2Shell();
  const { lock, agentWriting, conflict, syncing, saveFailed, reload, takeOver } = w.draft;
  // The first answer of the draft gives the lock, so a wait with no lock ended without the draft.
  const draftWait = useWait({ key: "submit-draft", active: syncing, failed: lock === null });
  const line = DRAFT_LINE;
  if (w.submitPhase === "sending")
    return <DraftWaitLine wait={startWait} text={msg("submit.setup_tab.starting")} />;
  if (conflict)
    return (
      <div role="alert" className={line}>
        <span className="min-w-0 flex-1">{msg("submit.setup_tab.conflict")}</span>
        <Button size="sm" variant="outline" onClick={reload}>
          {msg("submit.setup_tab.reload")}
        </Button>
      </div>
    );
  if (lock === "other")
    return (
      <div role="status" className={line}>
        <span className="min-w-0 flex-1">{msg("submit.setup_tab.other_tab")}</span>
        <Button size="sm" variant="outline" onClick={takeOver}>
          {msg("submit.setup_tab.take_over")}
        </Button>
      </div>
    );
  if (agentWriting)
    return (
      <p role="status" className={`${line} text-muted-foreground`}>
        <Spinner size="sm" />
        {msg("submit.setup_tab.agent_writing")}
      </p>
    );
  if (syncing)
    return (
      <DraftWaitLine
        wait={draftWait}
        text={msg("submit.setup_tab.loading")}
        className="text-muted-foreground"
      />
    );
  if (saveFailed)
    return (
      <p role="alert" className={line}>
        {msg("submit.setup_tab.save_failed")}
      </p>
    );
  return null;
}

/**
 * A phone on its side: the frame takes most of the page's padding and closer
 * gaps, so the card keeps room for its content above the buttons and the tab bar.
 */
const SHORT_PHONE =
  "[@media(max-width:767px)_and_(max-height:480px)]:-my-4 [@media(max-width:767px)_and_(max-height:480px)]:h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px)-1rem)] [@media(max-width:767px)_and_(max-height:480px)]:gap-2";

function UnifiedWizardFrame({ pane = false }: { pane?: boolean }) {
  const w = useWizardV2Shell();
  // In a chat, the fields wait while the draft loads, the agent or another tab holds it, or a newer one waits.
  const readOnly = pane && draftReadOnly(w.draft);
  const current = w.state.step;
  const index = WIZARD_STAGE[current];
  const { steps } = w;
  const position = steps.indexOf(current);
  // The slide direction follows the last move: forward slides one way, back the other.
  const [shownIndex, setShownIndex] = useState(index);
  const [direction, setDirection] = useState(1);
  if (shownIndex !== index) {
    setDirection(index > shownIndex ? 1 : -1);
    setShownIndex(index);
  }
  // Visited steps stay mounted (hidden while inactive) so going back never
  // drops the metric step's agent chat or the code editors' undo history.
  const [visited, setVisited] = useState<ReadonlySet<WizardStepId>>(() => new Set([current]));
  if (!visited.has(current)) setVisited(new Set([...visited, current]));
  // A step the flow skips (Guided's Optimizer) still mounts, hidden, once the
  // user is past it: its budget screen sets the run's starting spending limit.
  const mounted = (step: WizardStepId) =>
    visited.has(step) ||
    (!steps.includes(step) && WIZARD_STAGE[step] < WIZARD_STAGE[w.state.furthestStep]);
  const runDisabledReason = w.runBlockedReason ? v2Text(w.runBlockedReason, w.guided) : null;

  // Each step is a run of screens; the arrows walk them, then cross steps.
  // A reload reopens the screen it was left on, not just its step.
  const [pages, setPages] = useState(() =>
    w.restored
      ? {
          ...FIRST_PAGES,
          [current]: reopenedPage(stepPages(current, w.state), readSessionValue(WIZARD_SCREEN_KEY)),
        }
      : FIRST_PAGES,
  );
  const pageCount = stepPages(current, w.state).length;
  const page = Math.min(pages[current], pageCount - 1);
  const lastScreen = position === steps.length - 1 && page === pageCount - 1;
  const { goNext, goPrev, submitting } = w;
  const visibleScreen = stepPages(current, w.state)[page] ?? "";
  // The screen Continue shows next, the same way ``moveForward`` advances;
  // the screen agent names it when it continues (SKY-744).
  const nextStep = steps[position + 1];
  const nextScreen =
    page < pageCount - 1
      ? (stepPages(current, w.state)[page + 1] ?? null)
      : nextStep
        ? (stepPages(nextStep, w.state)[0] ?? null)
        : null;
  useEffect(() => keepSessionValue(WIZARD_SCREEN_KEY, visibleScreen), [visibleScreen]);
  // A Web run spends the linked account's balance, not the Mac's wallet; a
  // This Mac run spends neither (`balanceCents` is null).
  const { runFloor, budgetUncapped, maxCostCents, balanceCents: balance } = w;
  const floorCents = runFloor?.floorCents ?? null;
  // A run its limit or balance can't open would only fail at its first model
  // call, so Continue holds (the agent's too) on the screen that sets the
  // limit and on the last one before the metric step's editor and checks.
  const beforeMetric = steps[position + 1] === "metric" && page === pageCount - 1;
  // No screen past the Objective opens while it is blank: the user's and the agent's Continue hold.
  const objectiveHold = visibleScreen === "brief" ? objectiveIssue(w.state.task) : null;
  const shortfall = useMemo(
    () =>
      budgetContinueBlock(
        visibleScreen,
        floorCents,
        { uncapped: budgetUncapped, limit: maxCostCents, balance },
        beforeMetric,
      ),
    [visibleScreen, floorCents, budgetUncapped, maxCostCents, balance, beforeMetric],
  );
  // The stepper holds too: no step past a held Continue, and never the
  // metric step while the run can't start, from wherever the user stands.
  const metricHeld = useMemo(
    () =>
      metricStepHeld(
        floorCents,
        { uncapped: budgetUncapped, limit: maxCostCents, balance },
        w.costSettled,
        w.limitCleared,
      ),
    [floorCents, budgetUncapped, maxCostCents, balance, w.costSettled, w.limitCleared],
  );
  const { openTo } = useSettingsActions();
  const addFunds = useAddFundsAction();
  // The hook returns a new object each render; a ref keeps ``forward`` stable.
  const addFundsRef = useRef(addFunds);
  useLayoutEffect(() => {
    addFundsRef.current = addFunds;
  });
  const inputsOpen = canMoveForward(current, w.stepIssue("inputs"));
  // Until every model's one-call hold has loaded, the floor reads low and a
  // run the account can't fund would pass; a press made meanwhile waits.
  const pricing =
    !w.costSettled &&
    (beforeMetric || (LIMIT_SCREENS as readonly string[]).includes(visibleScreen));
  // The agent sets a repository and moves on in one turn, before the app's
  // check of it answers; its move waits for that answer, not a refusal.
  const repoChecking =
    repoCheckIssue(w.state.task.repo, w.repoCheck) === "submit.v2.repo.issue.checking";
  // ``agent``: the agent's own Continue started the wait, so the agent panel
  // keeps its move mark until the move lands.
  const [waitingOn, setWaitingOn] = useState<{ screen: string; agent: boolean } | null>(null);
  if (waitingOn !== null && waitingOn.screen !== visibleScreen) setWaitingOn(null);
  // The user's own press shows the error at the field; the agent's press must
  // not take the focus from the chat, so it keeps the toast.
  const [refusal, setRefusal] = useState<FieldRefusal | null>(null);
  if (refusal !== null && refusal.screen !== visibleScreen) setRefusal(null);
  // A repository run's ascent.toml must parse before the user leaves the
  // code screen. The server holds the agent's own moves on the same check.
  const setupText =
    visibleScreen === "metric" && w.state.task.repo
      ? (w.state.workspace.files[ASCENT_TOML] ?? "")
      : "";
  // Every new run needs a contract (SKY-693). Only a repository read that found
  // no file holds here. With no Changes pane, a read still loading, or a read
  // that failed or could not give text, the server decides.
  const repoBase = useWizardStateOptional()?.repoBase;
  const noContract =
    visibleScreen === "metric" &&
    !!w.state.task.repo &&
    contractMissing(setupText, repoBase?.get(ASCENT_TOML));
  const screenRef = useRef(visibleScreen);
  const setupTextRef = useRef(setupText);
  useLayoutEffect(() => {
    screenRef.current = visibleScreen;
    setupTextRef.current = setupText;
  });
  const checkingSetup = useRef(false);
  const [setupChecking, setSetupChecking] = useState(false);
  // Runs ``then`` only once the file on the code screen parses.
  const gateSetup = useCallback(
    (then: () => void) => {
      const withoutFile = () => {
        if (noContract) setupToast(msg("submit.setup_check.missing"));
        else then();
      };
      if (!setupText.trim()) {
        withoutFile();
        return;
      }
      if (checkingSetup.current) return;
      checkingSetup.current = true;
      setSetupChecking(true);
      const screen = visibleScreen;
      const run = (text: string): Promise<void> => {
        if (!text.trim()) {
          withoutFile();
          return Promise.resolve();
        }
        return checkAscentToml(text, AbortSignal.timeout(SETUP_CHECK_TIMEOUT_MS)).then((result) => {
          if (screenRef.current !== screen) return;
          // The file changed while the check ran, so its answer is stale.
          if (setupTextRef.current !== text) return run(setupTextRef.current);
          // The lead sentence stands alone; each diagnostic starts its own line.
          const lines = ascentTomlDiagnosticLines(result.errors, result.hidden);
          if (result.ok) {
            toast.dismiss(SETUP_CHECK_TOAST_ID);
            // A warning blocks nothing, so the wizard says it and moves on.
            if (!lines) toast.dismiss(SETUP_WARNINGS_TOAST_ID);
            else {
              setupToast(
                formatMsg("submit.setup_check.warnings", { p1: lines }),
                SETUP_WARNINGS_TOAST_ID,
                toast.warning,
              );
            }
            then();
            return;
          }
          toast.dismiss(SETUP_WARNINGS_TOAST_ID);
          // Up to ten lines take longer to read than the default delay (SKY-763).
          setupToast(
            formatMsg("submit.setup_check.invalid", { p1: lines }),
            SETUP_CHECK_TOAST_ID,
            toast.error,
            false,
          );
        });
      };
      run(setupText)
        .catch(() => setupToast(msg("submit.setup_check.unavailable")))
        .finally(() => {
          checkingSetup.current = false;
          setSetupChecking(false);
        });
    },
    [setupText, visibleScreen, noContract],
  );
  // Continue stays clickable under a shortfall so the press can say why it holds.
  // The agent's moves skip the file check: the server checked the same file
  // before it let the agent continue, and a second check that fails here
  // would leave the agent told it moved when it did not. A user edit made
  // while the agent's turn runs leaves unchecked; the worker's repository
  // gate parses the file again before the run starts.
  const moveForward = useCallback(
    (checkSetup: boolean) => {
      if (!inputsOpen) return;
      if (objectiveHold && checkSetup) {
        setRefusal({ field: "objective", screen: visibleScreen });
        return;
      }
      if (objectiveHold) {
        toast.error(v2Text(objectiveHold, w.guided), { toastId: OBJECTIVE_TOAST_ID });
        return;
      }
      if (pricing || (!checkSetup && repoChecking)) {
        setWaitingOn({ screen: visibleScreen, agent: !checkSetup });
        return;
      }
      const limitField = checkSetup && (LIMIT_SCREENS as readonly string[]).includes(visibleScreen);
      const choice = { uncapped: budgetUncapped, limit: maxCostCents, balance };
      if (limitHoldsContinue(visibleScreen, choice, w.limitCleared, beforeMetric, current)) {
        if (limitField) setRefusal({ field: "budget", screen: visibleScreen });
        else toast.error(msg("submit.budget.error.empty"), { toastId: SHORTFALL_TOAST_ID });
        return;
      }
      if (shortfall !== null) {
        // A short balance is not the field's fault.
        if (limitField && shortfall.kind !== "balance") {
          setRefusal({ field: "budget", screen: visibleScreen });
        }
        toast.error(
          shortfallToast(
            shortfallMessage(shortfall),
            shortfall.kind === "balance" || shortfall.kind === "above_balance"
              ? addFundsRef.current
              : null,
          ),
          { toastId: SHORTFALL_TOAST_ID },
        );
        return;
      }
      const advance = () => {
        if (page < pageCount - 1) {
          setPages((p) => ({ ...p, [current]: page + 1 }));
          return;
        }
        const next = steps[position + 1];
        if (next) setPages((p) => ({ ...p, [next]: 0 }));
        goNext();
      };
      if (checkSetup) gateSetup(advance);
      else advance();
    },
    [
      gateSetup,
      inputsOpen,
      objectiveHold,
      w.guided,
      pricing,
      repoChecking,
      visibleScreen,
      w.limitCleared,
      beforeMetric,
      budgetUncapped,
      maxCostCents,
      balance,
      shortfall,
      openTo,
      page,
      pageCount,
      current,
      steps,
      position,
      goNext,
    ],
  );
  const forward = useCallback(() => moveForward(true), [moveForward]);
  const agentForward = useCallback(() => moveForward(false), [moveForward]);
  useEffect(() => {
    if (waitingOn === null || pricing || (waitingOn.agent && repoChecking)) return;
    setWaitingOn(null);
    // An agent's move skips the setup check, as it does when nothing holds it.
    if (waitingOn.agent) agentForward();
    else forward();
  }, [waitingOn, pricing, repoChecking, forward, agentForward]);
  const [reopenedScreen, setReopenedScreen] = useState(() => (w.restored ? visibleScreen : null));
  if (reopenedScreen !== null && reopenedScreen !== visibleScreen) setReopenedScreen(null);

  const back = useCallback(() => {
    if (page > 0) {
      setPages((p) => ({ ...p, [current]: page - 1 }));
      return;
    }
    const prev = steps[position - 1];
    if (!prev) return;
    setPages((p) => ({ ...p, [prev]: stepPages(prev, w.state).length - 1 }));
    goPrev();
  }, [page, current, steps, position, goPrev, w.state]);

  // Back to one named screen: the agent's go-back lands where the user's
  // own Back presses would, without walking every screen between.
  const { goTo, canEnter, stepIssue } = w;
  const goToScreen = useCallback(
    (screen: string) => {
      const step = steps.find((s) => (stepPages(s, w.state) as readonly string[]).includes(screen));
      if (!step || steps.indexOf(step) > position) return;
      const target = (stepPages(step, w.state) as readonly string[]).indexOf(screen);
      if (step === current && target >= page) return;
      setPages((p) => ({ ...p, [step]: target }));
      if (step !== current) goTo(step);
    },
    [steps, position, current, page, goTo, w.state],
  );

  // Forward to one named screen, after the agent's go-back edit returns the
  // user where they were. Anything the jump cannot pass falls back to a
  // plain Continue, which shows why it holds.
  const goForwardTo = useCallback(
    (screen: string) => {
      const step = steps.find((s) => (stepPages(s, w.state) as readonly string[]).includes(screen));
      const target = step ? (stepPages(step, w.state) as readonly string[]).indexOf(screen) : -1;
      const later =
        step !== undefined &&
        (steps.indexOf(step) > position || (step === current && target > page));
      const open = inputsOpen && !pricing && shortfall === null;
      // The stepper's own hold on the metric step (``metricStepHeld``).
      const held = step !== undefined && metricHeld && WIZARD_STAGE[step] >= WIZARD_STAGE.metric;
      // A step on the way with a problem (an optimizer that no longer fits
      // the data, a stale check) holds the jump, so Continue shows it.
      const blocked =
        step !== undefined &&
        (steps.slice(position, steps.indexOf(step)).some((s) => stepIssue(s) !== null) ||
          (target > 0 && stepIssue(step) !== null));
      if (!step || !later || !open || held || blocked || (step !== current && !canEnter(step))) {
        agentForward();
        return;
      }
      setPages((p) => ({ ...p, [step]: target }));
      if (step !== current) goTo(step);
    },
    [
      steps,
      position,
      current,
      page,
      inputsOpen,
      pricing,
      shortfall,
      metricHeld,
      agentForward,
      goTo,
      canEnter,
      stepIssue,
      w.state,
    ],
  );

  // The agent edits only the screen on view, so it is told which one that
  // is; unmounting the wizard clears it and leaves the agent unscoped. Its
  // Continue runs the button's handler, without the file check (see
  // ``moveForward``).
  const wizardCtx = useWizardStateOptional();
  const setWizardScreen = wizardCtx?.setWizardScreen;
  const setScreenIssue = wizardCtx?.setScreenIssue;
  const setMoveHeld = wizardCtx?.setMoveHeld;
  const setScreenNavigator = wizardCtx?.setScreenNavigator;
  const setNextScreen = wizardCtx?.setNextScreen;
  const blockedIssue = w.stepIssue("inputs");
  const blockedText =
    !inputsOpen && blockedIssue
      ? v2Text(blockedIssue, w.guided)
      : objectiveHold
        ? v2Text(objectiveHold, w.guided)
        : shortfall !== null
          ? shortfallMessage(shortfall)
          : lastScreen
            ? runDisabledReason
            : null;
  const shareReopenedScreen = wizardCtx?.setReopenedScreen;
  useEffect(() => {
    shareReopenedScreen?.(reopenedScreen);
  }, [reopenedScreen, shareReopenedScreen]);
  const shareRestoredSetup = wizardCtx?.setRestoredSetup;
  useEffect(() => {
    shareRestoredSetup?.(w.restored);
  }, [shareRestoredSetup, w.restored]);
  // The agent's create-repository write lands as a plain repository pick,
  // which clears the mark; set it again once the wizard holds that repository.
  const agentCreatedRepo = wizardCtx?.state.repo_created_by_skynet
    ? wizardCtx.state.repository
    : undefined;
  const taskRepo = w.state.task.repo;
  const patchTask = w.patchTask;
  useEffect(() => {
    if (!agentCreatedRepo || !taskRepo || taskRepo.createdBySkynet) return;
    if (taskRepo.repository !== agentCreatedRepo) return;
    patchTask({ repo: { ...taskRepo, createdBySkynet: true } });
  }, [agentCreatedRepo, taskRepo, patchTask]);
  // Layout effects: the agent's go-back can arrive right after a Continue,
  // and it must not see the screen before it.
  useLayoutEffect(() => {
    setWizardScreen?.(visibleScreen, pane);
  }, [visibleScreen, pane, setWizardScreen]);
  useEffect(() => {
    setScreenIssue?.(blockedText);
  }, [blockedText, setScreenIssue]);
  const moveHeld = waitingOn?.agent ?? false;
  const cloneWait = useWait({
    key: "submit-clone",
    active: w.cloneLoading,
    failed: w.cloneFailed,
  });
  const startWait = useWait({
    key: "submit-start",
    active: w.submitPhase === "sending",
    failed: w.submitPhase === "idle",
  });
  useEffect(() => {
    setMoveHeld?.(moveHeld);
  }, [moveHeld, setMoveHeld]);
  useLayoutEffect(() => {
    setNextScreen?.(nextScreen);
  }, [nextScreen, setNextScreen]);
  useLayoutEffect(() => {
    setScreenNavigator?.({
      screen: visibleScreen,
      forward: agentForward,
      goToScreen,
      goForwardTo,
      pulse: w.appliedPulse,
    });
  }, [visibleScreen, agentForward, goToScreen, goForwardTo, w.appliedPulse, setScreenNavigator]);
  // A layout cleanup: a new frame (an account switch remounts it) registers in
  // layout effects, and this old frame's nulls must land before them.
  useLayoutEffect(
    () => () => {
      setWizardScreen?.(null);
      setScreenIssue?.(null);
      setMoveHeld?.(false);
      setNextScreen?.(null);
      setScreenNavigator?.(null);
    },
    [setWizardScreen, setScreenIssue, setMoveHeld, setNextScreen, setScreenNavigator],
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.defaultPrevented || arrowsBelongElsewhere(event.target)) return;
      if (submitting) return;
      // Forward is toward the reading end: right in English, left in Hebrew.
      const toEnd = (event.key === "ArrowRight") === (getActiveDir() !== "rtl");
      if (toEnd && lastScreen) return;
      event.preventDefault();
      if (toEnd) forward();
      else back();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [forward, back, submitting, lastScreen]);

  // A pane's footer moves with its card, so a corner toast is lifted only while it would cover the buttons.
  const footerRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!pane || !footerRef.current) return;
    return watchToastClearance(footerRef.current);
  }, [pane]);

  const reachable = (step: WizardStepId) =>
    WIZARD_STAGE[step] <= WIZARD_STAGE[current] ||
    (shortfall === null &&
      !(metricHeld && WIZARD_STAGE[step] >= WIZARD_STAGE.metric));
  const stepper =
    shortfall === null && !metricHeld
      ? w
      : {
          ...w,
          canEnter: (step: WizardStepId) => reachable(step) && w.canEnter(step),
          goTo: (step: WizardStepId) => {
            if (reachable(step)) w.goTo(step);
          },
        };

  return (
    <div
      // Every step can hold its agent beside the form, so the frame stays wide.
      // The Metric step holds the IDE, which needs the full width for its editor.
      className={
        pane
          ? "flex h-full min-h-0 w-full min-w-0 flex-col gap-3 p-3"
          : `mx-auto flex h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px)-3rem)] w-full min-w-0 flex-col gap-4 md:-mt-4 md:gap-5 ${SHORT_PHONE} ${
              current === "metric" ? "max-w-screen-2xl" : "max-w-6xl"
            }`
      }
    >
      {pane && <SetupDraftBar startWait={startWait} />}
      <div className="shrink-0" inert={readOnly || w.cloneLoading}>
        <SubmitStepper w={stepper} />
      </div>

      {/* Every screen sizes to its card, so Back and Continue sit right under it;
          a tall card shrinks to the space left and scrolls inside. */}
      <div
        className="relative min-h-0 flex-initial overflow-hidden pt-[10px]"
        data-tutorial="submit-wizard"
        inert={readOnly || w.cloneLoading}
      >
        {/* A pane shows this wait in its slim line. */}
        <WaitProgress
          floating
          wait={pane ? null : startWait}
          label={msg("submit.setup_tab.starting")}
        />
        {/* The copied run fills the steps, so no step shows before its values arrive. */}
        {w.cloneLoading && (
          <div className="flex flex-col items-center">
            <LoadingState srLabel={msg("submit.setup_tab.loading")} />
            <WaitProgress wait={cloneWait} label={msg("submit.setup_tab.loading")} />
          </div>
        )}
        {(w.cloneLoading ? [] : WIZARD_V2_STEPS.filter(mounted)).map((step) => {
          const active = step === current;
          return (
            <motion.div
              key={step}
              hidden={!active}
              className="h-full"
              data-tutorial={active ? `wizard-stage-${step}` : undefined}
              custom={direction}
              variants={slideVariants}
              initial="enter"
              animate={active ? "center" : "enter"}
              transition={{ duration: active ? 0.1 : 0 }}
            >
              <FieldRefusalContext.Provider value={refusal}>
                {STEP_VIEWS[step](Math.min(pages[step], stepPages(step, w.state).length - 1), back, pane)}
              </FieldRefusalContext.Provider>
            </motion.div>
          );
        })}
      </div>

      <div
        ref={footerRef}
        className={pane ? "sticky bottom-0 shrink-0 bg-background" : "shrink-0"}
        data-toast-clearance={pane ? undefined : ""}
        inert={readOnly || w.cloneLoading}
      >
        <SubmitNav
          w={{ ...w, runDisabledReason }}
          onBack={back}
          onNext={forward}
          backDisabled={position === 0 && page === 0}
          nextDisabled={!inputsOpen || w.cloneLoading}
          nextBusy={setupChecking || (waitingOn !== null && !waitingOn.agent)}
          showSubmit={lastScreen}
          screen={{ index: page, count: pageCount }}
        />
      </div>

      <SubmitSplash w={w} />
    </div>
  );
}

/**
 * A chat's Setup tab: the wizard of the chat's draft, which `ChatSetupProvider`
 * holds above the pane. The agent's queued launch runs the same submit as Run.
 * Opening the tab starts the chat's setup, so it shows the wizard at once.
 *
 * Args:
 *   launches: The agent's queued launches that no submit took yet.
 *   onLaunched: Called once the queued launches are taken.
 */
export function ChatSetup({ launches, onLaunched }: { launches: number; onLaunched: () => void }) {
  const chat = useContext(ChatSetupContext);
  const w = useWizardV2Shell();
  const { submit } = w;
  const start = chat?.start;
  useEffect(() => {
    if (!chat?.started) start?.();
  }, [chat?.started, start]);
  // A launch waits for the chat's draft to load, so it never submits a blank setup.
  const syncing = w.draft.syncing;
  useEffect(() => {
    if (launches <= 0 || syncing) return;
    onLaunched();
    start?.();
    void submit();
  }, [launches, syncing, onLaunched, submit, start]);
  const showFrame = useContext(SetupFrameContext);
  useLayoutEffect(() => {
    showFrame?.(true);
    return () => showFrame?.(false);
  }, [showFrame]);
  return <UnifiedWizardFrame pane />;
}

/** Tells `ChatSetupProvider` whether its Setup tab's frame is mounted. */
const SetupFrameContext = createContext<((shown: boolean) => void) | null>(null);

/**
 * Keep the chat's setup screen in the shared wizard state while its Setup tab
 * is closed, so the chat always sends the screen of its own draft. The open
 * tab's frame publishes the screen itself, and this stays out of its way.
 *
 * Args:
 *   framed: The Setup tab's frame is mounted.
 */
function SetupScreenPublisher({ framed }: { framed: boolean }) {
  const setWizardScreen = useWizardStateOptional()?.setWizardScreen;
  const { state, draft, restored } = useWizardV2Shell();
  const screen = framed
    ? null
    : closedSetupScreen({
        stored: draft.stored,
        syncing: draft.syncing,
        screens: stepPages(state.step, state),
        restored,
        saved: readSessionValue(WIZARD_SCREEN_KEY),
      });
  // A layout effect: it is an earlier sibling of the pane, so a frame that
  // mounts in the same commit publishes after it and wins. No frame shows this
  // screen, so the panel sends it no kickoff and no move turn.
  useLayoutEffect(() => {
    if (!framed) setWizardScreen?.(screen, true, false);
  }, [framed, screen, setWizardScreen]);
  useLayoutEffect(() => () => setWizardScreen?.(null), [setWizardScreen]);
  return null;
}

/**
 * Give the chat's setup card the setup's title, step progress and budget
 * (SKY-1164). The chat thread renders outside this provider, so the summary
 * goes through the shared wizard state.
 */
function SetupSummaryPublisher() {
  const publish = useWizardStateOptional()?.setSetupSummary;
  const { state, steps, stepIssue, maxCostCents, budgetUncapped, draft } = useWizardV2Shell();
  const summary = setupSummaryOf({
    stored: draft.stored,
    syncing: draft.syncing,
    title: state.meta.name,
    steps,
    current: state.step,
    stepIssue,
    maxCostCents,
    budgetUncapped,
  });
  useEffect(() => {
    publish?.(summary);
  });
  useEffect(() => () => publish?.(null), [publish]);
  return null;
}

/**
 * The wizard state of one chat, above the chat's pane, so a tab switch keeps it.
 *
 * Args:
 *   accountId: The signed-in account.
 *   conversationId: The chat; null until a new chat's first turn names it.
 *   cloneId: A run to copy into the new chat's setup.
 */
export function ChatSetupProvider({
  accountId,
  conversationId,
  cloneId,
  children,
}: {
  accountId: string;
  conversationId: string | null;
  cloneId: string | null;
  children: ReactNode;
}) {
  const [started, setStarted] = useState(cloneId !== null);
  const start = useCallback(() => setStarted(true), []);
  const chat = useMemo(() => ({ started, start }), [started, start]);
  const [framed, setFramed] = useState(false);
  return (
    <ChatSetupContext.Provider value={chat}>
      <ExecutionBudgetProvider>
        <WizardV2Provider accountId={accountId} conversationId={conversationId} cloneId={cloneId}>
          <SetupSummaryPublisher />
          <SetupScreenPublisher framed={framed} />
          <SetupFrameContext.Provider value={setFramed}>{children}</SetupFrameContext.Provider>
        </WizardV2Provider>
      </ExecutionBudgetProvider>
    </ChatSetupContext.Provider>
  );
}

/** The one submission wizard: Task, Inputs, Optimizer, Metric, then Run. */
export function UnifiedWizard({ accountId }: { accountId: string }) {
  return (
    <ExecutionBudgetProvider>
      <WizardV2Provider accountId={accountId}>
        <UnifiedWizardFrame />
      </WizardV2Provider>
    </ExecutionBudgetProvider>
  );
}
