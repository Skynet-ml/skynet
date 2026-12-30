"use client";

import { cn } from "@/shared/lib/utils";
import { LoadingState } from "@/shared/ui/loading-state";
import { Bone, TextBone } from "@/shared/ui/skeleton";

import { WIZARD_STAGES } from "../constants";

/**
 * The wizard's page frame. A phone on its side takes most of the page's padding and closer
 * gaps, so the card keeps room for its content above the buttons and the tab bar.
 */
export const WIZARD_PAGE_FRAME =
  "mx-auto flex h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px)-3rem)] w-full min-w-0 flex-col gap-4 md:-mt-4 md:gap-5 [@media(max-width:767px)_and_(max-height:480px)]:-my-4 [@media(max-width:767px)_and_(max-height:480px)]:h-[calc(100dvh-var(--header-height)-var(--tabbar-height,0px)-1rem)] [@media(max-width:767px)_and_(max-height:480px)]:gap-2";

/** Bones of a step card, in the shape of the first step: a title bar, two text fields and a card. */
export function StepCardSkeleton() {
  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-2xl border border-border/50 bg-card/80 backdrop-blur-xl">
      <div className="shrink-0 border-b border-border/30 px-4 py-3 sm:px-6">
        <div className="flex h-7 items-center">
          <Bone className="h-4 w-48 max-w-full" />
        </div>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-hidden px-4 py-5 sm:px-6 sm:py-6">
        <div className="flex flex-col gap-2">
          <Bone className="h-3.5 w-32" />
          <Bone className="h-20 w-full rounded-lg" />
        </div>
        <div className="flex flex-col gap-2">
          <Bone className="h-3.5 w-40" />
          <Bone className="h-24 w-full rounded-lg" />
        </div>
        <Bone className="h-16 w-full rounded-xl" />
      </div>
    </div>
  );
}

function StepperSkeleton() {
  return (
    <div className="shrink-0">
      <div className="flex items-center justify-between">
        {WIZARD_STAGES.map((stage, index) => (
          <div key={stage.id} className="relative z-10 flex flex-1 flex-col items-center">
            {index < WIZARD_STAGES.length - 1 && (
              <div
                className="absolute top-[22px] h-px rounded-full bg-border"
                style={{
                  insetInlineStart: "calc(50% + 22px)",
                  insetInlineEnd: "calc(-50% + 22px)",
                }}
              />
            )}
            <Bone className="size-[44px] rounded-full" />
            <span className="mt-2 hidden text-center text-[0.6875rem] font-medium sm:block">
              <TextBone>{stage.label()}</TextBone>
            </span>
          </div>
        ))}
      </div>
      <p className="mt-2 text-xs font-medium sm:hidden">
        <TextBone>{WIZARD_STAGES[0]?.label()}</TextBone>
      </p>
    </div>
  );
}

/** The wizard while its page or the session loads: the steps, the first card and the buttons. */
export function SubmitLoading() {
  return (
    <LoadingState
      name="submit-page"
      fullPage
      skeleton={
        <div className={cn(WIZARD_PAGE_FRAME, "max-w-6xl")}>
          <StepperSkeleton />
          <div className="relative min-h-0 flex-initial overflow-hidden pt-[10px]">
            <StepCardSkeleton />
          </div>
          <div className="flex items-stretch justify-between gap-3">
            <Bone className="h-11 w-22 lg:h-9" />
            <Bone className="h-11 w-22 lg:h-9" />
          </div>
        </div>
      }
    />
  );
}
