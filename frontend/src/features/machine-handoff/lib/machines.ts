import type { HandoffComputer } from "@/features/local-engine/types";
import type { Machine } from "../types";

/** One computer can have the repository in two projects, so its own id is not enough. */
export const idOf = ({ environmentId, projectId }: HandoffComputer) => `${environmentId} ${projectId ?? ""}`;

export const toMachine = (computer: HandoffComputer): Machine => ({
  id: idOf(computer),
  name: computer.name,
  block: computer.block,
  // The engine moves a chat only to a computer that has its repository.
  needsRepository: false,
});
