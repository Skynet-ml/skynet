/*
 * The question on every Mac app start with no CLI signed in: connect the
 * user's own coding CLIs, or close it and keep the remote models. Pure, so the gate is tested without a
 * browser; the folder statuses come from the local-usage setup store.
 */

/** What the user answered: they picked a CLI to connect, or kept the remote models. */
export type CliConnectAnswer = "connect" | "remote";

const ANSWER_KEY = "app.cli-connect.answer";

/** The stored answer, or null when the user never answered (or storage is blocked). */
export function readCliConnectAnswer(): CliConnectAnswer | null {
  try {
    const value = window.sessionStorage.getItem(ANSWER_KEY);
    return value === "connect" || value === "remote" ? value : null;
  } catch {
    return null;
  }
}

/** Store the answer for this app launch: a reload stays quiet, and the next start asks again. */
export function writeCliConnectAnswer(answer: CliConnectAnswer): void {
  try {
    window.sessionStorage.setItem(ANSWER_KEY, answer);
  } catch {
    // Blocked storage: the question can show once more next time, which is harmless.
  }
}

/** The login-folder status of one CLI, as the local-usage setup store reads it; null before the first read. */
type FolderStatus = "not_installed" | "signed_out" | "signed_in" | "signing_in" | "error" | null;

export interface CliConnectGate {
  local: boolean;
  /** The account's setup state is read, so `intakeOpen` is final. */
  loaded: boolean;
  /** The read of the setup state failed, so `intakeOpen` is a guess. */
  loadFailed: boolean;
  /** The first-login setup shows; its own subscriptions stop asks instead. */
  intakeOpen: boolean;
  answered: boolean;
  /** Each CLI's last login-folder read. */
  folders: readonly FolderStatus[];
  /** A CLI setup runs (started elsewhere, for example in Settings). */
  running: boolean;
}

/** Whether the read of the folders may start: everything else that can say "no" said "yes". */
export function mayReadCliFolders(gate: Omit<CliConnectGate, "folders" | "running">): boolean {
  return gate.local && gate.loaded && !gate.loadFailed && !gate.intakeOpen && !gate.answered;
}

/**
 * Whether to ask now: in the Mac app, after the setup state loads, with no
 * setup open, no answer yet, and every CLI read with none signed in. A read
 * that is still out or failed never asks: the app cannot tell what the user has.
 */
export function shouldAskCliConnect(gate: CliConnectGate): boolean {
  if (!mayReadCliFolders(gate) || gate.running || gate.folders.length === 0) return false;
  return gate.folders.every((folder) => folder === "not_installed" || folder === "signed_out");
}
