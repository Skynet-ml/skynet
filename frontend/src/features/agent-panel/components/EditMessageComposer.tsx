"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { Composer, type TypedText } from "@/shared/ui/agent/composer";
import { pairOriginals } from "@/shared/ui/agent/file-originals";
import {
  carryLineCommentId,
  lineCommentId,
  splitLineComments,
  type LineComment,
} from "@/shared/ui/agent/line-comments";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import type { Message, ModelParts } from "@/shared/ui/agent/model-parts";
import { joinPastes, splitPastes } from "@/shared/ui/agent/pasted-text";
import { sentCommand, type SlashCommand } from "@/shared/ui/agent/slash-commands";
import { typedParts, typedTags } from "@/shared/ui/agent/tagged-content";
import type { AgentMessage, ModelTag } from "@/shared/ui/agent/types";

import { composeTurn } from "../hooks/compose-turn";
import { useChatMedia } from "../hooks/use-chat-media";
import { useDraftTags } from "../hooks/use-draft-tags";
import type { EditOptions } from "../hooks/use-generalist-agent";
import type { useWizardStateOptional } from "../hooks/use-wizard-state";
import {
  useComposerDatasetAttach,
  useDatasetDraft,
  type ConfirmedDataset,
} from "./DatasetUploadCard";
import { QueuedComments } from "./QueuedComments";

// These leave, copy, delete or replace the chat, so they would drop the edit under them. "plan" sends
// the text after it, but an edit keeps its message until Save.
const NOT_IN_EDIT = new Set([
  "fork",
  "clone",
  "new",
  "compact",
  "resume",
  "reload",
  "quit",
  "delete",
  "plan",
]);

/** What a sent message puts back in a composer. */
function sentDraft(message: AgentMessage): {
  text: string;
  tags: readonly ModelTag[];
  parts: ModelParts;
  draft: string;
  comments: LineComment[];
  media: readonly MediaAttachment[];
} {
  const { rest, comments } = splitLineComments(message.content);
  const split = splitPastes(rest);
  const media = [...(message.media ?? [])];
  // A file sent before SKY-782 has no card id: it pairs with its original by name.
  const loose = media.filter((m) => m.kind === "document" && !m.card);
  const pairs = pairOriginals(
    split.files.map((f) => (f.id ? { name: "" } : f)),
    loose,
  );
  const files = split.files.map((file, i) => {
    const original =
      pairs[i] ?? media.find((m) => m.kind === "document" && m.card && m.card === file.id);
    if (!original) return file;
    const id = original.card ?? crypto.randomUUID();
    // The server can store a file under a changed name; the card's path holds that name.
    const stored = /^path: attachments\/[^/]+\/(.+)/.exec(file.text)?.[1];
    media[media.indexOf(original)] = { ...original, card: id, name: stored ?? original.name };
    return { ...file, id };
  });
  return {
    text: split.text,
    // `joinPastes` puts the text first, so these places are the same in `draft`.
    tags: typedTags(message.content, message.modelTags),
    parts: typedParts(message.content, message.modelParts),
    draft: joinPastes({ ...split, files }),
    comments,
    media,
  };
}

/**
 * The chat's composer in the place of a sent message. It opens with what the
 * message holds and keeps its own draft, files and tags, so the chat's own
 * composer does not change. Mode and model are the chat's in both.
 */
