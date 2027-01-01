"use client";

import * as React from "react";

import { isPreparing, sendableFiles, useWindowFiles, type WindowFile } from "@/features/agent-panel/window-files";
import { EngineError, engineCall } from "@/features/local-engine";
import type { LinkedFile, MovedChatState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { wslImageOf } from "@/shared/lib/wsl-image-paste";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { DraftAttachments } from "@/shared/ui/agent/file-tiles";
import { Plus } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useThereChoices } from "../hooks/use-there-choices";

// The chat panel imports this feature, so its menus load only here.
const EngineChoices = React.lazy(() => import("@/features/agent-panel/engine-choices"));

const PROBLEMS: readonly unknown[] = ["offline", "not_linked", "gone", "old_app"];

/** Writes in a chat that is on another computer. The chat's own list shows the message when it is there. */
export function ThereComposer({ chatId, name, state }: { chatId: string; name: string; state: MovedChatState }) {
  const { working } = state;
  const { apply, ...choices } = useThereChoices(chatId, state);
  const [text, setText] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  // A message whose answer was lost goes again with its id, so the other computer keeps one.
  const attempt = React.useRef<{ messageId: string; text: string; files: readonly WindowFile[] } | null>(null);
  const stored = React.useRef(new Map<File, LinkedFile>());
  const { files, add, remove, clear } = useWindowFiles();
  const picker = React.useRef<HTMLInputElement>(null);
  const [stopping, setStopping] = React.useState(false);
  const media = files.flatMap((each) => ("media" in each ? [each.media] : []));
  const cards = files.flatMap((each) => ("card" in each ? [each.card] : []));
  const empty = !text.trim() && files.length === 0;
  // The pictures that the app still reads from the clipboard of Windows. The message waits for them.
  const [reading, setReading] = React.useState(0);
  const waits = sending || empty || reading > 0 || files.some(isPreparing);
  const fail = (error: unknown, fallback: string) => {
    const reason = error instanceof EngineError ? error.reason : undefined;
    setProblem(
      reason === "needs_full_access" || reason === "import_unfinished"
        ? msg(`computer_links.chats.problem.${reason}`)
        : PROBLEMS.includes(reason)
          ? msg(`machine_handoff.there.${reason as "offline"}`)
          : fallback,
    );
  };
  const stop = async () => {
    setStopping(true);
    setProblem(null);
    try {
      await engineCall<void>("movedChat", "stop", chatId);
    } catch (error) {
      fail(error, msg("machine_handoff.there.stop_failed"));
    } finally {
      setStopping(false);
    }
  };
  const send = async () => {
    if (waits) return;
    if (attempt.current?.text !== text || attempt.current.files !== files)
      attempt.current = { messageId: crypto.randomUUID(), text, files };
    const { messageId } = attempt.current;
    setSending(true);
    setProblem(null);
    try {
      const sendable = await sendableFiles(
        chatId,
        files.map(({ file }) => file),
        stored.current,
      );
      await apply();
      await engineCall<void>("movedChat", "send", chatId, {
        messageId,
        text,
        ...sendable,
      });
      attempt.current = null;
      stored.current.clear();
      setText("");
      clear();
    } catch (error) {
      // T3 deletes a stored file that no message took, so a refused message must store its files again.
      if (error instanceof EngineError && error.code === "refused" && error.reason !== "offline") stored.current.clear();
      fail(error, msg("machine_handoff.there.send_failed"));
    } finally {
      setSending(false);
    }
  };
  return (
    <div className="flex min-w-0 flex-col gap-2">
      {problem && <InlineErrorRow message={problem} />}
      <fieldset disabled={sending} className="min-w-0">
        <React.Suspense fallback={null}>
          <EngineChoices {...choices} />
        </React.Suspense>
      </fieldset>
      {files.length > 0 && (
        <fieldset disabled={sending} className="flex min-w-0 flex-wrap gap-2">
          <DraftAttachments
            media={media}
            onRemoveMedia={remove}
            files={cards}
            onRemove={(index) => remove(cards[index]!.id)}
          />
        </fieldset>
      )}
      <div className="flex min-w-0 items-end gap-2">
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          onChange={(event) => {
            add([...(event.target.files ?? [])]);
            // The same file can be picked again after it was removed.
            event.target.value = "";
          }}
        />
        <TooltipButton tooltip={msg("agent.composer.attach")}>
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={msg("agent.composer.attach")}
            disabled={sending}
            onClick={() => picker.current?.click()}
          >
            <Plus className="size-4" aria-hidden="true" />
          </Button>
        </TooltipButton>
        <Textarea
          dir="auto"
          rows={2}
          className="max-h-40 min-w-0 flex-1"
          value={text}
          readOnly={sending}
          onChange={(event) => setText(event.target.value)}
          onPaste={(event) => {
            const image = sending ? null : wslImageOf(event.clipboardData);
            if (image) {
              event.preventDefault();
              setReading((count) => count + 1);
              void image.then((file) => {
                if (file) add([file]);
                setReading((count) => count - 1);
              });
              return;
            }
            const pasted = [...event.clipboardData.files];
            if (sending || pasted.length === 0) return;
            event.preventDefault();
            add(pasted);
          }}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || !(event.metaKey || event.ctrlKey) || event.nativeEvent.isComposing) return;
            event.preventDefault();
            void send();
          }}
          aria-label={msg("machine_handoff.there.message", { name })}
          placeholder={msg("machine_handoff.there.message", { name })}
        />
        {working && (
          <Button size="sm" variant="outline" disabled={stopping} onClick={() => void stop()}>
            {msg("agent.subagents.stop")}
          </Button>
        )}
        <Button size="sm" disabled={waits} onClick={() => void send()}>
          {msg("agent.hotkeys.send")}
        </Button>
      </div>
      <p className="text-xs text-pretty text-muted-foreground">{msg("machine_handoff.there.goes_to", { name })}</p>
    </div>
  );
}
