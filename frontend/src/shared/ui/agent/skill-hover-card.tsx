"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { PopoverContent } from "@/shared/ui/primitives/popover";

import type { SkillMention } from "./file-mentions";

// Claude Code's skill chip card: opens on hover after 300ms, above the chip at its start edge.
const OPEN_DELAY_MS = 300;
// Time to cross the gap from the chip to the card before the card closes.
const CLOSE_DELAY_MS = 150;

/** The parts of one skill token: the hovered element and its siblings with the same `data-skill-at`. */
function tokenParts(el: HTMLElement): HTMLElement[] {
  const at = el.dataset.skillAt;
  const root = el.closest("[contenteditable]") ?? el.parentElement;
  if (at === undefined || !root) return [el];
  return Array.from(root.querySelectorAll<HTMLElement>(`[data-skill-at="${at}"]`));
}

/** The box around all parts of a token, so the card lines up with the whole chip. */
function unionRect(parts: readonly HTMLElement[]): DOMRect {
  const rects = parts.map((p) => p.getBoundingClientRect());
  const left = Math.min(...rects.map((r) => r.left));
  const top = Math.min(...rects.map((r) => r.top));
  const right = Math.max(...rects.map((r) => r.right));
  const bottom = Math.max(...rects.map((r) => r.bottom));
  return new DOMRect(left, top, right - left, bottom - top);
}

/** Mark the token's parts as hovered, so they show a stronger tint. */
function markHover(parts: readonly HTMLElement[], on: boolean) {
  for (const p of parts) {
    if (on) p.dataset.skillHover = "";
    else delete p.dataset.skillHover;
  }
}

/**
 * Show a skill's card on hover of any `[data-skill-name]` token inside the element
 * that takes the returned handlers. Returns the handlers and the card to render.
 */
export function useSkillHover(skills: readonly SkillMention[]) {
  const [shown, setShown] = React.useState<{ skill: SkillMention; parts: HTMLElement[] } | null>(
    null,
  );
  const openTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  const closeTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  const hovered = React.useRef<HTMLElement[]>([]);

  const cancelClose = React.useCallback(() => {
    if (closeTimer.current) clearTimeout(closeTimer.current);
    closeTimer.current = null;
  }, []);
  const close = React.useCallback(() => {
    if (openTimer.current) clearTimeout(openTimer.current);
    openTimer.current = null;
    cancelClose();
    markHover(hovered.current, false);
    hovered.current = [];
    setShown(null);
  }, [cancelClose]);
  const scheduleClose = React.useCallback(() => {
    cancelClose();
    closeTimer.current = setTimeout(close, CLOSE_DELAY_MS);
  }, [cancelClose, close]);
  React.useEffect(
    () => () => {
      if (openTimer.current) clearTimeout(openTimer.current);
      if (closeTimer.current) clearTimeout(closeTimer.current);
    },
    [],
  );

  const onPointerOver = (event: React.PointerEvent) => {
    const el = (event.target as Element).closest?.<HTMLElement>("[data-skill-name]");
    if (!el) return;
    if (hovered.current.includes(el)) return cancelClose();
    const skill = skills.find((s) => s.name === el.dataset.skillName);
    close();
    if (!skill) return;
    const parts = tokenParts(el);
    hovered.current = parts;
    markHover(parts, true);
    openTimer.current = setTimeout(() => {
      openTimer.current = null;
      setShown({ skill, parts });
    }, OPEN_DELAY_MS);
  };
  const onPointerOut = (event: React.PointerEvent) => {
    // The card is portaled, but its React events still bubble here; it handles its own leave.
    if (inCard(event.target)) return;
    const next = event.relatedTarget as Node | null;
    if (next && hovered.current.some((p) => p.contains(next))) return;
    if (!hovered.current.length) return;
    // Before the card opens, leaving the chip cancels it; after, the pointer may be on its way to the card.
    if (openTimer.current) close();
    else scheduleClose();
  };
  // A key press or click on the token is editing, not reading: the card goes away.
  // A click inside the card (to select its text) keeps it.
  const onPointerDown = (event: React.PointerEvent) => {
    if (!inCard(event.target)) close();
  };

  const card = shown ? (
    <SkillCard
      skill={shown.skill}
      parts={shown.parts}
      onClose={close}
      onPointerEnter={cancelClose}
      onPointerLeave={scheduleClose}
    />
  ) : null;
  return { onPointerOver, onPointerOut, onPointerDown, onKeyDown: close, card };
}

function inCard(target: EventTarget | null): boolean {
  return !!(target as Element | null)?.closest?.("[data-skill-card]");
}

/**
 * The card itself. Like Claude Code's skill chip card, it shows only the description,
 * clamped to five lines in an inset box. A skill without a description shows its name.
 */
function SkillCard({
  skill,
  parts,
  onClose,
  onPointerEnter,
  onPointerLeave,
}: {
  skill: SkillMention;
  parts: HTMLElement[];
  onClose: () => void;
  onPointerEnter: () => void;
  onPointerLeave: () => void;
}) {
  const anchor = React.useMemo(
    () => ({ current: { getBoundingClientRect: () => unionRect(parts) } }),
    [parts],
  );
  return (
    <PopoverPrimitive.Root open onOpenChange={(open) => !open && onClose()}>
      <PopoverPrimitive.Anchor virtualRef={anchor} />
      <PopoverContent
        data-skill-card=""
        side="top"
        align="start"
        sideOffset={8}
        // The card only reads; focus stays in the composer.
        onOpenAutoFocus={(e) => e.preventDefault()}
        onCloseAutoFocus={(e) => e.preventDefault()}
        onPointerEnter={onPointerEnter}
        onPointerLeave={onPointerLeave}
        // Claude Code's card never scrolls: the text clamps instead.
        className="flex w-[178px] flex-col overflow-hidden overscroll-auto p-2 text-xs text-muted-foreground"
      >
        <p dir="auto" className="line-clamp-5 rounded-lg bg-muted/60 p-2 break-words">
          {skill.description || skill.name}
        </p>
      </PopoverContent>
    </PopoverPrimitive.Root>
  );
}