export function EditMessageComposer({
  message,
  messages,
  onSave,
  onClose,
  busy,
  webChat,
  stageDataset,
  wizard,
  commands,
  runCommand,
  ...lists
}: {
  message: AgentMessage;
  /** The chat's messages, which Up and Down recall. */
  messages: readonly AgentMessage[];
  /** Sends the edited message; false when the chat refuses it. */
  onSave: (
    content: Message,
    options: EditOptions & Pick<AgentMessage, "modelTags">,
  ) => boolean | void;
  onClose: () => void;
  /** A turn runs or waits, so the edit cannot go yet. */
  busy: boolean;
  webChat: boolean;
  stageDataset: (dataset: ConfirmedDataset) => Promise<string | undefined>;
  wizard: ReturnType<typeof useWizardStateOptional>;
  commands: readonly SlashCommand[];
  runCommand: (command: SlashCommand, arg: string, fromMenu: boolean, typed: TypedText) => void;
} & Pick<
  React.ComponentProps<typeof Composer>,
  "mentions" | "skills" | "models" | "claimsFile" | "barEnd"
>) {
  const [sent] = React.useState(() => sentDraft(message));
  const [draft, setDraft] = React.useState(sent.draft);
  const [comments, setComments] = React.useState<readonly LineComment[]>(sent.comments);
  const { modelTags, modelParts, setModelTags } = useDraftTags(draft, sent.tags, sent.parts);
  const chatMedia = useChatMedia("", { deleteOnClose: true });
  const { adopt, addOriginals, shownOriginals } = chatMedia;
  React.useEffect(() => adopt(sent.media), [adopt, sent]);

  // An edit is one draft of its own, so its hooks need no chat's draft id.
  const setOwnDraft = React.useCallback(
    (_draftId: string, next: (draft: string) => string) => setDraft(next),
    [],
  );
  const datasetDraft = useDatasetDraft({
    draftId: "",
    draft,
    setDraft: setOwnDraft,
    stage: stageDataset,
    wizard,
  });
  const attachDataset = useComposerDatasetAttach(
    "",
    React.useCallback(
      (confirmed: ConfirmedDataset, file: File) => {
        if (webChat) return;
        addOriginals([{ file, card: datasetDraft.attach(confirmed) }]);
      },
      [webChat, addOriginals, datasetDraft],
    ),
  );

  // No turn ends in an edit, so these feed only the recall and fetch no suggestion.
  const suggest = React.useMemo(() => ({ messages }), [messages]);
  const files = React.useMemo(() => splitPastes(draft).files, [draft]);
  const originals = React.useMemo(() => shownOriginals(files), [files, shownOriginals]);

  const handleSubmit = () => {
    const turn = composeTurn({
      draft,
      chatMedia,
      staging: datasetDraft.staging,
      lineComments: comments,
      modelTags,
      modelParts,
      // The send of an edit cancels a /compact, so nothing waits for it.
      compacting: false,
    });
    if (!turn) return;
    const override = datasetDraft.uploadOverride(draft);
    // A refused Save changes nothing, so the dataset reaches the wizard only after the chat takes it.
    if (onSave(turn.message, { ...turn.options, ...(override ? { override } : {}) }) === false)
      return;
    datasetDraft.take(draft);
    chatMedia.clear(files);
    onClose();
  };

  const again = React.useMemo(() => {
    const command = sentCommand(sent.text, commands);
    return command ? [command.name, ...(command.aliases ?? [])] : [];
  }, [commands, sent]);
  const slash = React.useMemo(
    () => ({
      commands: commands
        // The edit of a command that went to the CLI goes there too, not to this app's command of
        // the same name.
        .filter((c) => c.send || !again.some((n) => n === c.name || c.aliases?.includes(n)))
        .map((c) => (!c.send && NOT_IN_EDIT.has(c.as ?? c.name) ? { ...c, hidden: true } : c)),
      run: runCommand,
      // The user types a command over the message, so the message comes back after it.
      rest: sent.text,
      restTags: sent.tags,
      restParts: sent.parts,
    }),
    [commands, runCommand, sent, again],
  );

  return (
    <Composer
      {...lists}
      className="w-full border-t-0 px-0 pb-0 pt-0"
      value={draft}
      modelTags={modelTags}
      modelParts={modelParts}
      onChange={(text, tags, parts) => {
        setDraft(text);
        setModelTags(text, tags, parts);
      }}
      onSubmit={handleSubmit}
      onCancel={onClose}
      placeholder={msg("auto.features.agent.panel.components.generalistpanel.literal.5")}
      streaming={false}
      suggest={suggest}
      sendBlocked={chatMedia.blocked(files) ?? (busy ? msg("agent.edit.wait_reply") : null)}
      sendsEmpty={comments.length > 0 || chatMedia.tiles.length > 0}
      media={{ items: chatMedia.tiles, onRemove: chatMedia.remove }}
      chips={
        comments.length > 0 && (
          <QueuedComments
            comments={comments}
            onOpen={(c) => wizard?.viewChanges?.(c.path, undefined, lineCommentId(c))}
            onRemove={(c) => setComments((prev) => prev.filter((o) => o !== c))}
            onEdit={(c, text) =>
              setComments((prev) =>
                prev.map((o) => (o === c ? carryLineCommentId(c, { ...c, text }) : o)),
              )
            }
          />
        )
      }
      slash={slash}
      onMediaFiles={webChat ? undefined : chatMedia.addFiles}
      onOriginalFiles={webChat ? undefined : addOriginals}
      originals={webChat ? undefined : originals}
      onAttachFile={attachDataset}
      sendAriaLabel={msg("shared.agent.send")}
      stopAriaLabel={msg("auto.features.agent.panel.components.generalistpanel.literal.7")}
    />
  );
}
