import type { HandoffFailure } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import type { MachineBlock } from "./types";

/** The word for one, or for the number. */
export const counted = (name: "messages" | "files" | "commits", count: number) =>
  msg(`machine_handoff.${name}_${count === 1 ? "one" : "many"}`, { count });

const FAILURES: readonly unknown[] = [
  "offline",
  "old_app",
  "not_linked",
  "read_only",
  "not_git",
  "no_repository",
  "conflicts",
  "too_large",
  "lfs",
  "submodule",
  "folder_taken",
  "unknown",
] satisfies HandoffFailure[];

/** False for the other reasons that the engine has for a refusal. */
export const isFailure = (reason: unknown): reason is HandoffFailure => FAILURES.includes(reason);

/** Why a move did not work, as a full sentence. */
export const failureText = (reason: HandoffFailure) => msg(`machine_handoff.reason_${reason}`);

/** Why a computer cannot take the chat, and what helps. */
export const blockText = (block: MachineBlock) =>
  block === "offline" || block === "old_app" || block === "no_agent" || block === "busy"
    ? msg(`machine_handoff.block_${block}`)
    : failureText(block);
