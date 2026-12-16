"use client";

import * as React from "react";

import {
  CliTerminal,
  RUNNING_STEPS,
  SETUP_CLIS,
  loadLoginFolders,
  readSetups,
  subscribeSetups,
} from "@/features/local-usage";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { TerminalWindow } from "@/shared/ui/icons";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";

import { mayReadCliFolders, readCliConnectAnswer, shouldAskCliConnect, writeCliConnectAnswer } from "../lib/cli-connect";
import { useExperienceOptional } from "../providers/experience-provider";

/**
 * The one-time question on a Mac app start: connect a coding CLI the user
 * pays for, or keep the remote models. It reaches users whose first-login
 * setup is long done; for a new user the setup's subscriptions stop asks it,
 * so it never shows over the setup. Closing it in any way is an answer.
 */
export function CliConnectPrompt() {
  const experience = useExperienceOptional();
  const [answered, setAnswered] = React.useState(() => readCliConnectAnswer() !== null);
  const [open, setOpen] = React.useState(false);
  const setups = React.useSyncExternalStore(subscribeSetups, readSetups, readSetups);
  const gate = {
    local: isLocalMode(),
    loaded: !!experience?.loaded,
    loadFailed: !!experience?.loadFailed,
    intakeOpen: !!experience?.intakeOpen,
    // The setup's subscriptions stop stores its answer while this stays mounted, so read it again.
    answered: answered || (experience?.intakeOpen === false && readCliConnectAnswer() !== null),
  };
  const mayRead = mayReadCliFolders(gate);
  React.useEffect(() => {
    // Each folder read can start the helper VM, so only a user who could be asked reads.
    if (mayRead) void loadLoginFolders();
  }, [mayRead]);
  const ask =
    !open &&
    shouldAskCliConnect({
      ...gate,
      folders: SETUP_CLIS.map((cli) => setups[cli].folder),
      running: SETUP_CLIS.some((cli) => RUNNING_STEPS.has(setups[cli].step)),
    });
  if (ask) setOpen(true);

  const close = () => {
    if (readCliConnectAnswer() === null) writeCliConnectAnswer("remote");
    setAnswered(true);
    setOpen(false);
  };
  return (
    <Dialog open={open} onOpenChange={(next) => !next && close()}>
      <DialogContent className="sm:max-w-[min(34rem,92vw)]" aria-describedby="cli-connect-body">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <TerminalWindow className="size-5 text-primary" aria-hidden="true" />
            {msg("localUsage.connect.title")}
          </DialogTitle>
          <DialogDescription id="cli-connect-body">{msg("localUsage.connect.body")}</DialogDescription>
        </DialogHeader>
        <CliTerminal
          onPick={() => writeCliConnectAnswer("connect")}
          onSkip={close}
          skipLabel={msg("localUsage.terminal.keepRemote")}
          onDone={close}
        />
      </DialogContent>
    </Dialog>
  );
}
