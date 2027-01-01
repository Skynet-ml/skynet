"use client";

import { useRouter } from "next/navigation";
import * as React from "react";

import { engineCall, EngineError } from "@/features/local-engine";
import { knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import { isReference, SecretPlace } from "@/features/local-engine/secret-place";
import type {
  LinkAccess,
  LinkedComputer,
  LinkProblem,
  SecretReference,
} from "@/features/local-engine/types";
import { HandoffRequestCard } from "@/features/machine-handoff";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import type { AgentRequest } from "@/shared/ui/agent/types";
import { ArrowSquareOut, ChatsCircle, CheckCircle, Desktop, Key, Megaphone, WarningCircle } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Bone, TextBone } from "@/shared/ui/skeleton";
import { PairedFields } from "@/shared/ui/paired-may";

import { visibleText } from "../lib/exact-value";
import { pageHost, SecretFields, type SecretField } from "./ChatSecretCard";
import { closeSentReport, ReportRequestCard, sentReference } from "./ReportRequestCard";
import { SecretCardFrame } from "./SecretRequestCard";

// The engine says nothing about a chat after its turn, so the state after an answer stays here.
const answers = new Map<string, AgentRequest>();

/** A request with its newest state, and the way to answer it. */
function useAnswer(request: AgentRequest) {
  const [, show] = React.useReducer((count: number) => count + 1, 0);
  const [busy, setBusy] = React.useState(false);
  /** The reason of the last answer that did not work, or null. */
  const [failure, setFailure] = React.useState<string | null>(null);
  const note = (next: AgentRequest) => {
    answers.set(next.id, next);
    show();
  };
  const answer = async (send: () => Promise<AgentRequest>) => {
    setBusy(true);
    setFailure(null);
    try {
      note(await send());
      return true;
    } catch (error) {
      setFailure((error instanceof EngineError && error.reason) || "unknown");
      // Another window can have the answer, or the agent stopped. Then the card shows that.
      try {
        const now = await engineCall<AgentRequest>("requests", "read", request.chat_id, request.id);
        if (now.status !== "pending") note(now);
      } catch {
        // The card keeps the failure of the answer.
      }
      return false;
    } finally {
      setBusy(false);
    }
  };
  const shown = request.status === "pending" ? (answers.get(request.id) ?? request) : request;
  return { shown, busy, failure, answer };
}

/** What an agent on this computer asked for in its turn, and the chats that it started, oldest first. */
export function AgentRequestCards({ requests }: { requests: readonly AgentRequest[] }) {
  return requests.map((request) => {
    switch (request.kind) {
      case "secret":
        return <SecretCard key={request.id} request={request} />;
      case "link":
        return <LinkCard key={request.id} request={request} />;
      case "handoff":
        return <HandoffRequestCard key={request.id} request={request} />;
      case "feedback":
        return (
          <PairedFields key={request.id} call="POST /local/engine/v1/requests/closeReport">
            <ReportCard request={request} />
          </PairedFields>
        );
      case "chat":
        return <StartedChat key={request.id} chatId={request.target_chat_id ?? ""} />;
    }
  });
}

/** One line for a request that needs no answer here. */
function Line({
  icon: Icon,
  bad = false,
  children,
  action,
}: {
  icon: typeof Key;
  bad?: boolean;
  children: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <div
      role="status"
      className={cn(
        "flex min-w-0 items-center gap-2 text-[0.8125rem]",
        bad ? "text-destructive" : "text-muted-foreground",
      )}
    >
      <Icon className="size-3.5 shrink-0" aria-hidden="true" />
      <span dir="auto" className="min-w-0 [overflow-wrap:anywhere]">
        {children}
      </span>
      {action}
    </div>
  );
}

