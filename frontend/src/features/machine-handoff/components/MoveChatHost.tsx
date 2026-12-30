"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { HandoffComputer, HandoffOptions } from "@/features/local-engine/types";
import { useSettingsActions } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { onOpenMove } from "../lib/open-move";
import type { Machine } from "../types";
import { MoveChatDialog } from "./MoveChatDialog";

type Read = { load: "loading" | "failed"; options: null } | { load: "ready"; options: HandoffOptions };

const LOADING: Read = { load: "loading", options: null };

/** One computer can have the repository in two projects, so its own id is not enough. */
const idOf = ({ environmentId, projectId }: HandoffComputer) => `${environmentId} ${projectId ?? ""}`;

const toMachine = (computer: HandoffComputer): Machine => ({
  id: idOf(computer),
  name: computer.name,
  block: computer.block,
  // The engine moves a chat only to a computer that has its repository.
  needsRepository: false,
});

/** The one move dialog of the app. The menu of a chat opens it through `openMove`. */
export function MoveChatHost() {
  const { openTo } = useSettingsActions();
  const [chatId, setChatId] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState(false);
  const [read, setRead] = React.useState<Read>(LOADING);
  const reads = React.useRef(0);

  const readOptions = React.useCallback((id: string) => {
    const mine = ++reads.current;
    setRead(LOADING);
    engineCall<HandoffOptions>("handoff", "options", id).then(
      (options) => mine === reads.current && setRead({ load: "ready", options }),
      () => mine === reads.current && setRead({ load: "failed", options: null }),
    );
  }, []);

  React.useEffect(
    () =>
      onOpenMove((id) => {
        setChatId(id);
        setOpen(true);
        readOptions(id);
      }),
    [readOptions],
  );

  const move = async ({ id }: Machine) => {
    const target = read.options?.computers.find((computer) => idOf(computer) === id);
    if (!chatId || !target) return;
    try {
      await engineCall<void>("handoff", "start", chatId, target.environmentId, ...(target.projectId ? [target.projectId] : []));
    } catch {
      toast.error(msg("machine_handoff.action_failed"), { toastId: "machine-handoff" });
    }
  };

  const { options } = read;
  return (
    <MoveChatDialog
      open={open}
      onOpenChange={setOpen}
      load={read.load}
      machines={(options?.computers ?? []).map(toMachine)}
      contents={options && { messages: options.messages, code: options.code }}
      working={options?.waits ?? false}
      onMove={(machine) => void move(machine)}
      onRetry={() => chatId && readOptions(chatId)}
      onLinkComputer={() => openTo("security")}
    />
  );
}
