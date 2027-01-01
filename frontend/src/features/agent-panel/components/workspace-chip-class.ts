import { FOCUS_RING } from "@/shared/lib/focus-ring";

/** One labeled chip in the new chat's bar. */
export const CHIP_CLASS = `${FOCUS_RING} inline-flex h-7 min-w-0 shrink cursor-pointer items-center gap-1.5 rounded-soft px-2 text-xs text-muted-foreground press duration-150 hover:bg-accent/60 hover:text-foreground [@media(hover:none)_and_(pointer:coarse)]:h-11`;
