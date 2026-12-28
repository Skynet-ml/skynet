import { useEffect, useSyncExternalStore } from "react";

// @ts-expect-error TS5097 -- extensionful so node --test resolves the import
import { readResourcePick } from "./resource-mode.ts";

/*
 * Per-device memory of how a data-driven screen last rendered (how many rows,
 * cards, groups), so its next loading skeleton draws the same number of bones
 * and the page does not jump when the data lands. A cold first visit has no
 * hint and the skeleton falls back to its default. Kept in localStorage, so the
 * first load after the app starts again also draws the real number of rows.
 */

const STORAGE_PREFIX = "app-layout:";
const known = new Map<string, unknown>();

// Local and Web show different data in the same lists, so each keeps its own memory.
function scoped(key: string): string {
  return readResourcePick() === "local" ? `local:${key}` : key;
}

export function rememberLayout(name: string, value: unknown): void {
  const key = scoped(name);
  const json = JSON.stringify(value);
  if (known.has(key) && JSON.stringify(known.get(key)) === json) return;
  known.set(key, value);
  try {
    window.localStorage.setItem(STORAGE_PREFIX + key, json);
  } catch {
    /* storage unavailable (private mode, quota) — the hint is in-memory only */
  }
}

export function layoutHint<T>(name: string | undefined): T | undefined {
  if (!name) return undefined;
  const key = scoped(name);
  if (known.has(key)) return known.get(key) as T;
  try {
    const stored = window.localStorage.getItem(STORAGE_PREFIX + key);
    if (stored != null) {
      const value = JSON.parse(stored) as T;
      known.set(key, value);
      return value;
    }
  } catch {
    /* storage unavailable, rendering on the server, or an unreadable value */
  }
  return undefined;
}

// A skeleton reads its hint once per mount; nothing re-renders it when the
// loaded screen records a newer value, since the skeleton is gone by then.
const subscribeNever = () => () => {};

/** The remembered layout under `key`; undefined on the server so hydration matches. */
export function useLayoutHint<T>(key: string | undefined): T | undefined {
  return useSyncExternalStore(
    subscribeNever,
    () => layoutHint<T>(key),
    () => undefined,
  );
}

/**
 * A remembered count clamped to what one screen of the real list can show,
 * or `fallback` when nothing is remembered. A remembered 0 stays 0: the
 * skeleton then draws the bones of the screen's empty state, if it shows one.
 */
export function hintedCount(hint: unknown, fallback: number, max = Infinity): number {
  return typeof hint === "number" && Number.isFinite(hint) && hint >= 0
    ? Math.min(Math.floor(hint), max)
    : fallback;
}

/** How many rows of at least `rowPx` one screen can show; no limit on the server. */
export function screenRows(rowPx: number): number {
  return typeof window === "undefined" || !window.innerHeight
    ? Infinity
    : Math.ceil(window.innerHeight / rowPx);
}

/**
 * The number of bones for the list under `key`: as many rows as it last showed,
 * up to one screen, or `fallback` on a cold visit.
 */
export function useSkeletonRows(key: string | undefined, rowPx: number, fallback: number): number {
  return useSyncExternalStore(
    subscribeNever,
    () => hintedCount(layoutHint(key), fallback, screenRows(rowPx)),
    () => fallback,
  );
}

/** Remember the row count of a loaded list; pass null while it loads or after an error. */
export function useRememberedCount(key: string | undefined, count: number | null): void {
  useEffect(() => {
    if (key && count !== null) rememberLayout(key, count);
  }, [key, count]);
}

/** Tests only: forget every in-memory hint. */
export function resetLayoutHintsForTests(): void {
  known.clear();
}
