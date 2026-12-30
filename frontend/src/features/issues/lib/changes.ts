import type { IssueSummary } from "../types";

type Listener = (issue: IssueSummary) => void;
const listeners = new Set<Listener>();

/** Tells the list, the chat header and each open copy of the issue what it is now. */
export function noteIssue(issue: IssueSummary): void {
  for (const listener of [...listeners]) listener(issue);
}

export function onIssue(listener: Listener): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}
