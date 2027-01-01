"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/primitives/select";

import { knownEngineChat } from "./lib/chats";
import { engineCall } from "./lib/client";
import type { Workspace } from "./types";

interface Ref {
  name: string;
  isRemote: boolean;
  current: boolean;
  isDefault: boolean;
}

/**
 * Asks where a fork of an engine chat works: in the project folder, or in a new worktree.
 *
 * Returns:
 *   `askForkPlace`, which resolves to the place or to null when the user cancels, and the `forkPlaceQuestion` to render.
 */
export function useForkPlace(): {
  askForkPlace: (chatId: string) => Promise<Workspace | null>;
  forkPlaceQuestion: React.ReactNode;
} {
  const [open, setOpen] = React.useState(false);
  const [place, setPlace] = React.useState<"folder" | "worktree">("folder");
  const [refs, setRefs] = React.useState<readonly Ref[]>([]);
  const [base, setBase] = React.useState("");
  const answerRef = React.useRef<((place: Workspace | null) => void) | null>(null);

  const askForkPlace = React.useCallback((chatId: string) => {
    // A second question takes the place of the first one.
    answerRef.current?.(null);
    return new Promise<Workspace | null>((resolve) => {
      answerRef.current = resolve;
      setPlace("folder");
      setRefs([]);
      setBase("");
      setOpen(true);
      const folder = knownEngineChat(chatId)?.folder;
      if (!folder) return;
      void engineCall<readonly Ref[]>("worktrees", "listRefs", folder)
        .then((found) => {
          if (answerRef.current !== resolve) return;
          setRefs(found);
          setBase((found.find((ref) => ref.current) ?? found.find((ref) => ref.isDefault) ?? found[0])?.name ?? "");
        })
        // A folder without Git has no worktrees, so the project folder stays the only choice.
        .catch(() => {});
    });
  }, []);

  const answer = (value: Workspace | null) => {
    setOpen(false);
    answerRef.current?.(value);
    answerRef.current = null;
  };

  const forkPlaceQuestion = (
    <ConfirmDialog
      open={open}
      onOpenChange={(next) => !next && answer(null)}
      title={msg("local_engine.fork.title")}
      description={msg("local_engine.fork.body")}
      confirmLabel={msg("agent.fork.label")}
      cancelLabel={msg("shared.agent.cancel")}
      onConfirm={() => answer(place === "folder" ? { type: "folder" } : { type: "new-worktree", baseRef: base })}
    >
      <div className="flex flex-col gap-2">
        <Select value={place} onValueChange={(next) => setPlace(next as typeof place)}>
          <SelectTrigger className="w-full" aria-label={msg("agent.worktree.menu_label")}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="folder">{msg("local_engine.fork.folder")}</SelectItem>
            <SelectItem value="worktree" disabled={!base}>
              {msg("agent.worktree.new")}
            </SelectItem>
          </SelectContent>
        </Select>
        {place === "worktree" && (
          <Select value={base} onValueChange={setBase}>
            <SelectTrigger className="w-full" aria-label={msg("agent.worktree.base_label")}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {refs.map((ref) => (
                <SelectItem key={ref.name} value={ref.name}>
                  <bdi dir="ltr">{ref.name}</bdi>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </div>
    </ConfirmDialog>
  );
  return { askForkPlace, forkPlaceQuestion };
}
