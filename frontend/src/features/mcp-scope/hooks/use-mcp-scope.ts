"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, engineMcpServers, useEngineRead } from "@/features/local-engine";
import { isKnownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { PermissionMode } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import type { McpOverrides, McpScope, McpServer } from "../types";

interface McpScopeOptions {
  /** Null for a new chat. */
  chatId: string | null;
  /** Names the open chat, also before it has an id. */
  sessionKey: string;
  /** The engine's id of the account that the next turn uses; null for a model of no CLI. */
  account: string | null;
  permissionMode: PermissionMode;
  /** The project folder of the chat. */
  folder: string | null;
  /** The chat works, so the engine refuses a change of its switches. */
  busy: boolean;
  /** Gets the switches of a chat that the engine does not have yet. Its first message takes them. */
  draftRef: React.RefObject<McpOverrides>;
}

interface Answer {
  key: string;
  servers: McpServer[];
  chat: McpOverrides;
  folder: McpOverrides;
}

const NONE: McpOverrides = {};

/** The MCP switches of the open chat and its folder. `shown` is false where they do nothing. */
export function useMcpScope({
  chatId,
  sessionKey,
  account,
  permissionMode,
  folder,
  busy,
  draftRef,
}: McpScopeOptions) {
  // A chat from before the engine moves there with its next message. Until then it is a new chat for the engine.
  const known = React.useSyncExternalStore(
    onEngineChats,
    () => isKnownEngineChat(chatId),
    () => false,
  );
  const engineChat = known ? chatId : null;
  const key = JSON.stringify([engineChat, account, permissionMode, folder]);
  const read = React.useCallback(async (): Promise<Answer> => {
    if (!account) throw new EngineError("unsupported", "");
    const answer = await engineMcpServers({
      ...(engineChat ? { chatId: engineChat } : {}),
      account,
      permissionMode,
      folder: folder ?? "",
    });
    return { key, ...answer };
  }, [key, engineChat, account, permissionMode, folder]);
  const { shown, data, failed, refreshing, reload } = useEngineRead(read);

  // What the user set since the chat opened. It counts over the answer, which can be older.
  const [set, setSet] = React.useState<{ of: string; chat?: McpOverrides; folder?: McpOverrides }>({
    of: "",
  });
  const of = JSON.stringify([sessionKey, folder]);
  const mayFolder = usePairedMay("POST /local/engine/v1/mcpScope/setFolder");
  const mine = set.of === of ? set : null;
  React.useEffect(() => {
    draftRef.current = {};
  }, [draftRef, sessionKey]);

  const saves = React.useRef<Promise<unknown>>(Promise.resolve());
  const latest = React.useRef(0);
  const put = (scope: McpScope, overrides: McpOverrides | undefined) =>
    setSet((state) => {
      // A save that failed after the user left must not touch the chat that shows now.
      if (state.of !== of && !overrides) return state;
      return { ...(state.of === of ? state : { of }), [scope]: overrides };
    });

  const onChange = (scope: McpScope, overrides: McpOverrides) => {
    if (scope === "chat" && busy) {
      toast.error(msg("mcp_scope.busy"));
      return;
    }
    put(scope, overrides);
    if (scope === "chat" && !engineChat) {
      draftRef.current = overrides;
      return;
    }
    const turn = ++latest.current;
    // In order, because each save replaces all switches of its level.
    saves.current = saves.current
      .then(() =>
        scope === "chat"
          ? engineCall("mcpScope", "setChat", engineChat, overrides)
          : engineCall("mcpScope", "setFolder", folder, overrides),
      )
      .catch(() => {
        toast.error(msg("mcp_scope.save_failed"));
        if (turn !== latest.current) return;
        put(scope, undefined);
        return reload();
      });
  };

  const current = data?.key === key ? data : null;
  return {
    shown: shown && account !== null,
    servers: current?.servers ?? null,
    chat: mine?.chat ?? current?.chat ?? NONE,
    folder: folder && mayFolder
      ? {
          name: folder.split("/").filter(Boolean).at(-1) ?? folder,
          overrides: mine?.folder ?? current?.folder ?? NONE,
        }
      : null,
    failed: failed && !current,
    retrying: refreshing,
    onRetry: () => void reload(true),
    onChange,
  };
}
