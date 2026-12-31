"use client";

import { useId, useState } from "react";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Segmented } from "@/shared/ui/segmented";
import { BusyLabel } from "@/shared/ui/spinner";
import type { HelpAttachment, HelpKind, SendState } from "../types";
import { Attachment } from "./Attachment";

interface HelpDialogProps {
  /** Null while the dialog is closed. */
  kind: HelpKind | null;
  attachments: HelpAttachment[];
  send: SendState;
  /** The open chat runs on Codex, so the report can also go to OpenAI, with the logs of that chat. */
  canSendToMaker?: boolean;
  onOpenChange: (open: boolean) => void;
  /** Start the chat, or send the feedback, with only the selected attachments. */
  onSubmit: (kind: HelpKind, message: string, attachmentIds: string[], toMaker: boolean) => void;
}

/** Ask an agent about a problem, or send feedback. It shows everything that leaves the computer. */
export function HelpDialog({ kind, onOpenChange, ...rest }: HelpDialogProps) {
  return (
    <Dialog open={kind !== null} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
        {kind && <Body key={kind} kind={kind} onOpenChange={onOpenChange} {...rest} />}
      </DialogContent>
    </Dialog>
  );
}

function Body({
  kind,
  attachments,
  send,
  canSendToMaker = false,
  onOpenChange,
  onSubmit,
}: HelpDialogProps & { kind: HelpKind }) {
  const id = useId();
  const [message, setMessage] = useState("");
  const [chosen, setChosen] = useState(() =>
    attachments.filter((a) => a.included).map((a) => a.id),
  );
  const [receiver, setReceiver] = useState<"skynet" | "maker">("skynet");
  const toMaker = receiver === "maker";
  const sending = send.status === "sending";

  if (send.status === "sent")
    return (
      <>
        <DialogTitleRow title={msg("ask_for_help.sent_title")} description={msg("ask_for_help.sent_body")} />
        <p className="flex items-center gap-2 text-sm">
          <span className="text-muted-foreground">{msg("ask_for_help.reference")}</span>
          <code dir="ltr">{send.reference}</code>
          <CopyButton
            text={send.reference}
            ariaLabel={msg("ask_for_help.copy")}
            copiedAriaLabel={msg("ask_for_help.copied")}
          />
        </p>
        <DialogFooter>
          <Button type="button" className="col-span-full" onClick={() => onOpenChange(false)}>
            {msg("ask_for_help.done")}
          </Button>
        </DialogFooter>
      </>
    );

  return (
    <form
      className="contents"
      onSubmit={(event) => {
        event.preventDefault();
        if (message.trim() && !sending) onSubmit(kind, message.trim(), chosen, toMaker);
      }}
    >
      <DialogTitleRow
        title={msg(`ask_for_help.${kind}_title`)}
        description={msg(toMaker ? "ask_for_help.maker_body" : `ask_for_help.${kind}_body`)}
      />
      {kind === "feedback" && canSendToMaker && (
        <fieldset disabled={sending} className="min-w-0">
          <Segmented
            label={msg("ask_for_help.receiver")}
            value={receiver}
            onChange={setReceiver}
            options={[
              { value: "skynet", label: msg("ask_for_help.receiver_skynet"), disabled: sending },
              { value: "maker", label: msg("ask_for_help.receiver_maker"), disabled: sending },
            ]}
          />
        </fieldset>
      )}
      <Textarea
        dir="auto"
        rows={4}
        autoFocus
        value={message}
        disabled={sending}
        aria-label={msg(`ask_for_help.${kind}_field`)}
        placeholder={msg(`ask_for_help.${kind}_field`)}
        onChange={(event) => setMessage(event.target.value)}
      />
      {toMaker ? (
        <p role="note" className="text-sm text-foreground">
          {msg("ask_for_help.maker_logs")}
        </p>
      ) : (
        <section aria-labelledby={id} className="flex min-w-0 flex-col gap-1">
          <p id={id} className="text-xs text-muted-foreground">
            {msg(attachments.length > 0 ? "ask_for_help.attached" : "ask_for_help.attached_none")}
          </p>
          {attachments.map((attachment) => (
            <Attachment
              key={attachment.id}
              attachment={attachment}
              checked={chosen.includes(attachment.id)}
              disabled={sending}
              onToggle={() =>
                setChosen((now) =>
                  now.includes(attachment.id)
                    ? now.filter((other) => other !== attachment.id)
                    : [...now, attachment.id],
                )
              }
            />
          ))}
        </section>
      )}
      {send.status === "failed" && (
        <InlineErrorRow title={msg("ask_for_help.failed_title")} message={send.reason} />
      )}
      <DialogFooter>
        <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
          {msg("ask_for_help.cancel")}
        </Button>
        <Button type="submit" disabled={!message.trim() || sending} aria-busy={sending}>
          <BusyLabel busy={sending} name="help-send">
            {msg(
              toMaker
                ? "ask_for_help.maker_submit"
                : send.status === "failed"
                  ? "ask_for_help.retry"
                  : `ask_for_help.${kind}_submit`,
            )}
          </BusyLabel>
        </Button>
      </DialogFooter>
    </form>
  );
}
