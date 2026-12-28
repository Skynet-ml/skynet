"use client";

/** What the chat header says about phone control. */

import * as React from "react";

import {
  connectedPhones,
  isolateName,
  type PhoneControlBridge,
  usePhoneControlBridge,
  useRemoteControl,
} from "@/shared/hooks/use-remote-control";
import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import {
  disconnectRemotePhone,
  endRemoteTerminal,
  getRemoteTerminals,
  setRemoteChat,
  type RemoteControlState,
} from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { DeviceMobile } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

const TERMINALS_KEY = "local:remote-terminals";
const TERMINALS_POLL_MS = 5_000;

/** One line about a phone, with the button that ends what it does. */
function PhoneLine({
  text,
  action,
  actionLabel,
  onAction,
}: {
  text: string;
  action: string;
  /** The full name of the button, for a screen reader. */
  actionLabel: string;
  onAction: () => void;
}) {
  return (
    <span className="flex min-w-0 items-center gap-1.5 text-xs text-foreground">
      <span className="size-2 shrink-0 rounded-full bg-primary" aria-hidden="true" />
      <span role="status" title={text} className="min-w-0 max-w-48 truncate">
        {text}
      </span>
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-6 shrink-0 px-2"
        aria-label={actionLabel}
        onClick={onAction}
      >
        {action}
      </Button>
    </span>
  );
}

/**
 * Show in the chat header that phone control is on, which phones are connected or have a terminal
 * open, and whether this chat is on the phone. It shows nothing while phone control is off and in a web browser.
 *
 * Args:
 *   conversationId: The saved chat's key; null before the chat is saved.
 */
export function PhoneControlStatus({ conversationId }: { conversationId: string | null }) {
  const bridge = usePhoneControlBridge();
  return bridge ? <Status bridge={bridge} conversationId={conversationId} /> : null;
}

function Status({
  bridge,
  conversationId,
}: {
  bridge: PhoneControlBridge;
  conversationId: string | null;
}) {
  const { state, busy, change } = useRemoteControl(bridge);
  if (!state?.enabled) return null;
  return (
    <>
      {connectedPhones(state).map(({ phone_id, name }) => (
        <PhoneLine
          key={phone_id}
          text={msg("settings.phone.connected", { name: isolateName(name) })}
          action={msg("settings.phone.disconnect")}
          actionLabel={msg("settings.phone.disconnect_aria", { name: isolateName(name) })}
          onAction={() => void change(() => disconnectRemotePhone(phone_id))}
        />
      ))}
      {state.terminal && <PhoneTerminals change={change} />}
      <ChatOnPhone state={state} busy={busy} change={change} conversationId={conversationId} />
    </>
  );
}

/** One line for each terminal that a phone has open. A terminal stays open while its phone is away. */
function PhoneTerminals({ change }: Pick<ReturnType<typeof useRemoteControl>, "change">) {
  const { data: terminals, reload } = useCachedResource(TERMINALS_KEY, getRemoteTerminals);
  React.useEffect(() => {
    const timer = setInterval(() => {
      prefetchResource(TERMINALS_KEY, getRemoteTerminals).catch(() => undefined);
    }, TERMINALS_POLL_MS);
    return () => clearInterval(timer);
  }, []);
  // A new read drops an older one that still runs, so an ended terminal does not come back.
  const end = (id: string) => change(() => endRemoteTerminal(id).finally(reload));
  return terminals?.map(({ id, phone_name }) => (
    <PhoneLine
      key={id}
      text={msg("agent.phone.terminal_open", { name: isolateName(phone_name) })}
      action={msg("agent.phone.end_terminal")}
      actionLabel={msg("agent.phone.end_terminal_aria", { name: isolateName(phone_name) })}
      onAction={() => void end(id)}
    />
  ));
}

/** The phone icon of the header. For a chat of this computer it is the "Not on the phone" switch. */
function ChatOnPhone({
  state,
  busy,
  change,
  conversationId,
}: Pick<ReturnType<typeof useRemoteControl>, "busy" | "change"> & {
  state: RemoteControlState;
  conversationId: string | null;
}) {
  const chat = conversationId ? parseSourceKey(conversationId) : null;
  // A chat in the cloud is not a chat of this computer, and a new chat has no id yet.
  if (chat?.source !== "local")
    return (
      <span role="img" aria-label={msg("agent.phone.on")} title={msg("agent.phone.on")}>
        <DeviceMobile className="size-3.5 text-muted-foreground" aria-hidden="true" />
      </span>
    );
  const out = !(state.chats[chat.id] ?? state.all_chats);
  return (
    <TooltipButton tooltip={msg(out ? "agent.phone.put_back" : "agent.phone.take_out")}>
      <Button
        type="button"
        variant="ghost"
        size={out ? "sm" : "icon-xs"}
        aria-pressed={out}
        aria-label={msg("agent.phone.not_on_phone")}
        // To put it back needs the dialog, so a second click must wait. To take it out always works.
        disabled={busy && out}
        onClick={() => void change(() => setRemoteChat(chat.id, out))}
        className={cn(
          "shrink-0 text-muted-foreground hover:text-foreground",
          out && "h-6 gap-1 px-1.5 text-xs",
        )}
      >
        <DeviceMobile className="size-3.5" aria-hidden="true" />
        {out && msg("agent.phone.not_on_phone")}
      </Button>
    </TooltipButton>
  );
}
