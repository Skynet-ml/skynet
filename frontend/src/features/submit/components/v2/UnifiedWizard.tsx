"use client";

import {
  useCallback,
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
import { useAddFundsAction, useBalance } from "@/features/billing";
import { useSettingsModal } from "@/features/settings";
import { ascentTomlDiagnosticLines, checkAscentToml } from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";

import { slideVariants } from "../../constants";
import { ExecutionBudgetProvider } from "../../hooks/use-execution-budget";
import { WizardV2Provider, useWizardV2Shell, v2Text } from "../../hooks/use-unified-wizard";
import {
  budgetContinueBlock,
  limitHoldsContinue,
  metricStepHeld,
  runBalance,
  type BudgetShortfall,
} from "../../lib/budget-limit";
import { contractMissing } from "../../lib/repo-run";
import {
  WIZARD_SCREEN_KEY,
  keepSessionValue,
  readSessionValue,
  reopenedPage,
} from "../../lib/session-state";
import { stepPages } from "../../lib/wizard-pages";
import { WIZARD_V2_STEPS, type WizardStepId } from "../../lib/wizard-v2";
import { WIZARD_STAGE, canMoveForward } from "../../lib/wizard-steps";
import { SubmitNav } from "../SubmitNav";
import { SubmitSplash } from "../SubmitSplash";
import { SubmitStepper } from "../SubmitStepper";
import { planShareOverMessage } from "../PlanShareCard";
import { belowFloorMessage, limitAboveBalanceMessage, shortBalanceMessage } from "../TotalBudgetCard";
import { shortfallToast } from "./shortfall-toast";
import { InputsStep } from "./InputsStep";
import { MetricStep } from "./MetricStep";
import { OptimizerStep } from "./OptimizerStep";
import { TaskStep } from "./TaskStep";

const STEP_VIEWS: Record<WizardStepId, (page: number, back: () => void) => ReactNode> = {
  task: (page) => <TaskStep page={page} />,
  inputs: () => <InputsStep />,
  optimizer: (page) => <OptimizerStep page={page} />,
  metric: (page, back) => <MetricStep page={page} onBack={back} />,
};

const FIRST_PAGES: Record<WizardStepId, number> = { task: 0, inputs: 0, optimizer: 0, metric: 0 };

// The screens that set the spending limit, as `budgetContinueBlock` knows them.
const LIMIT_SCREENS = ["budget"] as const;

// One toast per shortfall, however often Continue is pressed.
const SHORTFALL_TOAST_ID = "submit-budget-shortfall";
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

function UnifiedWizardFrame() {
  const w = useWizardV2Shell();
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
  const { totalCents, available: balanceKnown, shown } = useBalance();
  const { runFloor, budgetUncapped, maxCostCents } = w;
  const floorCents = runFloor?.floorCents ?? null;
  // A Web run spends the linked account's balance, not the Mac's wallet.
  const balance = runBalance(
    w.runOn,
    { available: balanceKnown, totalCents },
    { available: shown.available, totalCents: shown.totalCents },
  );
  // A run its limit or balance can't open would only fail at its first model
  // call, so Continue holds (the agent's too) on the screen that sets the
  // limit and on the last one before the metric step's editor and checks.
  const beforeMetric = steps[position + 1] === "metric" && page === pageCount - 1;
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
  // A This Mac share above what its plan limit has left holds the same way.
  const planHold =
    w.planShareOver &&
    (beforeMetric || (LIMIT_SCREENS as readonly string[]).includes(visibleScreen))
      ? w.planShareOver
      : null;
  const metricBudgetHeld = useMemo(
    () =>
      metricStepHeld(
        floorCents,
        { uncapped: budgetUncapped, limit: maxCostCents, balance },
        w.costSettled,
        w.limitCleared,
      ),
    [floorCents, budgetUncapped, maxCostCents, balance, w.costSettled, w.limitCleared],
  );
  const metricHeld = metricBudgetHeld || w.planShareOver !== null;
  const { openTo } = useSettingsModal();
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
  const [waitingOn, setWaitingOn] = useState<string | null>(null);
  if (waitingOn !== null && waitingOn !== visibleScreen) setWaitingOn(null);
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
      if (pricing) {
        setWaitingOn(visibleScreen);
        return;
      }
      const choice = { uncapped: budgetUncapped, limit: maxCostCents, balance };
      if (limitHoldsContinue(visibleScreen, choice, w.limitCleared, beforeMetric, current)) {
        toast.error(msg("submit.budget.error.empty"), { toastId: SHORTFALL_TOAST_ID });
        return;
      }
      if (shortfall !== null) {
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
      if (planHold !== null) {
        toast.error(shortfallToast(planShareOverMessage(planHold), null), {
          toastId: SHORTFALL_TOAST_ID,
        });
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
      pricing,
      visibleScreen,
      w.limitCleared,
      beforeMetric,
      budgetUncapped,
      maxCostCents,
      balance,
      shortfall,
      planHold,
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
    if (waitingOn === null || pricing) return;
    setWaitingOn(null);
    forward();
  }, [waitingOn, pricing, forward]);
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
      const open = inputsOpen && !pricing && shortfall === null && planHold === null;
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
      planHold,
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
  const setScreenNavigator = wizardCtx?.setScreenNavigator;
  const setNextScreen = wizardCtx?.setNextScreen;
  const blockedIssue = w.stepIssue("inputs");
  const blockedText =
    !inputsOpen && blockedIssue
      ? v2Text(blockedIssue, w.guided)
      : shortfall !== null
        ? shortfallMessage(shortfall)
        : planHold !== null
          ? planShareOverMessage(planHold)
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
    setWizardScreen?.(visibleScreen);
  }, [visibleScreen, setWizardScreen]);
  useEffect(() => {
    setScreenIssue?.(blockedText);
  }, [blockedText, setScreenIssue]);
  useLayoutEffect(() => {
    setNextScreen?.(nextScreen);
  }, [nextScreen, setNextScreen]);
  useLayoutEffect(() => {
    setScreenNavigator?.({
      screen: visibleScreen,
      forward: agentForward,
      goToScreen,
      goForwardTo,
    });
  }, [visibleScreen, agentForward, goToScreen, goForwardTo, setScreenNavigator]);
  // A layout cleanup: a new frame (an account switch remounts it) registers in
  // layout effects, and this old frame's nulls must land before them.
  useLayoutEffect(
    () => () => {
      setWizardScreen?.(null);
      setScreenIssue?.(null);
      setNextScreen?.(null);
      setScreenNavigator?.(null);
    },
    [setWizardScreen, setScreenIssue, setNextScreen, setScreenNavigator],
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

  const reachable = (step: WizardStepId) =>
    WIZARD_STAGE[step] <= WIZARD_STAGE[current] ||
    (shortfall === null &&
      planHold === null &&
      !(metricHeld && WIZARD_STAGE[step] >= WIZARD_STAGE.metric));
  const stepper =
    shortfall === null && planHold === null && !metricHeld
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
      className={`mx-auto flex h-[calc(100dvh-var(--header-height)-3rem)] w-full min-w-0 flex-col gap-4 md:-mt-4 md:gap-5 ${
        current === "metric" ? "max-w-screen-2xl" : "max-w-6xl"
      }`}
    >
      <div className="shrink-0">
        <SubmitStepper w={stepper} />
      </div>

      {/* The summary screen sizes to its card, so Back and Run sit right under it. */}
      <div
        className={`relative min-h-0 overflow-hidden pt-[10px] ${lastScreen ? "flex-initial" : "flex-1"}`}
        data-tutorial="submit-wizard"
      >
        {WIZARD_V2_STEPS.filter(mounted).map((step) => {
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
              {STEP_VIEWS[step](Math.min(pages[step], stepPages(step, w.state).length - 1), back)}
            </motion.div>
          );
        })}
      </div>

      <div className="shrink-0" data-toast-clearance>
        <SubmitNav
          w={{ ...w, runDisabledReason }}
          onBack={back}
          onNext={forward}
          backDisabled={position === 0 && page === 0}
          nextDisabled={!inputsOpen}
          showSubmit={lastScreen}
          screen={{ index: page, count: pageCount }}
        />
      </div>

      <SubmitSplash w={w} />
    </div>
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
