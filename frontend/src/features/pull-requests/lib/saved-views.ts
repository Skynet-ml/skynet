import type { PullState } from "../types";

export const SCOPES = ["reviewing", "mine", "all"] as const;
export const STATES = ["open", "merged", "closed"] as const satisfies readonly PullState[];
export const SORTS = ["updated", "ready", "small"] as const;

/** What the list shows, and in which order. */
export interface ListChoice {
  scope: (typeof SCOPES)[number];
  state: (typeof STATES)[number];
  sort: (typeof SORTS)[number];
  query: string;
  /** A pull request must have all of them. */
  labels: string[];
  /** A pull request must have one of them. */
  authors: string[];
}

export interface SavedView {
  id: string;
  name: string;
  choice: ListChoice;
}

export const FIRST_CHOICE: ListChoice = {
  scope: "reviewing",
  state: "open",
  sort: "updated",
  query: "",
  labels: [],
  authors: [],
};

const sameNames = (a: string[], b: string[]) =>
  a.length === b.length && a.every((name) => b.includes(name));
const isNames = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((name) => typeof name === "string");

const STORE_KEY = "skynet.pull-requests.views";

export const sameChoice = (a: ListChoice, b: ListChoice): boolean =>
  a.scope === b.scope &&
  a.state === b.state &&
  a.sort === b.sort &&
  a.query.trim() === b.query.trim() &&
  sameNames(a.labels, b.labels) &&
  sameNames(a.authors, b.authors);

function isView(value: unknown): value is SavedView {
  const view = value as SavedView | null;
  const choice = view?.choice;
  return (
    typeof view?.id === "string" &&
    typeof view.name === "string" &&
    choice !== undefined &&
    choice !== null &&
    SCOPES.includes(choice.scope) &&
    STATES.includes(choice.state) &&
    SORTS.includes(choice.sort) &&
    typeof choice.query === "string" &&
    isNames(choice.labels) &&
    (choice.authors === undefined || isNames(choice.authors))
  );
}

export function readViews(): SavedView[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(STORE_KEY) ?? "[]");
    if (!Array.isArray(stored)) return [];
    // A view from before the choice of authors has none.
    return stored
      .filter(isView)
      .map((view) => ({ ...view, choice: { ...FIRST_CHOICE, ...view.choice } }));
  } catch {
    return [];
  }
}

/** False when this device does not keep the views. */
export function writeViews(views: readonly SavedView[]): boolean {
  try {
    localStorage.setItem(STORE_KEY, JSON.stringify(views));
    return true;
  } catch {
    return false;
  }
}
