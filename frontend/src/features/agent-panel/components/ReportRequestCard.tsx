"use client";

import * as React from "react";

import { Attachment, sendFeedback } from "@/features/ask-for-help/report";
import { engineCall } from "@/features/local-engine";
import type { ReportSteps } from "@/features/local-engine/chat-stream";
import type { ManagedPolicySummary } from "@/features/local-engine/types";
import { ManagedNote, useManagedPolicy } from "@/features/managed-policy";
import { readDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatMsg, msg } from "@/shared/lib/messages";
import type { AgentRequest } from "@/shared/ui/agent/types";
import { Megaphone } from "@/shared/ui/icons";

import { visibleText } from "../lib/exact-value";
import { SecretCardFrame } from "./SecretRequestCard";

const SENT_KEY = "skynet.sent-reports";
const SENT_MAX = 200;
/** For a browser without storage. */
const sentHere = new Map<string, string>();

function keptReports(): Array<[string, string]> {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(SENT_KEY) ?? "[]");
    if (!Array.isArray(saved)) return [];
    return saved.filter(
      (entry): entry is [string, string] =>
        Array.isArray(entry) && typeof entry[0] === "string" && typeof entry[1] === "string",
    );
  } catch {
    return [];
  }
}

/** The reference of a report that the Skynet team has, or "" for one that stayed on this computer. The engine does not know it, so it stays here after a reload. */
export const sentReference = (id: string): string | undefined =>
  sentHere.get(id) ?? keptReports().find(([each]) => each === id)?.[1];

function keepReference(id: string, reference: string): void {
  sentHere.set(id, reference);
  try {
    window.localStorage.setItem(SENT_KEY, JSON.stringify([...keptReports(), [id, reference]].slice(-SENT_MAX)));
  } catch {
    // Without storage the reference stays until the page closes.
  }
}

/** Answer "send" in the engine. It keeps the report and sends nothing itself, because its own telemetry is off. */
export const closeSentReport = (chatId: string, id: string) =>
  engineCall<AgentRequest>("requests", "closeReport", chatId, id, "send");

/** The hosted route refuses a longer message or item. */
const MAX_MESSAGE = 8_000;
const MAX_CONTENT = 60_000;

type Report = NonNullable<AgentRequest["report"]>;

const KINDS = {
  bug: "agent.report_card.bug",
  confusing: "agent.report_card.confusing",
  missing_capability: "agent.report_card.missing_capability",
  wrong_docs: "agent.report_card.wrong_docs",
  other: "agent.report_card.other",
} as const satisfies Record<Report["kind"], string>;

/** The exact message that goes out. */
function reportText(report: Report): string {
  const parts = [
    [msg("agent.report_card.expected"), report.expected],
    [msg("agent.report_card.actual"), report.actual],
    [msg("agent.report_card.workaround"), report.workaround],
  ].flatMap(([label, text]) => (text?.trim() ? [`${label}\n${text.trim()}`] : []));
  return [`${msg(KINDS[report.kind] ?? KINDS.other)}: ${report.subject}`, ...parts].join("\n\n");
}

/** One line for each step, the newest part when it is too long. */
function stepsText({ steps, truncated }: ReportSteps): string {
  const lines = steps.map(({ turn, type, tool, outcome, duration_ms, length, text }) =>
    [
      [
        `#${turn}`,
        type,
        tool,
        outcome,
        duration_ms !== undefined && `${duration_ms} ms`,
        length !== undefined && `${length} chars`,
      ]
        .filter(Boolean)
        .join(" "),
      text,
    ]
      .filter(Boolean)
      .join("\n"),
  );
  return [...(truncated ? ["[...]"] : []), ...lines].join("\n");
}

