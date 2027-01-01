"use client";

import * as React from "react";

import { isLost, LINKS_EVENT } from "@/features/computer-links/linked-chats";
import { HERE, useBalancing } from "@/features/computer-links/weights";
import { openWslFolder, wslSystem } from "@/features/computer-links/wsl-folders";
import { engineCall, EngineError } from "@/features/local-engine";
import type { LinkedComputer, LinkedStart, LinkedStartInput, LinkedStartOptions } from "@/features/local-engine/types";
import { engineModelChoice } from "@/features/local-runtime";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import type { engineFiles } from "../lib/engine-turn-input";

/** The least busy computer. No computer has this id. */
export const AUTO = "auto";
/** The Linux system in WSL that holds the folder. No computer has this id. */
const WSL = "wsl";

type StartInput = Omit<LinkedStartInput, "chatId" | "project" | "model" | "options" | "weights" | "computer" | "attachments"> & {
  /** With the bytes as base64, the form that the engine's HTTP layer reads. */
  attachments?: Awaited<ReturnType<typeof engineFiles>>;
};
type ModelOptions = Parameters<typeof engineModelChoice>[1];

interface ChatModel {
  /** The CLI model that the next turn runs. */
  id: string | null | undefined;
  /** Its account; null while the accounts load. */
  account: string | null;
}

export interface StartComputer {
  choices: ReadonlyArray<{ key: string; name: string }>;
  /** The computer that gets the chat: its id, `HERE` or `AUTO`. */
  picked: string;
  name: string;
  /** Linked computers that did not answer. */
  missing: readonly string[];
  pick: (key: string) => void;
  reload: () => void;
  /** Starts the chat. A repeat after a lost answer names the same chat. */
  start: (input: StartInput, options: ModelOptions, files: readonly string[]) => Promise<LinkedStart>;
}

const chatKey = ({ account, model }: { account: string; model: string }) => JSON.stringify([account, model]);

/**
 * Where a new chat of this folder and model can start.
 *
 * Args:
 *   sessionKey: The new chat on screen. A pick is for that chat alone.
 *   folder: The project folder of a new local chat, or null when the chat has no such choice.
 *   model: The model of the chat.
 *
 * Returns:
 *   The choice, or null when only this computer can take the chat. A folder in WSL has one: its Linux system.
 */
export function useStartComputer(sessionKey: string, folder: string | null, model: ChatModel): StartComputer | null {
  const [balancing] = useBalancing();
  const [read, setRead] = React.useState<{ linked: readonly LinkedComputer[]; options: LinkedStartOptions } | null>(null);
  const [round, setRound] = React.useState(0);
  const reload = React.useCallback(() => setRound((count) => count + 1), []);
  const system = folder === null ? null : wslSystem(folder);
  const may = usePairedMay("POST /local/engine/v1/computerLinks/start");
  const active = may && folder !== null && system === null;
  React.useEffect(() => {
    if (!active) return;
    window.addEventListener(LINKS_EVENT, reload);
    return () => window.removeEventListener(LINKS_EVENT, reload);
  }, [active, reload]);
  React.useEffect(() => {
    if (!active) return;
    let current = true;
    void (async () => {
      const linked = await engineCall<readonly LinkedComputer[]>("computerLinks", "list");
      const options = linked.length ? await engineCall<LinkedStartOptions>("computerLinks", "startOptions") : null;
      if (current) setRead(options && { linked, options });
      // Without an answer the chat starts here, as it does with no link.
    })().catch(() => current && setRead(null));
    return () => {
      current = false;
    };
  }, [active, round]);

  const { id, account } = model;
  const [known, setKnown] = React.useState<{ id: string; account: string; key: string } | null>(null);
  const linking = active && read !== null;
  React.useEffect(() => {
    if (!linking || !id || account === null) return;
    let current = true;
    engineModelChoice(id, { account }).then(
      (choice) => current && setKnown({ id, account, key: chatKey(choice) }),
      () => current && setKnown(null),
    );
    return () => {
      current = false;
    };
  }, [linking, id, account]);

  const [manual, setManual] = React.useState<{ sessionKey: string; key: string } | null>(null);
  const attempt = React.useRef<{ input: string; chatId: string } | null>(null);
  if (folder === null || !id) return null;

  const send = async (
    input: StartInput,
    modelOptions: ModelOptions,
    files: readonly string[],
    place: Pick<LinkedStartInput, "project" | "weights" | "computer">,
  ) => {
    const choice = await engineModelChoice(id, modelOptions);
    const sent = {
      ...input,
      model: chatKey(choice),
      ...(choice.options?.length ? { options: choice.options } : {}),
      ...place,
    };
    // The ids stand for the files, whose bytes can be many megabytes.
    const key = JSON.stringify([{ ...sent, attachments: undefined }, files]);
    if (attempt.current?.input !== key) attempt.current = { input: key, chatId: crypto.randomUUID() };
    try {
      const started = await engineCall<LinkedStart>("computerLinks", "start", { ...sent, chatId: attempt.current.chatId });
      attempt.current = null;
      if (started.id !== null) setManual(null);
      return started;
    } catch (error) {
      if (!isLost(error)) attempt.current = null;
      throw error;
    }
  };
  if (system !== null)
    return {
      choices: [{ key: WSL, name: system }],
      picked: WSL,
      name: system,
      missing: [],
      pick: () => {},
      reload,
      start: async (input, modelOptions, files) => {
        // Only now: the Linux system can stop, or lose the folder, after the pick.
        const { project, environmentId } = await openWslFolder(folder);
        try {
          return await send(input, modelOptions, files, { project, computer: environmentId });
        } catch (error) {
          if (error instanceof EngineError && error.reason === "no_computer")
            throw new EngineError(error.code, error.message, "no_model");
          throw error;
        }
      },
    };
  if (!read) return null;

  const { linked, options } = read;
  const project = options.projects.find(({ folders }) => folders.includes(folder));
  const modelKey = known?.id === id && known.account === account ? known.key : null;
  const row = options.models.find(({ key }) => key === modelKey);
  const fits = linked.filter(
    ({ environmentId }) => project?.computers.includes(environmentId) && row?.computers.includes(environmentId),
  );
  if (!fits.length && !options.missing.length) return null;
  const choices = [
    ...(balancing.enabled && fits.length ? [{ key: AUTO, name: msg("computer_links.start.auto") }] : []),
    { key: HERE, name: msg("computer_links.weight.here") },
    ...fits.map(({ environmentId, name }) => ({ key: environmentId, name })),
  ];
  const picked = choices.find(({ key }) => manual?.sessionKey === sessionKey && key === manual.key) ?? choices[0]!;
  return {
    choices,
    picked: picked.key,
    name: picked.name,
    missing: options.missing,
    pick: (key) => setManual({ sessionKey, key }),
    reload,
    start: (input, modelOptions, files) =>
      send(input, modelOptions, files, {
        project: project!.key,
        ...(picked.key === AUTO ? { weights: balancing.weights } : { computer: picked.key }),
      }),
  };
}
