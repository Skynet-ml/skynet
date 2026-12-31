"use client";

import type { StatusTone } from "@/shared/ui/status-badge";
import type { ChecksState, ReviewDecision } from "../types";

export { StateIcon, stateName } from "@/shared/ui/pull-state";

export const CHECKS_TONE: Record<ChecksState, StatusTone> = {
  passing: "success",
  failing: "failed",
  pending: "running",
  none: "cancelled",
};
export const REVIEW_TONE: Record<ReviewDecision, StatusTone> = {
  approved: "success",
  "changes-requested": "failed",
  "review-required": "pending",
  none: "cancelled",
};
