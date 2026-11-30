"use client";

import {
  ARTIFACT_BUDGET_EVENT,
  ARTIFACT_QUESTION_EVENT,
  setArtifactBudget,
  type ArtifactBudgetRequest,
  type ArtifactQuestion,
} from "@/features/artifacts";
import { formatCentsUsd } from "@/features/billing";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";

// The raise that the cap-reached card offers, the same as the default first cap.
const RAISE_CENTS = 500;

function usd(cents: number): string {
  return formatCentsUsd(cents, getActiveIntlLocale());
}

function neededText(request: Extract<ArtifactBudgetRequest, { kind: "budget_needed" }>): string {
  const estimate = request.estimate;
  if (!estimate) return msg("artifacts.budget.needed.text_no_estimate");
  if (estimate.byok) return msg("artifacts.budget.needed.byok");
  return msg("artifacts.budget.needed.text", { low: usd(estimate.low_cents), high: usd(estimate.high_cents) });
}

/**
 * Turn a budget request of an artifact's host into the chat's question card.
 *
 * Args:
 *   request: A first cap with its default and its estimate, or a reached cap with its spend.
 *
 * Returns:
 *   The question. Its one choice sets or raises the cap; a dismiss sets nothing.
 *   Either answer lets the host ask again on a later call.
 */
export function budgetQuestion(request: ArtifactBudgetRequest): ArtifactQuestion {
  const capCents = request.kind === "budget_needed" ? request.defaultCapCents : request.capCents + RAISE_CENTS;
  const label =
    request.kind === "budget_needed"
      ? msg("artifacts.budget.set", { amount: usd(capCents) })
      : msg("artifacts.budget.raise", { amount: usd(capCents) });
  return {
    id: `budget:${request.artifactId}`,
    artifactId: request.artifactId,
    title: msg(request.kind === "budget_needed" ? "artifacts.budget.needed.title" : "artifacts.budget.reached.title"),
    text:
      request.kind === "budget_needed"
        ? neededText(request)
        : msg("artifacts.budget.reached.text", { spent: usd(request.spentCents), cap: usd(request.capCents) }),
    choices: [{ id: String(capCents), label }],
    choose: async (choiceId) => {
      if (!choiceId) {
        request.done();
        return true;
      }
      return setArtifactBudget(request.artifactId, capCents).then(
        () => {
          request.done();
          return true;
        },
        () => false,
      );
    },
  };
}

let listening = false;

/**
 * Show each artifact budget request as a question under the artifact's card
 * in the chat. The pane never shows it. Safe to call more than once.
 */
export function listenForBudgetQuestions(): void {
  if (listening || typeof window === "undefined") return;
  listening = true;
  window.addEventListener(ARTIFACT_BUDGET_EVENT, (event) => {
    const request = (event as CustomEvent<ArtifactBudgetRequest>).detail;
    if (!request || typeof request.artifactId !== "string") return;
    window.dispatchEvent(new CustomEvent(ARTIFACT_QUESTION_EVENT, { detail: budgetQuestion(request) }));
  });
}
