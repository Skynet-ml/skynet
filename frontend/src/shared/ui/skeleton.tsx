"use client";

import Skeleton, { SkeletonTheme } from "react-loading-skeleton";
import type { ReactNode } from "react";

import { cn } from "@/shared/lib/utils";

export { Skeleton };

/**
 * Paints a real component (a badge, a pill, a button) as a bone, so the bone
 * takes that component's exact size at every breakpoint and in every locale.
 * Its text and icons stay laid out but invisible (see `.skeleton-ghost`).
 */
export function Ghost({ children }: { children: ReactNode }) {
  return <span className="skeleton-ghost">{children}</span>;
}

/** A bone with the size of its classes, for a control such as a field or a switch. */
export function Bone({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn("block shrink-0 rounded-md bg-[var(--skeleton-base)]", className)}
    />
  );
}

/**
 * The bone of a text that is known before the data: one bar on each line, as long
 * as the text is there. Put it inside the text's own element, for its font.
 */
export function TextBone({ children }: { children: ReactNode }) {
  return (
    <span
      aria-hidden="true"
      className="select-none rounded-sm bg-[var(--skeleton-base)] box-decoration-clone text-transparent"
    >
      {children}
    </span>
  );
}

/** The bone of an icon, in the place of the icon component of a settings row or heading. */
export function IconBone({ className }: { className?: string }) {
  return <Bone className={cn("size-4 rounded-sm", className)} />;
}

/** The bone of a borderless icon button: only its icon shows, in the button's box (44px for touch, see globals.css). */
export function IconButtonBone({ className }: { className?: string }) {
  return (
    <span className={cn("flex size-8 shrink-0 items-center justify-center any-pointer-coarse:size-[44px]", className)}>
      <IconBone />
    </span>
  );
}

// Tokens, so the bones follow the light/dark theme (see globals.css).
const BASE_COLOR = "var(--skeleton-base)";
const HIGHLIGHT_COLOR = "var(--skeleton-highlight)";
const DURATION_SECONDS = 2.2;
const BORDER_RADIUS = 6;

interface AppSkeletonThemeProps {
  children: ReactNode;
}

export function AppSkeletonTheme({ children }: AppSkeletonThemeProps) {
  return (
    <SkeletonTheme
      baseColor={BASE_COLOR}
      highlightColor={HIGHLIGHT_COLOR}
      duration={DURATION_SECONDS}
      borderRadius={BORDER_RADIUS}
    >
      {children}
    </SkeletonTheme>
  );
}
