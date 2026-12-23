"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { Composer } from "@/shared/ui/agent/composer";
import type { ModelMention } from "@/shared/ui/agent/file-mentions";
import { pairOriginals } from "@/shared/ui/agent/file-originals";
import {
  carryLineCommentId,
  lineCommentId,
  splitLineComments,
  type LineComment,
} from "@/shared/ui/agent/line-comments";
import type { MediaAttachment } from "@/shared/ui/agent/media-attachments";
import { ModelTagChips } from "@/shared/ui/agent/model-tag-chips";
import { joinPastes, splitPastes } from "@/shared/ui/agent/pasted-text";
import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
import type { AgentMessage, ModelTag } from "@/shared/ui/agent/types";

import { addModelTag, composeTurn } from "../hooks/compose-turn";
import { useChatMedia } from "../hooks/use-chat-media";
import type { EditOptions } from "../hooks/use-generalist-agent";
import type { useWizardStateOptional } from "../hooks/use-wizard-state";
import type { WizardState } from "../lib/types";
import {
  useComposerDatasetAttach,
  useDatasetDraft,
  useSendAfterRender,
  type ConfirmedDataset,
} from "./DatasetUploadCard";
import { QueuedComments } from "./QueuedComments";

// These leave, copy or replace the chat, so they would drop the edit under them.
const NOT_IN_EDIT = new Set(["fork", "clone", "new", "compact", "resume", "reload", "quit"]);

/** What a sent message puts back in a composer. */
function sentDraft(message: AgentMessage): {
  text: string;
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
  return { text: split.text, draft: joinPastes({ ...split, files }), comments, media };
}

/**
 * The chat's composer in the place of a sent message. It opens with what the
 * message holds and keeps its own draft, files and tags, so the chat's own
 * composer does not change. Mode and model are the chat's in both.
 */
export function EditMessageComposer({
  message,
  messages,
  refused,
  onSave,
  onClose,
  busy,
  compacting,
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
  /** Tells the user and returns true when the chat cannot take an edit now. */
  refused: () => boolean;
  /** Sends the edited message; false when the chat refuses it. */
  onSave: (content: string, options: EditOptions) => boolean | void;
  onClose: () => void;
  /** A turn runs or waits, so the edit cannot go yet. */
  busy: boolean;
  compacting: boolean;
  webChat: boolean;
  stageDataset: (dataset: ConfirmedDataset) => Promise<string | undefined>;
  wizard: ReturnType<typeof useWizardStateOptional>;
  commands: readonly SlashCommand[];
  runCommand: (command: SlashCommand, arg: string, fromMenu: boolean) => void;
} & Pick<
  React.ComponentProps<typeof Composer>,
  "mentions" | "skills" | "models" | "claimsFile" | "barEnd"
>) {
  const [sent] = React.useState(() => sentDraft(message));
  const [draft, setDraft] = React.useState(sent.draft);
  const [comments, setComments] = React.useState<readonly LineComment[]>(sent.comments);
  const [modelTags, setModelTags] = React.useState<readonly ModelTag[]>(message.modelTags ?? []);
  const chatMedia = useChatMedia({ deleteOnClose: true });
  const { adopt, addOriginals, shownOriginals } = chatMedia;
  React.useEffect(() => adopt(sent.media), [adopt, sent]);

  const datasetDraft = useDatasetDraft({ draft, setDraft, stage: stageDataset, wizard });
  const attachDataset = useComposerDatasetAttach(
    webChat,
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

  const save = (content: string, override?: WizardState, options?: EditOptions) => {
    if (onSave(content, { ...options, ...(override ? { override } : {}) }) === false) return;
    chatMedia.clear(files);
    onClose();
  };
  const saveAfterRender = useSendAfterRender(save);
  const handleSubmit = () => {
    const turn = composeTurn({
      draft,
      chatMedia,
      staging: datasetDraft.staging,
      lineComments: comments,
      modelTags,
      compacting,
    });
    if (!turn) return;
    // Taking the dataset empties the draft's pending one and writes the wizard, and the
    // wizard must render before the turn reads it. So the chat accepts the Save first.
    if (refused()) return;
    const dataset = datasetDraft.take(draft);
    // As the chat's composer sends a dataset: after the cleared roles render.
    if (dataset) saveAfterRender(turn.message, dataset.override, turn.options);
    else save(turn.message, undefined, turn.options);
  };

  const slash = React.useMemo(
    () => ({
      commands: commands.map((c) => (NOT_IN_EDIT.has(c.name) ? { ...c, hidden: true } : c)),
      run: runCommand,
      // The user types a command over the message, so the message comes back after it.
      rest: sent.text,
    }),
    [commands, runCommand, sent],
  );

  return (
    <Composer
      {...lists}
      className="w-full border-t-0 px-0 pb-0 pt-0"
      value={draft}
      onChange={setDraft}
      onSubmit={handleSubmit}
      onCancel={onClose}
      placeholder={msg("auto.features.agent.panel.components.generalistpanel.literal.5")}
      streaming={false}
      suggest={suggest}
      sendBlocked={chatMedia.blocked(files) ?? (busy ? msg("agent.edit.wait_reply") : null)}
      sendsEmpty={comments.length > 0 || chatMedia.tiles.length > 0}
      media={{ items: chatMedia.tiles, onRemove: chatMedia.remove }}
      chips={
        (comments.length > 0 || modelTags.length > 0) && (
          <>
            {comments.length > 0 && (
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
            )}
            {modelTags.length > 0 && (
              <ModelTagChips
                tags={modelTags}
                onRemove={(value) =>
                  setModelTags((tags) => tags.filter((tag) => tag.value !== value))
                }
              />
            )}
          </>
        )
      }
      onPickModel={(model: ModelMention) => setModelTags(addModelTag(modelTags, model))}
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
