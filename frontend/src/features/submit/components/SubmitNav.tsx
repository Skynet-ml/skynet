"use client";

import { ArrowLeft, ArrowRight } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";

import { SlideToStart } from "./SlideToStart";
import { LAST_WIZARD_STAGE, WIZARD_STAGE } from "../lib/wizard-steps";
import type { WizardV2Shell } from "../hooks/use-unified-wizard";

type NavContext = Pick<WizardV2Shell, "state" | "goPrev" | "goNext" | "submit" | "submitting"> & {
  // Why the run cannot start right now; the button stays visible and shows
  // the reason as its tooltip.
  runDisabledReason?: string | null;
};

interface SubmitNavProps {
  w: NavContext;
  onBack?: () => void;
  onNext?: () => void;
  onSubmit?: () => void;
  backDisabled?: boolean;
  /** Keeps Continue closed, e.g. while the step's answers are invalid. */
  nextDisabled?: boolean;
  /** The user pressed Continue and its checks still run. */
  nextBusy?: boolean;
  showSubmit?: boolean;
  /** Where the user is among the current step's screens; shown as dots. */
  screen?: { index: number; count: number };
}

function ScreenDots({ index, count }: { index: number; count: number }) {
  if (count < 2) return null;
  return (
    <div
      className="flex items-center gap-1.5 self-center"
      role="img"
      aria-label={msg("submit.nav.screen", { index: index + 1, count })}
    >
      {Array.from({ length: count }, (_, i) => (
        <span
          key={i}
          className={`h-1.5 transition-all duration-300 ${
            i === index ? "w-4 bg-primary-fill" : "w-1.5 bg-muted-foreground/30"
          }`}
        />
      ))}
    </div>
  );
}

export function SubmitNav({
  w,
  onBack,
  onNext,
  onSubmit,
  backDisabled,
  nextDisabled,
  nextBusy = false,
  showSubmit,
  screen,
}: SubmitNavProps) {
  const { goPrev, goNext, submit, submitting } = w;
  const step = WIZARD_STAGE[w.state.step];
  const runDisabledReason = w.runDisabledReason ?? null;

  // Back points toward the start, Next toward the end — the physical direction
  // of each flips with the locale (left/right swap in RTL).
  const rtl = getActiveDir() === "rtl";
  const BackArrow = rtl ? ArrowRight : ArrowLeft;
  const NextArrow = rtl ? ArrowLeft : ArrowRight;

  const renderSubmit = showSubmit ?? step >= LAST_WIZARD_STAGE;

  const backButton = (
    <Button
      variant="outline"
      onClick={onBack ?? goPrev}
      disabled={(backDisabled ?? step === 0) || submitting}
      className="min-h-[44px] lg:min-h-0 min-w-0 flex-1 gap-2 whitespace-normal sm:flex-none sm:whitespace-nowrap"
    >
      <BackArrow className="h-4 w-4" />
      {msg("auto.features.submit.components.submitnav.1")}
    </Button>
  );

  if (!renderSubmit) {
    return (
      <div className="flex items-stretch justify-between gap-3">
        {backButton}
        {screen && <ScreenDots index={screen.index} count={screen.count} />}
        <div className="flex min-w-0 flex-1 items-center justify-end gap-3 sm:flex-none">
          <Button
            onClick={onNext ?? goNext}
            disabled={nextDisabled}
            aria-live="polite"
            aria-busy={nextBusy || undefined}
            className="min-h-[44px] lg:min-h-0 min-w-0 flex-1 justify-center gap-2 whitespace-normal sm:min-w-[88px] sm:flex-none sm:whitespace-nowrap"
            data-tutorial="wizard-next"
          >
            {msg("auto.features.submit.components.submitnav.2")}
            {nextBusy ? <Spinner name="submit-step-check" className="size-4" idle={<NextArrow className="h-4 w-4" />} /> : <NextArrow className="h-4 w-4" />}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-stretch gap-3">
        {backButton}
        <SlideToStart
          onStart={onSubmit ?? (() => void submit())}
          starting={submitting}
          disabledReason={runDisabledReason}
        />
      </div>
    </div>
  );
}