function SecretCard({ request }: { request: AgentRequest }) {
  const { shown, busy, failure, answer } = useAnswer(request);
  const label = visibleText(request.label ?? "");
  const url = request.url ?? "";
  const single = !request.fields?.length;
  const fields: readonly SecretField[] = single
    ? [{ name: "", label, placeholder: request.placeholder }]
    : request.fields!;
  const [values, setValues] = React.useState<Record<string, string>>({});
  const [place, setPlace] = React.useState<SecretReference | null>(null);
  const maySave = usePairedMay("POST /local/engine/v1/requests/saveSecret");
  const mayReference = usePairedMay("POST /local/engine/v1/requests/saveReference");
  const maySkip = usePairedMay("POST /local/engine/v1/requests/declineSecret");

  if (shown.status !== "pending" || !shown.answerable || !isLocalMode()) {
    switch (shown.status) {
      case "saved":
        return <Line icon={CheckCircle}>{formatMsg("agent.request.secret_saved", { label })}</Line>;
      case "declined":
        return <Line icon={Key}>{formatMsg("agent.request.secret_declined", { label })}</Line>;
      case "pending":
        return <Line icon={Key}>{formatMsg("agent.request.secret_elsewhere", { label })}</Line>;
      default:
        return <Line icon={Key}>{formatMsg("agent.request.secret_cancelled", { label })}</Line>;
    }
  }

  const typed = Object.fromEntries(
    fields.flatMap(({ name }) => {
      const value = values[name]?.trim();
      return value ? [[name, value]] : [];
    }),
  );
  const complete = place
    ? mayReference && isReference(place)
    : maySave && fields.every(({ name, optional }) => optional || typed[name]) && Object.keys(typed).length > 0;
  const secretFields = (
    <SecretFields
      fields={fields}
      labelled={!single}
      values={values}
      onChange={(name, value) => setValues((old) => ({ ...old, [name]: value }))}
      invalid={failure !== null}
      disabled={busy || !maySave}
    />
  );
  return (
    <SecretCardFrame
      title={formatMsg("agent.secret_card.asks_for", { label })}
      purpose={request.reason ?? ""}
      busy={busy}
      canSave={complete}
      canSkip={maySkip}
      saveLabel={msg("agent.tool.request_secret.confirm")}
      failed={failure !== null}
      failedText={failure === "reference_unreadable" ? msg("secret_sources.unreadable") : undefined}
      onSave={async (event) => {
        event.preventDefault();
        if (!complete) return;
        const saved = await answer(() =>
          place
            ? engineCall<AgentRequest>("requests", "saveReference", request.chat_id, request.id, place)
            : engineCall<AgentRequest>("requests", "saveSecret", request.chat_id, request.id, typed),
        );
        if (saved) setValues({});
      }}
      onSkip={() =>
        void answer(() => engineCall<AgentRequest>("requests", "declineSecret", request.chat_id, request.id))
      }
    >
      <PageLink url={url} />
      {single && mayReference ? (
        <SecretPlace value={place} onChange={setPlace} disabled={busy}>
          {secretFields}
        </SecretPlace>
      ) : (
        secretFields
      )}
      {request.delivery === "file" ? (
        <p role="note" className="text-[0.75rem] text-foreground">
          {msg("agent.secret_card.file_warning")}
        </p>
      ) : (
        <p className="text-[0.6875rem] text-muted-foreground">{msg("agent.secret_card.reference_hint")}</p>
      )}
    </SecretCardFrame>
  );
}

/** The page where the user gets the secret. */
function PageLink({ url }: { url: string }) {
  const host = pageHost(url);
  if (!host) return null;
  return (
    <Button size="sm" variant="outline" asChild className="self-start">
      <a href={url} target="_blank" rel="noopener noreferrer">
        <ArrowSquareOut aria-hidden className="size-3.5 rtl:-scale-x-100" />
        {formatMsg("agent.secret_card.get_it", { host })}
      </a>
    </Button>
  );
}

const ACCESS_KEYS = {
  "read-only": "agent.tool.settings.read_only",
  "approval-required": "agent.mode.supervised.label",
  "auto-accept-edits": "agent.mode.auto_accept_edits.label",
  auto: "agent.mode.auto.label",
  "full-access": "agent.mode.full_access.label",
} as const satisfies Record<LinkAccess, string>;

function accessText(access: string | undefined): string | null {
  return access && Object.hasOwn(ACCESS_KEYS, access) ? msg(ACCESS_KEYS[access as LinkAccess]) : null;
}

const LINK_PROBLEMS = {
  not_a_code: "agent.link_card.bad_code",
  code_refused: "agent.link_card.bad_code",
  unreachable: "machine_handoff.reason_offline",
  old_app: "machine_handoff.reason_old_app",
  self: "agent.link_card.self",
  disabled: "agent.link_card.disabled",
  unknown: "agent.link_card.failed",
} as const satisfies Record<LinkProblem, string>;

const linkProblem = (reason: string) =>
  msg(LINK_PROBLEMS[Object.hasOwn(LINK_PROBLEMS, reason) ? (reason as LinkProblem) : "unknown"]);

