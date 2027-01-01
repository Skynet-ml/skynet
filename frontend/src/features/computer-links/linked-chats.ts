import { EngineError } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";

/** The links of this computer changed. */
export const LINKS_EVENT = "skynet:computer-links";

/** Nobody knows if the chat started. A repeat must name the same chat. */
export const isLost = (error: unknown) =>
  !(error instanceof EngineError) || error.code === "disconnected" || error.reason === "offline";

const PROBLEMS: readonly unknown[] = [
  "offline",
  "not_linked",
  "old_app",
  "needs_full_access",
  "no_computer",
  "import_unfinished",
  "no_project",
  "no_worktree",
  "no_wsl",
  "not_added",
  "wsl_offline",
  "no_folder",
  "no_model",
];

/** Why a linked computer did not do it, and what helps. */
export const linkedProblemText = (error: unknown): string =>
  msg(`computer_links.chats.problem.${error instanceof EngineError && PROBLEMS.includes(error.reason) ? (error.reason as "offline") : "unknown"}`);
