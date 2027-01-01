"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall } from "@/features/local-engine";
import type { AccountComputer, ConnectedComputer, EmailSignIn, LinkAccess } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { accountProblemText } from "../text";
import { AccessSelect } from "./AccessSelect";

/**
 * Connects to another computer of the account without a code from there.
 * The service asks for a sign-in by email first, and the other computer can ask for an approval.
 */
export function AccountConnectDialog({
  computer,
  emailSignIn,
  onConnected,
}: {
  computer: AccountComputer;
  emailSignIn: EmailSignIn;
  onConnected: () => void;
}) {
  const [open, setOpen] = React.useState(false);
  const [email, setEmail] = React.useState("");
  const [code, setCode] = React.useState("");
  const [access, setAccess] = React.useState<LinkAccess>("approval-required");
  /** The person goes back to the email, for another address or a new code. */
  const [restart, setRestart] = React.useState(false);
  const [waiting, setWaiting] = React.useState<string | null>(null);
  const [pending, setPending] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const step = restart || emailSignIn.status === "off" ? "email" : emailSignIn.status;

  const change = (next: boolean) => {
    if (pending) return;
    setOpen(next);
    setCode("");
    setRestart(false);
    setWaiting(null);
    setProblem(null);
  };
  const connect = async () => {
    const answer = await engineCall<ConnectedComputer>("connect", "connectComputer", computer.id, access);
    if (answer.status === "waiting") return setWaiting(answer.code);
    toast.success(msg("computer_links.connect.done", { name: answer.name }), { toastId: "computer-links" });
    setOpen(false);
    setWaiting(null);
    onConnected();
  };
  const next = async () => {
    setPending(true);
    setProblem(null);
    try {
      if (step === "email") {
        await engineCall<void>("connect", "sendEmailCode", email.trim());
        setRestart(false);
      } else if (step === "code_sent") await engineCall<void>("connect", "confirmEmailCode", code.trim());
      else await connect();
    } catch (error) {
      setWaiting(null);
      const reason = error instanceof EngineError ? error.reason : undefined;
      // A sign-out, or a link that the list shows, also closes this dialog, so these messages cannot be in it.
      const done = msg("computer_links.connect.done", { name: computer.name });
      if (reason === "link_stays") toast.error(`${done} ${msg("t3_connect.sign_out_links")}`, { toastId: "computer-links" });
      if (reason === "not_ended_there") toast.info(msg("computer_links.not_ended_there"), { toastId: "computer-links" });
      if (reason === "already_linked") toast.info(done, { toastId: "computer-links" });
      // The list can be old, and a lost answer can hide a link that was made.
      if (step === "signed_in") onConnected();
      if (reason === "already_linked") setOpen(false);
      else setProblem(accountProblemText(reason === "link_stays" || reason === "not_ended_there" ? "email_sign_in" : reason));
    } finally {
      setCode("");
      setPending(false);
    }
  };
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        aria-label={msg("computer_links.account.connect", { name: computer.name })}
        onClick={() => change(true)}
      >
        {msg("computer_links.connect.confirm")}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={change}
        title={msg("computer_links.account.connect", { name: computer.name })}
        description={
          emailSignIn.status !== "off" && step !== "email"
            ? msg(`computer_links.account.${step}`, { email: emailSignIn.email })
            : msg("computer_links.account.email_step")
        }
        confirmLabel={msg(
          step === "email"
            ? "computer_links.account.send_code"
            : step === "code_sent"
              ? "t3_connect.sign_in"
              : "computer_links.connect.confirm",
        )}
        cancelLabel={msg("computer_links.cancel")}
        confirmDisabled={(step === "email" && !email.trim()) || (step === "code_sent" && !code.trim())}
        pending={pending}
        pendingName="computer-link"
        onConfirm={() => void next()}
      >
        <div className="flex min-w-0 flex-col gap-2">
          {step === "email" && (
            <Input
              type="email"
              autoComplete="email"
              dir="ltr"
              value={email}
              disabled={pending}
              onChange={(event) => setEmail(event.target.value)}
              aria-label={msg("computer_links.account.email")}
              placeholder={msg("computer_links.account.email")}
            />
          )}
          {step === "code_sent" && (
            <Input
              inputMode="numeric"
              autoComplete="one-time-code"
              dir="ltr"
              value={code}
              disabled={pending}
              onChange={(event) => setCode(event.target.value)}
              aria-label={msg("computer_links.account.code")}
              placeholder={msg("computer_links.account.code")}
            />
          )}
          {step === "signed_in" && (
            <AccessSelect
              value={access}
              onChange={setAccess}
              label={msg("computer_links.account.access")}
              disabled={pending}
            />
          )}
          {waiting && (
            <p role="status" className="text-xs text-pretty text-foreground">
              {msg("computer_links.account.waiting", { code: waiting })}
            </p>
          )}
          {problem && <InlineErrorRow message={problem} />}
          {step !== "email" && (
            <Button
              size="sm"
              variant="ghost"
              className="self-start"
              disabled={pending}
              onClick={() => {
                setRestart(true);
                setWaiting(null);
                setProblem(null);
              }}
            >
              {msg("computer_links.account.restart")}
            </Button>
          )}
        </div>
      </ConfirmDialog>
    </>
  );
}