function LinkCard({ request }: { request: AgentRequest }) {
  const { shown, busy, failure, answer } = useAnswer(request);
  const access = accessText(shown.access);
  switch (shown.status) {
    case "linked": {
      const name = shown.name ?? "";
      return (
        <Line icon={CheckCircle}>
          {access
            ? formatMsg("agent.link_card.linked_access", { name, access })
            : formatMsg("agent.link_card.linked", { name })}
        </Line>
      );
    }
    case "declined":
      return <Line icon={Desktop}>{msg("agent.link_card.declined")}</Line>;
    case "failed":
      return (
        <Line icon={WarningCircle} bad>
          {msg("agent.link_card.failed")}
        </Line>
      );
    case "pending":
      if (!shown.answerable || !isLocalMode()) return <Line icon={Desktop}>{msg("agent.link_card.elsewhere")}</Line>;
      return <LinkForm request={request} access={access} busy={busy} failure={failure} answer={answer} />;
    default:
      return <Line icon={Desktop}>{msg("agent.link_card.cancelled")}</Line>;
  }
}

function LinkForm({
  request,
  access,
  busy,
  failure,
  answer,
}: {
  request: AgentRequest;
  access: string | null;
  busy: boolean;
  failure: string | null;
  answer: (send: () => Promise<AgentRequest>) => Promise<boolean>;
}) {
  const [computers, setComputers] = React.useState<readonly LinkedComputer[] | "loading" | "failed">("loading");
  const [picked, setPicked] = React.useState(request.environment_id ?? "");
  const [code, setCode] = React.useState("");
  const [attempt, load] = React.useReducer((count: number) => count + 1, 0);
  const id = React.useId();
  const mayList = usePairedMay("POST /local/engine/v1/computerLinks/list");
  const mayConnect = usePairedMay("POST /local/engine/v1/computerLinks/connect");
  const mayUse = usePairedMay("POST /local/engine/v1/requests/useLinked");
  const maySkip = usePairedMay("POST /local/engine/v1/requests/declineLink");

  React.useEffect(() => {
    if (!mayList) return setComputers([]);
    let live = true;
    engineCall<readonly LinkedComputer[]>("computerLinks", "list").then(
      (list) => live && setComputers(list),
      () => live && setComputers("failed"),
    );
    return () => {
      live = false;
    };
  }, [attempt, mayList]);

  const usable = Array.isArray(computers) ? computers.filter(({ status }) => status !== "expired") : [];
  // A typed code is the later choice.
  const chosen = code.trim() ? undefined : usable.find(({ environmentId }) => environmentId === picked);
  const wanted = visibleText(request.label ?? pageHost(request.url ?? "") ?? "");
  const use = async (event: React.FormEvent) => {
    event.preventDefault();
    const newCode = code.trim();
    if (!newCode && !chosen) return;
    const linked = await answer(async () => {
      let environmentId = chosen?.environmentId;
      if (newCode) {
        // The computer stays linked when the engine refuses the answer, so a closed request stops before that.
        const now = await engineCall<AgentRequest>("requests", "read", request.chat_id, request.id);
        if (now.status !== "pending") return now;
        ({ environmentId } = await engineCall<{ environmentId: string }>("computerLinks", "connect", newCode));
        // A code works once. After this the computer is in the list, so a second try needs no code.
        setCode("");
        setPicked(environmentId);
      }
      return engineCall<AgentRequest>("requests", "useLinked", request.chat_id, request.id, environmentId);
    });
    if (!linked) load();
  };

  return (
    <SecretCardFrame
      icon={Desktop}
      title={
        wanted ? formatMsg("agent.link_card.title_named", { name: wanted }) : msg("agent.link_card.title")
      }
      purpose={request.reason ?? ""}
      busy={busy}
      canSave={mayUse && Boolean(code.trim() ? mayConnect : chosen)}
      canSkip={maySkip}
      saveLabel={msg("agent.link_card.link")}
      failed={failure !== null}
      failedText={failure === null ? undefined : linkProblem(failure)}
      onSave={use}
      onSkip={() =>
        void answer(() => engineCall<AgentRequest>("requests", "declineLink", request.chat_id, request.id))
      }
    >
      {request.hint && (
        <p dir="auto" className="text-[0.75rem] text-muted-foreground">
          {visibleText(request.hint)}
        </p>
      )}
      {access && (
        <p className="text-[0.75rem] text-foreground">{formatMsg("agent.link_card.access", { access })}</p>
      )}
      {computers === "loading" && (
        <div role="status" aria-label={msg("machine_handoff.loading")} className="flex min-h-11 items-center gap-3 border border-border/60 px-3 py-2">
          <Bone className="size-4 rounded-full" />
          <Bone className="size-4" />
          <span className="text-sm">
            <TextBone>{msg("machine_handoff.computers")}</TextBone>
          </span>
        </div>
      )}
      {computers === "failed" && (
        <InlineErrorRow
          title={msg("machine_handoff.list_failed")}
          message={msg("machine_handoff.list_failed_hint")}
          action={
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => {
                setComputers("loading");
                load();
              }}
            >
              {msg("machine_handoff.retry")}
            </Button>
          }
        />
      )}
      {usable.length > 0 && (
        <fieldset disabled={busy || !mayUse} className="flex max-h-56 min-w-0 flex-col gap-2 overflow-y-auto">
          <legend className="sr-only">{msg("machine_handoff.computers")}</legend>
          {usable.map(({ environmentId, name, status }) => (
            <label
              key={environmentId}
              className={cn(
                "flex min-h-11 cursor-pointer items-center gap-3 border border-border/60 px-3 py-2 transition-colors hover:bg-accent/40",
                "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-inset has-[:focus-visible]:ring-ring",
                chosen?.environmentId === environmentId && "border-primary-fill bg-accent/55",
              )}
            >
              <input
                type="radio"
                name={`${id}-computer`}
                value={environmentId}
                checked={chosen?.environmentId === environmentId}
                onChange={() => {
                  setPicked(environmentId);
                  setCode("");
                }}
                className="size-4 shrink-0 accent-[var(--primary)]"
              />
              <Desktop className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              <span className="flex min-w-0 flex-1 flex-col items-start">
                <span dir="auto" title={name} className="max-w-full truncate text-sm font-medium">
                  {name}
                </span>
                {status === "offline" && (
                  <span className="text-xs text-muted-foreground">{msg("machine_handoff.block_offline")}</span>
                )}
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <label htmlFor={`${id}-code`} className="text-[0.75rem] text-foreground">
        {msg(usable.length ? "agent.link_card.code_other" : "agent.link_card.code")}
      </label>
      <Input
        id={`${id}-code`}
        type="password"
        dir="ltr"
        autoComplete="off"
        spellCheck={false}
        value={code}
        onChange={(event) => setCode(event.target.value)}
        aria-describedby={`${id}-hint`}
        disabled={busy || !mayConnect || !mayUse}
        className="font-mono"
      />
      <p id={`${id}-hint`} className="text-[0.6875rem] text-muted-foreground">
        {msg("agent.link_card.code_hint")}
      </p>
    </SecretCardFrame>
  );
}

/** A report of a problem that the user asked the agent to write. */
function ReportCard({ request }: { request: AgentRequest }) {
  const paired = usePairedBrowser();
  const state = useAnswer(request);
  const { shown, failure, answer } = state;
  const { id, chat_id: chatId } = request;
  const reference = sentReference(id);
  const waits = shown.status === "pending" && shown.answerable && isLocalMode();
  const tellAgent = () => void answer(() => closeSentReport(chatId, id));
  const tellLate = React.useEffectEvent(tellAgent);
  React.useEffect(() => {
    // The page can close between the send and the answer. Then the agent still waits.
    if (waits && sentReference(id)) tellLate();
  }, [chatId, id, waits]);
  if (reference && waits && failure !== null)
    return (
      <Line
        icon={WarningCircle}
        action={
          <Button size="xs" variant="outline" onClick={tellAgent}>
            {msg("artifacts.retry")}
          </Button>
        }
      >
        {formatMsg("agent.report_card.not_told", { reference })}
      </Line>
    );
  if (reference)
    return <Line icon={CheckCircle}>{formatMsg("agent.report_card.sent", { reference })}</Line>;
  if (shown.status === "declined") return <Line icon={Megaphone}>{msg("agent.report_card.declined")}</Line>;
  if (shown.status !== "pending" && reference === "")
    return (
      <Line icon={Megaphone}>{formatMsg("agent.report_card.held", { setting: msg("telemetry.label") })}</Line>
    );
  if (shown.status !== "pending") return <Line icon={Megaphone}>{msg("agent.report_card.closed")}</Line>;
  // A report goes to Skynet through the owner's account, which a paired browser may not use.
  if (!shown.answerable || !request.report || !isLocalMode() || paired)
    return <Line icon={Megaphone}>{msg("agent.report_card.elsewhere")}</Line>;
  return <ReportRequestCard request={request} report={request.report} {...state} />;
}

/** A chat that the agent started, with the way to it. */
function StartedChat({ chatId }: { chatId: string }) {
  const router = useRouter();
  const title = React.useSyncExternalStore(
    onEngineChats,
    () => knownEngineChat(chatId)?.title ?? "",
    () => "",
  );
  if (!chatId) return null;
  return (
    <Line
      icon={ChatsCircle}
      action={
        <Button size="xs" variant="outline" onClick={() => router.push(chatHref(chatId))}>
          {msg("chat_schedule.open_chat")}
        </Button>
      }
    >
      {title ? formatMsg("agent.request.chat_started_named", { title }) : msg("agent.request.chat_started")}
    </Line>
  );
}