/** A report that waits: its exact text, what can go with it, and the way to send it to the Skynet team. */
export function ReportRequestCard({
  request,
  report,
  busy,
  failure,
  answer,
}: {
  request: AgentRequest;
  report: Report;
  busy: boolean;
  failure: string | null;
  answer: (send: () => Promise<AgentRequest>) => Promise<boolean>;
}) {
  const message = visibleText(reportText(report)).slice(0, MAX_MESSAGE);
  const items = [
    { id: "outline", label: msg("agent.report_card.outline"), steps: report.outline, included: true },
    { id: "conversation", label: msg("agent.report_card.conversation"), steps: report.conversation, included: false },
  ].flatMap(({ steps, ...item }) => {
    if (!steps?.steps.length) return [];
    return [{ ...item, content: visibleText(stepsText(steps)).slice(-MAX_CONTENT) }];
  });
  const [chosen, setChosen] = React.useState(() => items.filter((item) => item.included).map((item) => item.id));
  const [notSent, setNotSent] = React.useState<string | null>(null);
  // As in T3, a report leaves the computer only where the organization allows the usage data.
  const policy = useManagedPolicy("limits.telemetry");
  const off = useDevicePrefs().localUsageData === "off";

  const send = async (event: React.FormEvent) => {
    event.preventDefault();
    setNotSent(null);
    await answer(async () => {
      // The card can be older than the policy.
      const rules = await engineCall<ManagedPolicySummary | null>("managedPolicy", "get");
      if (rules?.limits.telemetry === false) {
        setNotSent(formatMsg("managed_policy.reports", { organization: rules.organization }));
        throw new Error("not allowed");
      }
      // Another window can have the answer already. Then nothing may go out a second time.
      const now = await engineCall<AgentRequest>("requests", "read", request.chat_id, request.id);
      if (now.status !== "pending") return now;
      if (sentReference(request.id)) return closeSentReport(request.chat_id, request.id);
      // As in T3, Send then closes the card and the report stays on this computer.
      if (readDevicePrefs().localUsageData === "off") {
        const closed = await closeSentReport(request.chat_id, request.id);
        keepReference(request.id, "");
        return closed;
      }
      const sent = await sendFeedback(
        message,
        items.filter((item) => chosen.includes(item.id)),
        new AbortController().signal,
        // The server sends one email for each id, so a repeat with other steps needs another one.
        [request.chat_id, request.id, ...items.flatMap(({ id }) => (chosen.includes(id) ? [id] : []))].join(":"),
      );
      if (sent?.status !== "sent") {
        setNotSent(sent?.status === "failed" ? sent.reason : msg("ask_for_help.failed_server"));
        throw new Error("not sent");
      }
      keepReference(request.id, sent.reference);
      return closeSentReport(request.chat_id, request.id);
    });
  };

  return (
    <SecretCardFrame
      icon={Megaphone}
      title={msg("agent.report_card.title")}
      purpose={
        off && !policy
          ? formatMsg("agent.report_card.purpose_off", {
              setting: msg("telemetry.label"),
              tab: msg("legal.privacy_link"),
            })
          : msg("agent.report_card.purpose")
      }
      busy={busy}
      canSave={!policy}
      saveLabel={msg("agent.report_card.send")}
      failed={failure !== null}
      failedText={notSent ?? msg("agent.report_card.failed")}
      onSave={(event) => void send(event)}
      onSkip={() => {
        setNotSent(null);
        void answer(() =>
          engineCall<AgentRequest>("requests", "closeReport", request.chat_id, request.id, "decline"),
        );
      }}
    >
      <p
        dir="auto"
        tabIndex={0}
        className="max-h-60 overflow-y-auto text-[0.8125rem] whitespace-pre-wrap text-foreground [overflow-wrap:anywhere]"
      >
        {message}
      </p>
      {items.length > 0 && (
        <p className="text-[0.75rem] text-muted-foreground">{msg("ask_for_help.attached")}</p>
      )}
      {items.map((item) => (
        <Attachment
          key={item.id}
          attachment={item}
          checked={chosen.includes(item.id)}
          disabled={busy}
          onToggle={() =>
            setChosen((old) => (old.includes(item.id) ? old.filter((id) => id !== item.id) : [...old, item.id]))
          }
        />
      ))}
      {policy && (
        <ManagedNote
          policy={policy}
          text={formatMsg("managed_policy.reports", { organization: policy.organization })}
        />
      )}
    </SecretCardFrame>
  );
}
