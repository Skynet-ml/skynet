"use client";

import * as React from "react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { toast } from "react-toastify";
import { SWAP_OUT, SWAP_TRANSITION } from "@/shared/ui/icon-swap";
import {
  ArrowUp,
  CaretLeft,
  CaretRight,
  Check,
  File as FileIcon,
  FolderOpen,
  Microphone,
  Plus,
  Square,
  BookOpenText,
  ChatText,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { readDevicePrefs, useDevicePrefs, type DevicePrefs } from "@/shared/lib/device-prefs";
import { commandOf, hasKeyRules, pressesCommand, type KeyCommand } from "@/shared/lib/key-rules";
import { msg } from "@/shared/lib/messages";
import { takeSecrets, type PastedSecret } from "@/shared/lib/pasted-secrets";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { wslImageOf } from "@/shared/lib/wsl-image-paste";
import { sliderStops, stepEffort } from "@/shared/lib/effort-slider";
import { effortLabel } from "@/shared/lib/model-efforts";

import { useLocale } from "@/shared/providers";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { EffortSlider, effortHint } from "@/shared/ui/agent/effort-slider";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { showPathError } from "@/shared/ui/path-picker-button";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { cn } from "@/shared/lib/utils";
import { useDictationKey } from "./dictation-hold";
import { FileTypeIcon } from "@/shared/ui/file-tree";
import { Skeleton } from "@/shared/ui/skeleton";
import { RemovableRow, rowKey, RowList, RowPresence } from "@/shared/ui/list-motion";
import { TextSelection, type Transaction } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";

import { ComposerLoader } from "./composer-loader";
import { handleComposerEscape, heldKeyActs, isModLetter, reachesControl } from "./composer-keys";
import { DraftStashMenu, type DraftStash, type StashedDraft } from "./draft-stash";
import { splitClaimed } from "./file-attachments";
import { type MediaAttachment, TileRow } from "./media-attachments";
import {
  NO_PARTS,
  asMessage,
  asWritten,
  carriedParts,
  changed,
  movedParts,
  typedCommand,
  updatedParts,
  type Message,
  type ModelParts,
} from "./model-parts";
import { HISTORY_IDLE, historyKeyDirection, sentHistory, stepHistory } from "./input-history";
import { PastedSecrets } from "./pasted-secrets";
import { PastedTextCard } from "./pasted-text-card";
import { DraftAttachments } from "./file-tiles";
import {
  joinPastes,
  shouldAttachPaste,
  splitPastes,
  type AttachedFile,
} from "./pasted-text";
import { PendingMessages } from "./pending-messages";
import { suggestKeyAction } from "./next-prompt";
import type { LineComment } from "./line-comments";
import { appendSent, sentDraft } from "./sent-draft";
import { sortAttachments } from "./sort-attachments";
import {
  appendToDraft,
  editableInComposer,
  isTextWithFiles,
  midTurnKeyAction,
  type MidTurnQueue,
  type PendingMessage,
  type QueuedTurn,
} from "./steer-queue";
import { SuggestionGhost } from "./suggestion-ghost";
import { standingTags } from "./tagged-content";
import {
  commandKey,
  completeSlash,
  type Highlight,
  type HighlightRow,
  nextHighlight,
  optionsMenu,
  parseSlashCommand,
  slashMenu,
  slashPickAction,
  slashRows,
  slashTokenLength,
  stepSlashMenu,
  sentCommand,
  type SlashCommand,
} from "./slash-commands";
import { skillOfRow, withSkills } from "./slash-skills";
import type { AgentMessage, ModelTag } from "./types";
import { DictationDraft } from "./dictation-draft";
import { DictationWave } from "./dictation-wave";
import {
  chatHref,
  matchChats,
  matchMentions,
  matchModels,
  matchSkills,
  mentionAt,
  pathToken,
  type ChatMention,
  type ModelMention,
  type SkillMention,
} from "./file-mentions";
import { modelTagCards, modelTokenText, moveTags } from "./model-tags";
import {
  RichMarkdownEditor,
  type KeptDocument,
  type RichEditorHandle,
} from "./rich-markdown/editor";
import { schema, tagMarkOf } from "./rich-markdown/markdown";
import { docModelTokens, insertTag, type DocModelToken } from "./rich-markdown/tag-records";
import { useSkillHover } from "./skill-hover-card";
import { enterIsEditing } from "./rich-markdown/rules";
import { useDictation } from "./use-dictation";
import { useNextPrompt, type SuggestFetcher } from "./use-next-prompt";

const NO_SKILLS: readonly SkillMention[] = [];
const NO_MODELS: readonly ModelMention[] = [];
const NO_TAGS: readonly ModelTag[] = [];
type SendThen = "background" | "new" | "next";

/** The part of a draft that the editor shows; the rest are cards. */
const typedPart = (draft: string) => splitPastes(draft).text;
/** The text after a command's name. */
const afterName = (text: string) => text.replace(/^\s*\/\S+\s*/, "");
/** A change of the typed text only; the cards stay after it. */
const inTypedText = (change: (typed: string) => Message) => (draft: string) => {
  const parts = splitPastes(draft);
  return changed(change(parts.text), (text) => joinPastes({ ...parts, text }));
};

// Plus, mic, Send and Stop copy the Claude app's Code-tab composer buttons 1:1 (SKY-1344): a 28px
// rounded square with a 20px icon, no press scale, and only the focus ring animates (60ms).
// A touch device gets a 44px target.
const COMPOSER_ACTION =
  "size-7 [@media(hover:none)_and_(pointer:coarse)]:size-11 shrink-0 rounded-soft p-0 transition-[box-shadow] duration-[60ms] ease-[cubic-bezier(0.165,0.84,0.44,1)] active:scale-100";

const NO_CURSOR: CursorBlock = { text: "", offset: 0, base: 1, inTag: false };

/** A text of the user with the places of its model tags and of the words the user did not write. */
export type TypedText = { text: string; modelTags: readonly ModelTag[]; modelParts: ModelParts };

interface ComposerProps {
  /**
   * The chat this draft belongs to. A change gives the editor that chat's Undo
   * history, closes its menus, and drops a send that waits for a take's words.
   */
  chatKey?: string | number;
  /** The editor state of each chat that was on screen, by `chatKey`. The composer fills it. */
  editorDocs?: Map<string | number, KeptDocument>;
  /**
   * The pasted keys that wait for the user, by `chatKey`. The composer fills it. They are never in
   * `value`, so no draft, stash or message holds one before the user puts it there.
   */
  pastedSecrets?: Map<string | number, PastedSecret[]>;
  /** Saves one of `pastedSecrets` in a private file, for a chat whose agent keeps such files itself. */
  storeSecret?: (value: string) => Promise<{ file: string }>;
  value: string;
  /**
   * The new draft with the models that it tags and the places in it that the user did not write.
   * Without them, the whole draft is plain text of the user.
   */
  onChange: (v: string, tags?: readonly ModelTag[], parts?: ModelParts) => void;
  /** The models that `value` tags, with their places in it: the ones from the last `onChange`. */
  modelTags?: readonly ModelTag[];
  /** The places in `value` that the user did not write: the ones from the last `onChange`. */
  modelParts?: ModelParts;
  /**
   * Changes the draft from its latest text. Text that comes in brings its own places that the user did
   * not write, and what stays of the draft keeps them. The composer keeps the function it
   * had when a take or a queued message's edit started, so a host with one per
   * chat gets the words in that chat after a chat change.
   */
  onUpdate?: (update: (text: string) => Message) => void;
  /** A take or a queued message's edit will add to this draft. Returns the call that ends the work. */
  onHold?: () => () => void;
  /** Takes the files and line comments of a queued message that the user edits. Without it, such a message has no edit. */
  onTakeBack?: (sent: { media: readonly MediaAttachment[]; comments: readonly LineComment[] }) => void;
  onSubmit: () => void;
  /** Send the first message of a new chat and stay on the new-chat screen: Cmd/Ctrl+Enter. */
  onSubmitInBackground?: () => void;
  /** Send, then open a new chat or the next one: Cmd/Ctrl+Alt+Enter, with Shift for the next.
   *  `sent` means that the running reply already has the message. */
  onSubmitAndGo?: (to: "new" | "next", sent: boolean) => void;
  onStop?: () => void;
  placeholder?: string;
  disabled?: boolean;
  streaming?: boolean;
  /** CSS color for the rim light while streaming. Default: the brand orange. */
  streamingHue?: string;
  sendAriaLabel?: string;
  stopAriaLabel?: string;
  /** Start of the bar under the box: where the chat works. */
  barStart?: React.ReactNode;
  /** End of the bar under the box: context use, permissions and the model.
   *  With neither slot the bar does not render. */
  barEnd?: React.ReactNode;
  /** Keep controls below the draft by default; model-free playgrounds can opt
   *  into a single row. */
  layout?: "stacked" | "inline";
  className?: string;
  /** Opts the chat into mid-turn input: typing and dictating stay open while
   *  a turn streams, Enter, Send and Tab queue, and Cmd/Ctrl+Enter steers, unless Settings swaps them.
   *  Without it the composer locks while streaming. */
  midTurn?: MidTurnQueue;
  /** The chat's model has no plan mode, so the tray marks the plan messages that wait. */
  noPlanMode?: boolean;
  /** Checks a message before it is steered or queued; false keeps it in the
   *  draft. A queued message is sent later, when its rejection would lose it. */
  acceptsMidTurn?: (message: Message) => boolean;
  /** Whether the host handles a picked or pasted file itself instead of the
   *  composer making it a file card (the generalist sends datasets to its
   *  column-mapping card this way). The host takes only the first such file;
   *  the composer skips the others with a message. */
  claimsFile?: (file: File) => boolean;
  /** Receives the one file `claimsFile` claimed. */
  onAttachFile?: (file: File) => void;
  /** Receives every picked, pasted or dropped file in place of the draft: the
   *  files belong to the question that the typed text answers. */
  takesFiles?: (files: File[]) => void;
  /** Receives picked, pasted or dropped image, video and audio files, which
   *  then go with the message as files, not as text. */
  onMediaFiles?: (files: File[]) => void;
  /** Attaches a voice recording in place of its words, for a model that takes audio.
   *  True when the file is ready to go with the message. */
  onRecording?: (file: File) => Promise<boolean>;
  /** Receives every attached file, with the id of its draft file card, so its
   *  original is stored and linked to that card: the agent reads it there, and
   *  the viewer shows it. */
  onOriginalFiles?: (files: Array<{ file: File; card: string }>) => void;
  /** The originals `onOriginalFiles` keeps, as they stand; a draft file then
   *  opens its original in the viewer, as a sent one does. */
  originals?: readonly MediaAttachment[];
  /** Files wait to go with the next message. Without `composeMidTurn`, a queued or steered message
   *  carries only text, so the composer quietly refuses it until the reply ends. */
  mediaWaiting?: boolean;
  /** Takes the draft with its files for the running reply; null, with the reason in a toast, when they must wait. */
  composeMidTurn?: () => { message: Message; extra?: QueuedTurn } | null;
  /** Why Send must wait, for example while a file uploads. Send then shows
   *  as off, and its tooltip and a toast give this reason. */
  sendBlocked?: string | null;
  /** Opts an agent chat into next-message suggestions: after a turn ends,
   *  the empty composer shows a greyed likely next message that Tab fills in
   *  (never sends) and Escape dismisses. */
  suggest?: {
    messages: readonly AgentMessage[];
    model?: string | null;
    chatId?: string | null;
    fetcher?: SuggestFetcher;
    /** A suggestion the agent sent itself (a local CLI's); it shows instead of a fetched one. */
    provided?: string | null;
    /** The agent can still send its own suggestion after the turn, so a fetch waits longer. */
    agentSuggests?: boolean;
  };
  /** False hides the + attach button and turns off file paste. The upload
   *  and transcribe endpoints need sign-in, so public pages (the docs) opt out. */
  attachments?: boolean;
  /** More rows (`DropdownMenuItem`) for the + button, which then opens a menu with Attach first. */
  addMenuItems?: React.ReactNode;
  /** False hides the dictation mic. */
  dictation?: boolean;
  /** Opts the chat into slash commands: "/" lists `commands`, and a sent
   *  draft that calls one runs `run` instead of going out as a message.
   *  `fromMenu` is true when `arg` is the value of a menu row, not typed text.
   *  `typed` is the text after the name as the user typed it, with its tags. */
  slash?: {
    commands: readonly SlashCommand[];
    run: (command: SlashCommand, arg: string, fromMenu: boolean, typed: TypedText) => void;
  };
  /** Items that go with the next message, such as line comments, shown above the draft. */
  chips?: React.ReactNode;
  /** Images, video and audio for the next message. They share one row with the attached files, as in Claude. */
  media?: {
    items: readonly MediaAttachment[];
    onRemove: (id: string) => void;
    /** Puts a changed image in the place of an attached one; the viewer then offers to draw on it. */
    onReplace?: (id: string, file: File) => void;
    /** The time the uploads still need, under the row; it draws nothing for a short one. */
    progress?: React.ReactNode;
  };
  /** The next message has content besides the draft, so an empty draft can still be sent. */
  sendsEmpty?: boolean;
  /** Repository file paths that "@" lists, as in Codex; a pick puts "@path " in the draft. */
  mentions?: readonly string[];
  /** The files and folders of the chat's folder for "@", null until the first list is here. A folder
   *  ends with "/". `refresh` runs each time the menu opens. */
  folderFiles?: { paths: readonly string[] | null; refresh: () => void };
  /** The drafts that the user put aside with Cmd/Ctrl+S. */
  stash?: DraftStash;
  /** Installed skills that "@" lists above the files, as in Codex; a pick puts "$name " in the draft. */
  skills?: readonly SkillMention[];
  /** The user's other chats for "@"; a pick puts a link with the chat's id in the draft. */
  chats?: readonly ChatMention[];
  /** Models that "@" lists first; a pick puts "@name " in the draft, or "@name effort " for a model
   *  with effort levels. A full name that the user types is a tag too. `onChange` gives the tags.
   *  Keep one array while the list is the same. */
  models?: readonly ModelMention[];
  /** A new number gives the composer focus. */
  focusKey?: number;
}

/** The "@" menu's second step: a slider for the effort of one model tag. The positions are in the document. */
interface EffortStep {
  model: ModelMention;
  /** The "@query" that the tag replaces, or the tag whose effort changes. */
  from: number;
  to: number;
  text: string;
  /** Set for a tag that is in the draft already: its level, or null when it names none. */
  edit?: { effort: string | null };
}

/** Put a tag in the draft with the cursor after it, and with one space when the tag is new. */
function pickTag(
  tr: Transaction,
  tag: ModelTag,
  text: string,
  from: number,
  to: number,
  isNew: boolean,
): Transaction {
  insertTag(tr, tag, text, from, to);
  const end = from + text.length;
  if (isNew) tr.insertText(" ", end);
  return tr.setSelection(TextSelection.create(tr.doc, isNew ? end + 1 : end)).scrollIntoView();
}

/** Whether the cursor and the text still are where the step opened. */
function holdsStep(step: EffortStep, cursor: CursorBlock): boolean {
  const caret = cursor.base + cursor.offset;
  return (
    cursor.text.slice(step.from - cursor.base, step.to - cursor.base) === step.text &&
    caret <= step.to &&
    caret >= (step.edit ? step.from : step.to)
  );
}

/** The slider's lowest-stop rule: the model's default, or `undefined` when the list does not know it.
 *  Then the slider has a "Default" stop, and its tag names no level. */
function knownDefault({ efforts, defaultEffort }: ModelMention): string | undefined {
  return defaultEffort && efforts?.includes(defaultEffort) ? defaultEffort : undefined;
}

/** One "@" menu row: a model, a skill, another chat or a repository file. */
type MentionItem =
  | { kind: "model"; model: ModelMention }
  | { kind: "skill"; skill: SkillMention }
  | { kind: "chat"; chat: ChatMention }
  | { kind: "file"; path: string };

/** The row of an "@" item for the highlight. A path also counts by its file name. */
function mentionHighlightRow(item: MentionItem, typed: string): HighlightRow {
  const query = typed.toLowerCase();
  if (item.kind === "model")
    return {
      key: `model:${item.model.value}`,
      exact: item.model.name.toLowerCase() === query,
    };
  if (item.kind === "skill")
    return { key: `skill:${item.skill.name}`, exact: item.skill.name.toLowerCase() === query };
  if (item.kind === "chat")
    return { key: `chat:${item.chat.id}`, exact: item.chat.title.toLowerCase() === query };
  const path = item.path.toLowerCase().replace(/\/$/, "");
  return { key: `file:${item.path}`, exact: path === query || path.endsWith(`/${query}`) };
}

const MENTION_HEADINGS = {
  model: "agent.mention.models",
  skill: "agent.mention.skills",
  chat: "agent.mention.chats",
  file: "agent.mention.menu",
} as const;

/** One slash menu row, with the composer model menu's row metrics and highlight. */
function SlashRow({
  id,
  active,
  checked,
  icon,
  onPick,
  onHover,
  children,
}: {
  id: string;
  active: boolean;
  /** The current value of an option row; screen readers announce it as checked. */
  checked?: boolean;
  icon?: React.ReactNode;
  onPick: () => void;
  onHover: () => void;
  children: React.ReactNode;
}) {
  return (
    <div
      id={id}
      role="option"
      aria-selected={active}
      aria-checked={checked}
      // Keeps focus in the textarea, so typing goes on after a click.
      onMouseDown={(e) => {
        e.preventDefault();
        onPick();
      }}
      onMouseMove={active ? undefined : onHover}
      className={cn(
        // Slim rows on a fine pointer; a touch screen keeps a 44px target.
        "flex min-h-8 w-full min-w-0 cursor-pointer select-none items-center gap-2.5 px-2.5 py-1 text-start text-[0.8125rem] any-pointer-coarse:min-h-[44px]",
      )}
    >
      {icon !== undefined && (
        <span
          className="flex size-4 shrink-0 items-center justify-center text-muted-foreground"
          aria-hidden
        >
          {icon}
        </span>
      )}
      {children}
    </div>
  );
}

function GroupHeading({ children }: { children: React.ReactNode }) {
  return (
    <p aria-hidden className="px-2.5 pb-0.5 pt-1.5 text-xs font-medium text-muted-foreground">
      {children}
    </p>
  );
}

function MentionHeading({ kind }: { kind: keyof typeof MENTION_HEADINGS }) {
  return <GroupHeading>{msg(MENTION_HEADINGS[kind])}</GroupHeading>;
}

/** The cursor's block: its text, the cursor offset in it, and the block's start position. */
interface CursorBlock {
  text: string;
  offset: number;
  base: number;
  /** The cursor is between two characters of a tagged model. */
  inTag: boolean;
}

/** Read the cursor's block from the editor, for the "@" file menu. */
function cursorBlock(view: EditorView): CursorBlock {
  const { $head } = view.state.selection;
  const parent = $head.parent;
  const { nodeBefore, nodeAfter } = $head;
  const before = tagMarkOf(nodeBefore?.marks ?? []);
  return {
    inTag: Boolean(before && $head.textOffset && before === tagMarkOf(nodeAfter?.marks ?? [])),
    text: parent.textBetween(0, parent.content.size, "\n", "\n"),
    offset: $head.parentOffset,
    base: $head.start(),
  };
}

/** The whole draft as plain lines and the selection offsets in it, for Up/Down recall. */
function historyField(view: EditorView) {
  const { doc, selection } = view.state;
  const upTo = (pos: number) => doc.textBetween(0, pos, "\n", "\n").length;
  return {
    value: doc.textBetween(0, doc.content.size, "\n", "\n"),
    selectionStart: upTo(selection.from),
    selectionEnd: upTo(selection.to),
  };
}

/** Tell whether Tab belongs to the editor here: it indents a list or steps a heading. */
function tabIsEditing(view: EditorView): boolean {
  const { $from } = view.state.selection;
  if ($from.parent.type.name === "heading") return true;
  for (let d = $from.depth; d > 0; d--) if ($from.node(d).type.name === "list_item") return true;
  return false;
}

/**
 * The shared chat composer, laid out like the Claude app: one bordered box holds a
 * borderless rich Markdown editor and only the input actions. The + attach button (any
 * file type; the agent reads it at its workspace path) sits at the inline start, the
 * dictation mic and the send/stop button at the inline end. The chat's settings sit in a
 * bar under the box. While dictating, the textarea swaps for the live words over a live
 * waveform. The same Stop button that ends a reply ends the take, and
 * Send stays at its inline end, as in the Claude app. Stop appends the transcript to the
 * draft for review. Send ends the take, waits for the transcript, then sends the draft with
 * it. While the take is transcribed the waveform freezes under a sweep.
 */
export function Composer({
  chatKey,
  editorDocs,
  pastedSecrets,
  storeSecret,
  onUpdate,
  onHold,
  onTakeBack,
  value,
  onChange,
  onSubmit,
  onSubmitInBackground,
  onSubmitAndGo,
  onStop,
  placeholder,
  disabled,
  streaming,
  streamingHue,
  sendAriaLabel = msg("auto.shared.ui.agent.composer.literal.1"),
  stopAriaLabel = msg("auto.shared.ui.agent.composer.literal.2"),
  barStart,
  barEnd,
  layout = "stacked",
  className,
  midTurn,
  noPlanMode,
  acceptsMidTurn,
  claimsFile,
  onAttachFile,
  takesFiles,
  onMediaFiles,
  onRecording,
  onOriginalFiles,
  originals,
  mediaWaiting = false,
  composeMidTurn,
  sendBlocked = null,
  suggest,
  attachments = true,
  addMenuItems,
  dictation: showMic = true,
  slash,
  chips,
  media,
  sendsEmpty = false,
  mentions,
  folderFiles,
  stash,
  skills,
  chats,
  models,
  focusKey = 0,
  modelTags = NO_TAGS,
  modelParts = NO_PARTS,
}: ComposerProps) {
  const inline = layout === "inline";
  const hasBar = Boolean(barStart || barEnd);
  const editorRef = React.useRef<RichEditorHandle | null>(null);
  const { locale } = useLocale();

  const valueRef = React.useRef(value);
  const modelTagsRef = React.useRef(modelTags);
  const modelPartsRef = React.useRef(modelParts);
  React.useEffect(() => {
    valueRef.current = value;
    modelTagsRef.current = modelTags;
    modelPartsRef.current = modelParts;
  }, [value, modelTags, modelParts]);
  const latest = () => ({ text: valueRef.current, modelParts: modelPartsRef.current });
  /**
   * Every change of the draft by a program that keeps its text; `standingTags` and `carriedParts` have
   * the rules.
   */
  const putDraft = (
    next: string,
    tags = modelTagsRef.current,
    parts = carriedParts(latest(), next),
  ) => onChange(next, standingTags(next, tags), parts);
  /**
   * The newest draft in parts, for a change that comes after a wait. The split trims the space
   * before the typed text, so the tags have their places in that text.
   */
  const latestDraft = (base = valueRef.current) => {
    return {
      parts: splitPastes(base),
      tags: moveTags(base, modelTagsRef.current, typedPart),
    };
  };
  // Send during a take: it waits for the take's words, then sends the draft with them.
  const sendAfterTake = React.useRef(false);
  // The draft that a `prefix` command left. It goes out once it is on screen, so the host sends it
  // with the setting that the command turned on.
  const prefixDraft = React.useRef<string | null>(null);
  // The draft with the take's words, so the send waits until the host shows it.
  const takeDraft = React.useRef<string | null>(null);
  // The recording that a pending Send waits for.
  const [takeFile, setTakeFile] = React.useState<"none" | "uploading" | "ready">("none");
  // The pasted pictures and dropped folders that the app still reads, and those that it read. A Send waits for all
  // of them, so they go with its message.
  type Arrived = { files?: File[]; folders?: string[]; refused?: unknown; chat: typeof chatKey };
  const [arriving, setArriving] = React.useState<{ open: number; done: Arrived[] }>({ open: 0, done: [] });
  const isArriving = arriving.open > 0 || arriving.done.length > 0;
  const sendAfterArrival = React.useRef<{ then?: SendThen; mode?: "steer" | "queue" } | null>(null);
  const arrive = (reading: Promise<Omit<Arrived, "chat">>) => {
    setArriving(({ open, done }) => ({ open: open + 1, done }));
    void reading
      .catch((refused: unknown) => ({ refused }))
      .then((read) => setArriving(({ open, done }) => ({ open: open - 1, done: [...done, { ...read, chat: chatKey }] })));
  };
  const dropTakeSend = () => {
    sendAfterTake.current = false;
    takeDraft.current = null;
    setTakeFile("none");
  };
  const updateDraft =
    onUpdate ??
    ((update: (text: string) => Message) => {
      const next = update(valueRef.current);
      putDraft(asWritten(next).text, latestDraft().tags, updatedParts(latest(), next));
    });
  // The draft the running take started in.
  const takeUpdate = React.useRef(updateDraft);
  const takeHold = React.useRef(onHold);
  const takeRecording = React.useRef(onRecording);
  const releaseTake = React.useRef<(() => void) | undefined>(undefined);
  const endHold = () => {
    releaseTake.current?.();
    releaseTake.current = undefined;
  };
  const dictation = useDictation({
    language: locale,
    onText: (text, incomplete) => {
      // The user checks cut-off words before they go out.
      if (incomplete) dropTakeSend();
      const add = inTypedText((prev) =>
        prev.trim() ? `${prev.replace(/\s+$/, "")} ${text}` : text,
      );
      if (sendAfterTake.current) takeDraft.current = asWritten(add(valueRef.current)).text;
      takeUpdate.current(add);
      // The editor remounts from the live text on this same commit —
      // focus it once it's back in the tree.
      requestAnimationFrame(() => editorRef.current?.focus());
    },
    onNotice: (message) => toast.info(message),
    draft: () => typedPart(valueRef.current),
    onEnd: endHold,
    onRecording:
      onRecording &&
      ((file) => {
        const attached = takeRecording.current?.(file);
        if (!attached || !sendAfterTake.current) return;
        setTakeFile("uploading");
        void attached.then((ready) => {
          if (!sendAfterTake.current) return;
          if (ready) setTakeFile("ready");
          else dropTakeSend();
        });
      }),
    // The chat page mounts a new composer on a chat change.
    outlives: Boolean(onUpdate),
  });
  const reduceMotion = useReducedMotion();
  const dictating = dictation.state.kind !== "idle";
  const recording = dictation.state.kind === "rec";
  // The mic unmounts when a take starts, so a keyboard start hands its focus to Stop.
  const keyboardStart = React.useRef(false);
  // Without a mid-turn handler a streaming turn locks the input as before.
  const locked = Boolean(streaming && !midTurn);
  const hasDraft = value.trim().length > 0;
  const canSend = hasDraft || sendsEmpty;
  // Like the Claude app, an empty box shows only the mic; a take keeps the slot while it runs.
  const showSend = canSend || dictating;
  // A take's words can still fill an empty draft, so Send works during the take.
  const sendsTake = (recording || dictation.state.kind === "busy") && !locked;
  // An agent chat swaps Send for Stop while it answers and the box is empty,
  // so a touch screen, which has no Escape key, can still stop the answer.
  // Line comments alone do not count: a mid-turn send needs typed text.
  // While a take is transcribed the slot stays on Send: a second click on the
  // take's Stop must not stop the reply.
  const stop = recording
    ? { label: msg("agent.composer.record_finish"), onClick: dictation.finish }
    : streaming && onStop && (!midTurn || !hasDraft) && dictation.state.kind !== "busy"
      ? { label: stopAriaLabel, onClick: onStop }
      : null;
  // A command whose options the menu lists after a pick: the draft is then
  // the options' filter, not "/name value" typed out.
  // It belongs to one chat, so a chat change never clears the next chat's draft as its filter.
  const [picker, setPicker] = React.useState<{ name: string; chat: typeof chatKey } | null>(null);
  const picking = picker && picker.chat === chatKey ? picker.name : null;
  const setPicking = (name: string | null) => setPicker(name ? { name, chat: chatKey } : null);
  const { suggestion, dismiss: dismissSuggestion } = useNextPrompt({
    messages: suggest?.messages,
    model: suggest?.model,
    chatId: suggest?.chatId,
    fetcher: suggest?.fetcher,
    provided: suggest?.provided,
    agentSuggests: suggest?.agentSuggests,
    draft: value,
    streaming: Boolean(streaming),
    // A picker empties the draft for its filter; a suggestion there would
    // hide the placeholder and Tab could not take it.
    disabled: Boolean(disabled || dictating || picking),
  });
  const suggestionHintId = React.useId();
  const devicePrefs: DevicePrefs & { formattedDraft?: boolean; skillsInSlashMenu?: boolean } =
    useDevicePrefs();
  const midTurnLabel = msg(
    devicePrefs.followUp === "steer" ? "agent.pending.steer" : "agent.composer.queue",
  );
  /** The draft shows its Markdown source, with no format. */
  const sourceDraft = devicePrefs.formattedDraft === false;
  // Every agent chat passes its transcript for suggestions, so the same
  // messages feed the Up/Down recall of what the user sent.
  // Each entry has the tags that the draft shows for it, so an edit of the tags is seen as one.
  const history = React.useMemo(
    () =>
      sentHistory(suggest?.messages).map((entry) => ({
        ...entry,
        tags: standingTags(entry.text, entry.tags),
      })),
    [suggest?.messages],
  );
  const historyNav = React.useRef(HISTORY_IDLE);
  // Long pastes live in `value` as tagged blocks; the textarea only edits
  // what was typed, and each block shows as a card above it.
  const draft = splitPastes(value);
  // The editor shows the typed text only. The split trims the space before it when the draft has a
  // card, so a tag's places can differ from those in the draft.
  const draftTags = React.useMemo(
    () => moveTags(value, modelTags, typedPart),
    [value, modelTags],
  );
  const draftParts = React.useMemo(
    () => movedParts(value, modelParts, typedPart),
    [value, modelParts],
  );
  // A "/name" that the user did not write is text: it opens no menu and runs nothing.
  const ownSlash =
    !draftParts.length || typedCommand({ text: draft.text, modelParts: draftParts }) !== null;
  // True only for the render in which the user removes an attachment.
  const [removing, setRemoving] = React.useState(false);
  React.useEffect(() => {
    if (removing) setRemoving(false);
  }, [removing]);
  const setPastes = (pastes: string[], text = draft.text) =>
    putDraft(joinPastes({ ...draft, text, pastes }), draftTags);
  const setFiles = (files: AttachedFile[]) =>
    putDraft(joinPastes({ ...draft, files }), draftTags);

  const [ownSecrets] = React.useState(() => new Map<string | number, PastedSecret[]>());
  const [, showSecrets] = React.useReducer((count: number) => count + 1, 0);
  const secretsOf = pastedSecrets ?? ownSecrets;
  const secretsKey = chatKey ?? "";
  const secrets = secretsOf.get(secretsKey) ?? [];
  const changeSecrets = (update: (secrets: PastedSecret[]) => PastedSecret[]) => {
    const next = update(secretsOf.get(secretsKey) ?? []);
    if (next.length) secretsOf.set(secretsKey, next);
    else secretsOf.delete(secretsKey);
    showSecrets();
  };
  /** Whether a pasted key still waits. The message can need it, so the user decides about it first. */
  const secretWaits = () => {
    if (!secrets.length) return false;
    toast.info(msg("agent.pasted_secret.decide"));
    return true;
  };
  // When the user pressed Cmd/Ctrl+Shift+V, which pastes a key as it is.
  const plainPasteAt = React.useRef(-Infinity);

  const [slashHighlight, setSlashHighlight] = React.useState<Highlight | null>(null);
  // Escape hides the menu for this exact draft; typing shows it again.
  const [slashDismissed, setSlashDismissed] = React.useState<string | null>(null);
  const slashListId = React.useId();
  // The menu shows only while the editor has focus, so it never stays
  // open next to the model menu or another popup.
  const [focused, setFocused] = React.useState(false);
  const plainDraft = !draft.pastes.length && !draft.files.length;
  // A draft that runs as a command marks "/name" as a token.
  const tokenLength =
    slash && ownSlash && !picking && plainDraft && !disabled && !locked
      ? slashTokenLength(draft.text, slash.commands)
      : 0;
  // The editor compares the fields, so a new object each render is fine.
  const ready = models ?? NO_MODELS;
  const hoverCards = [...(skills ?? NO_SKILLS), ...modelTagCards(draftTags)];
  const skillHover = useSkillHover(picking ? NO_SKILLS : hoverCards);
  const paint = {
    slashLength: tokenLength,
    mentions: Boolean(mentions?.length) && !picking,
    skills: !picking && skills ? skills.map((s) => s.name) : [],
    models: picking ? NO_MODELS : ready,
  };
  const pickingCommand = picking
    ? slash?.commands.find((c) => c.name === picking && !c.hidden && c.options?.length)
    : undefined;
  // The picked command can lose its options or go hidden while the picker is
  // open; its filter text must not stay as a message to send.
  React.useEffect(() => {
    if (picking && !pickingCommand) {
      setPicking(null);
      onChange("");
    }
  }, [picking, pickingCommand, onChange]);
  const menu = !(slash && focused && plainDraft && !disabled && !dictating)
    ? null
    : pickingCommand
      ? optionsMenu(pickingCommand, draft.text)
      : ownSlash && slashDismissed !== draft.text
        ? slashMenu(
            draft.text,
            withSkills(slash.commands, skills ?? NO_SKILLS, devicePrefs.skillsInSlashMenu !== false),
          )
        : null;
  // The cursor decides which "@query" the file menu filters by.
  const [cursor, setCursor] = React.useState<CursorBlock>(NO_CURSOR);
  const [mentionHighlight, setMentionHighlight] = React.useState<Highlight | null>(null);
  // Escape hides the file menu for the "@" at this position until the cursor leaves that "@query".
  const [mentionDismissed, setMentionDismissed] = React.useState<number | null>(null);
  const mentionListId = React.useId();
  const mentionTyped = mentionAt(cursor.text, cursor.offset);
  const [effortStep, setEffortStep] = React.useState<EffortStep | null>(null);
  // The level that the slider shows. Only a release or a key press puts it in the draft.
  const [stepLevel, setStepLevel] = React.useState<string | null>(null);
  const effortTrackRef = React.useRef<HTMLDivElement>(null);
  const canPick = !menu && focused && !disabled && !locked && !dictating;
  const step = effortStep && canPick && holdsStep(effortStep, cursor) ? effortStep : null;
  const stepStops = step
    ? sliderStops(step.model.efforts ?? [], knownDefault(step.model) === undefined)
    : [];
  const mention =
    (mentions?.length || folderFiles || skills?.length || chats?.length || models?.length) &&
    canPick &&
    !step &&
    !cursor.inTag &&
    mentionTyped &&
    mentionDismissed !== cursor.base + mentionTyped.start
      ? mentionTyped
      : null;
  const mentionItems: MentionItem[] = mention
    ? [
        ...matchModels(ready, mention.query).map(
          (model): MentionItem => ({ kind: "model", model }),
        ),
        ...(skills ? matchSkills(skills, mention.query) : []).map(
          (skill): MentionItem => ({ kind: "skill", skill }),
        ),
        ...matchChats(chats ?? [], mention.query).map(
          (chat): MentionItem => ({ kind: "chat", chat }),
        ),
        ...matchMentions(mentions ?? folderFiles?.paths ?? [], mention.query).map(
          (path): MentionItem => ({ kind: "file", path }),
        ),
      ]
    : [];
  const filesPending = Boolean(mention && !mentions && folderFiles && !folderFiles.paths);
  const mentionOpen = Boolean(mention);
  const refreshFiles = folderFiles?.refresh;
  React.useEffect(() => {
    if (mentionOpen) refreshFiles?.();
  }, [mentionOpen, refreshFiles]);
  const mentionLabel = models?.length
    ? "agent.mention.menu_models"
    : skills?.length
      ? "agent.mention.menu_all"
      : "agent.mention.menu";
  const mentionNoMatch = models?.length
    ? "agent.mention.no_match_models"
    : skills?.length
      ? "agent.mention.no_match_all"
      : "agent.mention.no_match";
  // A menu that hides for a moment (no focus, the effort step) opens again on the same row.
  const keepsHighlight = !focused || step !== null;
  const mentionRows = mentionItems.map((item) => mentionHighlightRow(item, mention!.query));
  const mentionLit = mention
    ? nextHighlight(mentionHighlight, `${cursor.base + mention.start}`, mention.query, mentionRows)
    : keepsHighlight
      ? mentionHighlight
      : null;
  if (mentionLit !== mentionHighlight) setMentionHighlight(mentionLit);
  const mentionRow = Math.max(
    0,
    mentionRows.findIndex((row) => row.key === mentionLit?.key),
  );
  const popup = Boolean(menu || mention);
  const listId = mention ? mentionListId : slashListId;
  const menuRows = menu
    ? slashRows(menu, picking ? draft.text : draft.text.replace(/^\/\S*\s/, ""))
    : [];
  const slashLit = menu
    ? nextHighlight(
        slashHighlight,
        menu.kind === "commands" ? "commands" : `options:${menu.command.name}`,
        draft.text,
        menuRows,
      )
    : keepsHighlight
      ? slashHighlight
      : null;
  if (slashLit !== slashHighlight) setSlashHighlight(slashLit);
  const slashRow = Math.max(
    0,
    menuRows.findIndex((row) => row.key === slashLit?.key),
  );
  const moveSlash = (index: number) =>
    setSlashHighlight((lit) => lit && { ...lit, key: menuRows[index]!.key, moved: true });
  const moveMention = (index: number) =>
    setMentionHighlight((lit) => lit && { ...lit, key: mentionRows[index]!.key, moved: true });
  const slashActiveId = menu?.items.length
    ? `${slashListId}-${slashRow}`
    : mentionItems.length
      ? `${mentionListId}-${mentionRow}`
      : undefined;
  // Arrow keys can move the highlight past the menu's scroll edge.
  React.useEffect(() => {
    if (slashActiveId) document.getElementById(slashActiveId)?.scrollIntoView({ block: "nearest" });
  }, [slashActiveId]);

  const fileInputRef = React.useRef<HTMLInputElement | null>(null);
  const [lengthNotice, setLengthNotice] = React.useState<string | null>(null);
  const maxLength = midTurn?.maxLength ?? 20_000;
  const headLength = midTurn?.queued.find((item) => !item.uncertain)?.text.length ?? 0;
  const tooLong = (count: number) => msg("agent.pending.too_long", { count, max: maxLength });
  const [dropping, setDropping] = React.useState(false);
  const dropDepth = React.useRef(0);
  const dragsFiles = (e: React.DragEvent) => e.dataTransfer.types.includes("Files");
  const canDrop = !inline && attachments && !disabled && !locked;
  // A composer that locks mid-drag drops the highlight; no drop event comes to clear it.
  React.useEffect(() => {
    if (canDrop) return;
    dropDepth.current = 0;
    setDropping(false);
  }, [canDrop]);

  // Another chat's draft is on screen. What the composer holds beside the text
  // belongs to the chat before it.
  const leaveChat = React.useEffectEvent((updateLeft: typeof updateDraft) => {
    // The pending send of a take that ends after a chat change must not send in the other chat.
    dropTakeSend();
    sendAfterArrival.current = null;
    if (recording) dictation.finish();
    // The microphone is not on yet, so all the words come in this chat.
    else if (dictation.starting) {
      // This chat's model takes audio and the other's does not, or the reverse.
      if (Boolean(takeRecording.current) !== Boolean(onRecording)) dictation.discard();
      takeUpdate.current = updateDraft;
      takeHold.current = onHold;
      takeRecording.current = onRecording;
    }
    // In a picker the draft is only the options' filter, not a message to keep.
    if (picker && onUpdate) updateLeft(() => "");
    setPicker(null);
    prefixDraft.current = null;
    setSlashHighlight(null);
    setSlashDismissed(null);
    setMentionHighlight(null);
    setMentionDismissed(null);
    setEffortStep(null);
    setCursor(NO_CURSOR);
    setLengthNotice(null);
    historyNav.current = HISTORY_IDLE;
    // The new editor mounts without the focus that the old one had.
    if (focused) editorRef.current?.focus();
  });
  const shownChat = React.useRef({ key: chatKey, update: updateDraft });
  React.useLayoutEffect(() => {
    const left = shownChat.current;
    shownChat.current = { key: chatKey, update: updateDraft };
    if (left.key !== chatKey) leaveChat(left.update);
  });
  // After `leaveChat`, which can move the take to the new chat.
  const taking = dictation.starting || recording || dictation.state.kind === "busy";
  React.useLayoutEffect(() => {
    if (!taking) return;
    endHold();
    releaseTake.current = takeHold.current?.();
  }, [taking, chatKey]);

  // A paste that clears the draft passes "": `valueRef` updates only after the next render.
  const attachFiles = (picked: File[], base = valueRef.current) => {
    if (takesFiles) {
      takesFiles(picked);
      return;
    }
    const {
      claimed,
      extra,
      rest,
    } = claimsFile ? splitClaimed(picked, claimsFile) : { claimed: null, extra: [], rest: picked };
    if (claimed) onAttachFile?.(claimed);
    for (const file of extra)
      toast.error(msg("agent.composer.attach_one_dataset", { name: file.name }));
    const { media, cards } = sortAttachments(rest, Boolean(onMediaFiles));
    if (media.length) onMediaFiles?.(media);
    if (!cards.length) return;
    const { parts, tags } = latestDraft(base);
    putDraft(joinPastes({ ...parts, files: [...parts.files, ...cards.map(({ card }) => card)] }), tags);
    onOriginalFiles?.(cards.map(({ file, card }) => ({ file, card: card.id })));
  };

  /** Take a file paste or a long text paste as a card; true when the composer took it. */
  const handlePaste = (e: ClipboardEvent, view: EditorView): boolean => {
    const pasted = e.clipboardData?.getData("text/plain") ?? "";
    const pastedAsIs = e.timeStamp - plainPasteAt.current < 1000;
    plainPasteAt.current = -Infinity;
    const found =
      isLocalMode() && !pastedAsIs ? takeSecrets(pasted, secrets.map(({ name }) => name)) : null;
    if (found) {
      e.preventDefault();
      changeSecrets((all) => [...all, ...found.secrets]);
      if (shouldAttachPaste(found.rest)) {
        if (picking) setPicking(null);
        setPastes([...draft.pastes, found.rest], picking ? "" : draft.text);
      } else if (found.rest) view.pasteText(found.rest);
      return true;
    }
    const image = wslImageOf(e.clipboardData);
    if (image) {
      e.preventDefault();
      arrive(image.then((file) => ({ files: file ? [file] : [] })));
      return true;
    }
    // Office apps put a picture of the copied cells beside the text; only a
    // paste with no text is a file paste.
    const pastedFiles = Array.from(e.clipboardData?.files ?? []);
    const attachesFiles = pastedFiles.length > 0 && !pasted;
    if (!attachesFiles && !shouldAttachPaste(pasted)) return false;
    e.preventDefault();
    // An attachment hides the menu, so an open picker closes and drops its
    // filter text, as a blur does; else that text would go out as a message.
    if (picking) setPicking(null);
    if (attachesFiles) {
      if (picking) onChange("");
      attachFiles(pastedFiles, picking ? "" : undefined);
      return true;
    }
    setPastes([...draft.pastes, pasted], picking ? "" : draft.text);
    return true;
  };

  /** Add the paths of dropped folders. */
  const mentionFolders = (folders: readonly string[]) => {
    const paths = folders.filter((path) => !/["\r\n]/.test(path));
    if (!paths.length) return;
    const added = `${paths.map((path) => pathToken(`${path}/`)).join(" ")} `;
    updateDraft(
      inTypedText((prev) => (prev.trim() ? `${prev.replace(/\s+$/, "")} ${added}` : added)),
    );
    refocus();
  };

  const refocus = () => requestAnimationFrame(() => editorRef.current?.focus());

  // Finish turns into a disabled mic, so focus falls to the body, and the
  // error strip has no editor. Bring focus back when the editor returns,
  // unless the user moved it somewhere else meanwhile.
  const dictationKind = dictation.state.kind;
  const prevDictationKind = React.useRef(dictationKind);
  React.useEffect(() => {
    const prev = prevDictationKind.current;
    prevDictationKind.current = dictationKind;
    if (prev === "err" && dictationKind === "idle" && document.activeElement === document.body) {
      refocus();
    }
  }, [dictationKind]);

  const micRef = React.useRef<HTMLButtonElement>(null);

  /** Run the draft as a command, when the user wrote its name. */
  const runDraft = () => ownSlash && runSlash(draft.text);

  /** Run a command that the user typed or picked. */
  React.useEffect(() => {
    if (focusKey) refocus();
  }, [focusKey]);

  const runSlash = (text: string, fromMenu = false): boolean => {
    if (!slash) return false;
    const call = parseSlashCommand(text, slash.commands);
    if (!call) return false;
    const { command } = call;
    // This app's own command takes no attachment, so with one it is a message. The CLI must never
    // get its own command as a message when this app runs or refuses it.
    if (!plainDraft && !command.cli && !command.claimed) return false;
    if (command.notice) {
      toast.info(command.notice);
      return true;
    }
    // The isolates keep "/name" whole between right-to-left words.
    const name = `\u2066/${command.name}\u2069`;
    if (!plainDraft && (command.hidden || !command.prefix)) {
      if (command.hidden) toast.error(msg("agent.slash.unavailable", { command: name }));
      else toast.info(msg("agent.slash.no_attachments", { command: name }));
      return true;
    }
    const typed: TypedText = {
      text: afterName(draft.text),
      modelTags: moveTags(draft.text, draftTags, afterName),
      modelParts: movedParts(draft.text, draftParts, afterName),
    };
    if (command.prefix && !command.hidden && (call.arg || !plainDraft)) {
      const next = joinPastes({ ...draft, text: typed.text });
      prefixDraft.current = next;
      putDraft(next, typed.modelTags, typed.modelParts);
      slash.run(command, call.arg, fromMenu, typed);
      return true;
    }
    // Clear first: a command may set the draft itself (a /fork at the first message restores it).
    onChange("");
    if (command.hidden || (command.as === "voice" && (!micRef.current || micRef.current.disabled)))
      toast.error(msg("agent.slash.unavailable", { command: name }));
    // The button owns the start of a take, so the command starts one only when the button can.
    else if (command.as === "voice") micRef.current!.click();
    else slash.run(command, call.arg, fromMenu, typed);
    setSlashDismissed(null);
    setPicking(null);
    return true;
  };

  // Enter or a click runs the row at once. A command with options opens
  // them in the menu, and one that needs typed text fills the draft. Tab
  // completes the draft, as in a terminal, but runs the row in a picker or a
  // labels-only menu.
  const pickSlash = (index: number, run: boolean) => {
    if (!menu || !menu.items[index]) return;
    const skill = menu.kind === "commands" ? skillOfRow(menu.items[index]) : null;
    if (skill !== null) {
      onChange(joinPastes({ ...draft, text: `$${skill} ` }));
      refocus();
      return;
    }
    const action = run ? slashPickAction(menu, index) : "fill";
    if (action === "run" && runSlash(completeSlash(menu, index), menu.kind === "options")) return;
    if (action === "options" && menu.kind === "commands") {
      setPicking(menu.items[index].name);
      onChange("");
    } else {
      onChange(joinPastes({ ...draft, text: completeSlash(menu, index) }));
    }
    refocus();
  };

  const openStep = (next: EffortStep) => {
    setStepLevel(next.edit?.effort ?? knownDefault(next.model) ?? null);
    setEffortStep(next);
  };

  /** Open the effort step of a tag in the draft; false when its model has no levels. */
  const editTag = (token: DocModelToken | undefined): boolean => {
    const view = editorRef.current?.view;
    const model = ready.find((m) => m.value === token?.tag.value);
    if (!view || !token || !model?.efforts?.length || disabled || locked) return false;
    const { from, to, tag } = token;
    const { head } = view.state.selection;
    if (head < from || head > to)
      view.dispatch(view.state.tr.setSelection(TextSelection.create(view.state.doc, to)));
    setCursor(cursorBlock(view));
    const text = view.state.doc.textBetween(from, to);
    openStep({ model, from, to, text, edit: { effort: tag.effort ?? null } });
    return true;
  };

  const pickEffort = (effort: string | null) => {
    const view = editorRef.current?.view;
    if (!step || !view) return;
    const token = modelTokenText(step.model, ready, effort);
    // A new tag gets one space after it, and a space that is there merges in.
    const spaced = !step.edit && cursor.text[step.to - cursor.base] === " ";
    const { value: model, label } = step.model;
    const tag = effort ? { value: model, label, effort } : { value: model, label };
    view.dispatch(
      pickTag(view.state.tr, tag, token, step.from, step.to + (spaced ? 1 : 0), !step.edit),
    );
    setEffortStep(null);
    view.focus();
  };

  const pickMention = (index: number) => {
    const item = mentionItems[index];
    const view = editorRef.current?.view;
    if (!mention || !item || !view) return;
    // As insertMention: the token replaces "@query", and one space after the cursor merges in.
    // A skill goes in as "$name", the token the server and Codex read as a picked skill.
    // A model goes in as "@name", and one with effort levels first asks for the level.
    if (item.kind === "model" && item.model.efforts?.length) {
      const from = cursor.base + mention.start;
      const to = cursor.base + cursor.offset;
      const text = cursor.text.slice(mention.start, cursor.offset);
      openStep({ model: item.model, from, to, text });
      return;
    }
    const from = cursor.base + mention.start;
    const to = cursor.base + cursor.offset + (cursor.text[cursor.offset] === " " ? 1 : 0);
    if (item.kind === "model") {
      const { value: model, label } = item.model;
      const token = modelTokenText(item.model, ready);
      view.dispatch(pickTag(view.state.tr, { value: model, label }, token, from, to, true));
    } else if (item.kind === "chat") {
      // A model can write a title, so the mark keeps an "@" or "$" name in it from acting.
      const marks = [
        schema.marks.link.create({ href: chatHref(item.chat.id) }),
        schema.marks.model_part.create(),
      ];
      const title = schema.text(item.chat.title.replace(/\s+/g, " ").trim(), marks);
      const tr = view.state.tr.replaceWith(from, to, [title, schema.text(" ")]);
      view.dispatch(tr.scrollIntoView());
    } else {
      const token = item.kind === "skill" ? `$${item.skill.name} ` : `${pathToken(item.path)} `;
      view.dispatch(view.state.tr.insertText(token, from, to).scrollIntoView());
    }
    view.focus();
  };

  const sendMidTurn = (mode: "steer" | "queue", go?: "new" | "next") => {
    if (!midTurn || disabled || dictating) return;
    if (isArriving) {
      sendAfterArrival.current = { then: go, mode };
      return;
    }
    // A running reply already shows in the chat, so the refusal needs no words; the draft
    // and its files stay and go with Send once the reply ends.
    if (mediaWaiting && !composeMidTurn) return;
    if (!(hasDraft || mediaWaiting) || secretWaits()) return;
    if (value.trim().length > maxLength) {
      setLengthNotice(value);
      return;
    }
    const typed = asMessage({ text: value, modelParts });
    if (acceptsMidTurn && !acceptsMidTurn(typed)) return;
    const composed: ReturnType<NonNullable<typeof composeMidTurn>> =
      mediaWaiting && composeMidTurn ? composeMidTurn() : { message: typed };
    if (!composed) return;
    const { message, extra } = composed;
    setLengthNotice(null);
    // A CLI cannot run a command inside a turn, so a command waits for the turn's end.
    if (mode === "queue" || (ownSlash && slash && sentCommand(draft.text, slash.commands)))
      midTurn.queue(message, extra);
    else if (midTurn.canSteer || !onStop) midTurn.steer(message, extra);
    // This turn takes no message: stop it, then send this one as the next turn.
    else {
      midTurn.interruptWith(message, extra);
      onStop();
    }
    onChange("");
    if (go) onSubmitAndGo?.(go, true);
  };

  const handleSubmit = (e: { preventDefault: () => void }, then?: SendThen) => {
    e.preventDefault();
    if (isArriving) {
      sendAfterArrival.current = { then };
      return;
    }
    // Send during a take ends it and sends once its words are in the draft, so no word is lost.
    if (dictating) {
      if (disabled || !sendsTake) return;
      sendAfterTake.current = true;
      if (recording) dictation.finish();
      return;
    }
    // A command runs mid-turn too: a model or effort change applies to the next turn.
    if (!disabled && !dictating && runDraft()) return;
    if (streaming) {
      sendMidTurn(readDevicePrefs().followUp, then === "background" ? undefined : then);
      return;
    }
    if (disabled || dictating || secretWaits() || !canSend) return;
    if (sendBlocked) {
      toast.info(sendBlocked);
      return;
    }
    // The layout effect on value shrinks the textarea when the host clears the
    // draft; a Send the host refuses keeps the draft and its height.
    if (then === "background" && onSubmitInBackground) onSubmitInBackground();
    else if ((then === "new" || then === "next") && onSubmitAndGo) onSubmitAndGo(then, false);
    else onSubmit();
  };

  const submitPrefixed = React.useEffectEvent(() => {
    // Not a steer: the running turn keeps the setting that it started with.
    if (streaming) sendMidTurn("queue");
    else handleSubmit({ preventDefault() {} });
  });
  React.useEffect(() => {
    const waiting = prefixDraft.current;
    prefixDraft.current = null;
    if (waiting !== null && waiting === value) submitPrefixed();
  }, [value]);

  const takeArrived = React.useEffectEvent((done: Arrived[]) => {
    const here = done.filter(({ chat }) => chat === chatKey);
    const files = here.flatMap((each) => each.files ?? []);
    if (files.length) attachFiles(files);
    mentionFolders(here.flatMap((each) => each.folders ?? []));
    const refusal = here.find(({ refused }) => refused);
    if (refusal) {
      // The message must not go without the folder that the user put in it.
      sendAfterArrival.current = null;
      showPathError(refusal.refused);
    }
    setArriving((now) => ({ ...now, done: now.done.slice(done.length) }));
  });
  const submitAfterArrival = React.useEffectEvent(({ then, mode }: { then?: SendThen; mode?: "steer" | "queue" }) => {
    // The reply can end during the read. Then this is a usual Send.
    if (mode && streaming) sendMidTurn(mode, then === "background" ? undefined : then);
    else handleSubmit({ preventDefault() {} }, then);
  });
  React.useEffect(() => {
    if (arriving.done.length) return takeArrived(arriving.done);
    if (arriving.open) return;
    const waiting = sendAfterArrival.current;
    sendAfterArrival.current = null;
    if (waiting) submitAfterArrival(waiting);
  }, [arriving]);

  const submitAfterTake = React.useEffectEvent(() => handleSubmit({ preventDefault() {} }));
  React.useEffect(() => {
    if (!sendAfterTake.current) return;
    // A failed take sends nothing: the draft stays for the user.
    if (dictationKind === "err") {
      dropTakeSend();
      return;
    }
    if (dictationKind !== "idle" || takeFile === "uploading") return;
    if (takeDraft.current !== null && value !== takeDraft.current) {
      // A host that reshapes the text (e.g. trims it) never shows the exact draft; send anyway.
      const timer = setTimeout(() => {
        if (!sendAfterTake.current) return;
        dropTakeSend();
        submitAfterTake();
      }, 500);
      return () => clearTimeout(timer);
    }
    dropTakeSend();
    submitAfterTake();
  }, [dictationKind, value, takeFile]);

  // A message with files or model tags needs a host that takes its files back.
  const canEditPending = (item: PendingMessage) =>
    !item.extra || Boolean(onTakeBack && editableInComposer(item));

  const editPending = async (id: string) => {
    const update = updateDraft;
    const takeBack = onTakeBack;
    const extra = midTurn?.queued.find((item) => item.id === id)?.extra;
    const release = onHold?.();
    try {
      const message = await midTurn?.edit(id);
      if (message == null) return;
      if (extra) {
        const { text: content, modelParts: written } = asWritten(message);
        const { media: files, modelTags: tagged } = extra;
        const sent = sentDraft({ role: "user", content, modelParts: written, media: files, modelTags: tagged });
        const next = appendSent({ ...latest(), parts: modelPartsRef.current, tags: modelTagsRef.current }, sent);
        onChange(next.text, next.tags, next.parts);
        takeBack?.(sent);
        refocus();
        return;
      }
      update(inTypedText((prev) => appendToDraft(prev, message)));
    } finally {
      release?.();
    }
    refocus();
  };

  const promotePending = (id: string) => {
    if (!midTurn) return;
    const item = midTurn.queued.find((entry) => entry.id === id);
    // It goes to the queue of the engine now, and the user can send it from there.
    if (item?.pulling) return;
    const joins =
      midTurn.canSteer &&
      (!item?.extra || (midTurn.files === "join" && isTextWithFiles(item))) &&
      (item?.mode !== "plan" || midTurn.takesPlans) &&
      !(item && slash && sentCommand(item.text, slash.commands));
    // The running turn cannot take this message: stop it, then send the message as the next turn.
    if (streaming && onStop && !joins) {
      midTurn.interrupt(id, noPlanMode);
      onStop();
    } else midTurn.promote(id, noPlanMode);
  };

  /** Send the first queued message now. False when none can go. */
  const sendFirstQueued = (): boolean => {
    const oldest = disabled ? undefined : midTurn?.queued.find((item) => !item.uncertain);
    if (oldest) promotePending(oldest.id);
    return Boolean(oldest);
  };

  /** Take the last queued message back into the draft. False when there is none. */
  const editLastQueued = (): boolean => {
    const last = disabled ? undefined : midTurn?.queued.at(-1);
    if (!midTurn || !last) return false;
    if (value !== "" || last.extra) {
      if (!canEditPending(last)) return false;
      void editPending(last.id);
      return true;
    }
    const message = midTurn.recallLast();
    if (message === null) return false;
    const { text, modelParts: parts } = asWritten(message);
    onChange(text, undefined, parts);
    refocus();
    return true;
  };

  /** Run a command of the composer that the user can give keys to. False: the press goes on. */
  const runKeyCommand = (command: KeyCommand, e: KeyboardEvent): boolean => {
    if (command === "thread.steerQueuedMessage") return sendFirstQueued();
    if (command === "thread.editQueuedMessage") return editLastQueued();
    if (command === "composer.sendAlternate") {
      if (!streaming || !(hasDraft || mediaWaiting || isArriving)) return false;
      if (!runDraft()) sendMidTurn(readDevicePrefs().followUp === "queue" ? "steer" : "queue");
      return true;
    }
    if (command === "composer.sendBackground" && onSubmitInBackground) handleSubmit(e, "background");
    else if (command === "composer.sendAndNewThread" && onSubmitAndGo) handleSubmit(e, "new");
    else if (command === "composer.sendAndNextThread" && onSubmitAndGo) handleSubmit(e, "next");
    else return false;
    return true;
  };

  // The editor calls this before its own keys. A key it prevents is the
  // composer's; any other key goes on to the editor (lists, code, breaks).
  const handleKeyDown = (e: KeyboardEvent, view: EditorView): boolean => {
    keyDown(e, view);
    return e.defaultPrevented;
  };

  const [stashOpen, setStashOpen] = React.useState(false);
  const restoreStashed = (entry: StashedDraft) => {
    // A picker's draft is only its filter.
    const prior = picking ? "" : valueRef.current;
    const next = appendSent(
      { text: prior, tags: modelTagsRef.current, parts: modelPartsRef.current },
      { ...entry, draft: entry.text },
    );
    setPicking(null);
    onChange(next.text, next.tags, next.parts);
    stash?.remove(entry.id);
    setStashOpen(false);
    refocus();
  };
  /** Cmd/Ctrl+S: put the draft aside, or bring one back to an empty composer. */
  const toggleStash = (drafts: DraftStash) => {
    if (!hasDraft || picking) {
      const [first, ...more] = drafts.entries;
      if (more.length) setStashOpen(true);
      else if (first) restoreStashed(first);
      return;
    }
    // The bytes of a file and the line comments are not in the text, so the stash cannot hold them.
    if (sendsEmpty || splitPastes(value).files.length) {
      toast.info(msg("agent.stash.files"));
      return;
    }
    const result = drafts.save({ text: value, tags: modelTags, parts: modelParts });
    if (result !== "saved") {
      toast.error(msg(result === "full" ? "agent.stash.full" : "agent.stash.failed"));
      return;
    }
    onChange("");
    toast.success(msg("agent.stash.saved"));
  };

  const formRef = React.useRef<HTMLFormElement>(null);
  const pressDictation = useDictationKey({
    mode: devicePrefs.dictationKeyMode,
    recording,
    start: () => micRef.current?.click(),
    finish: dictation.finish,
    // A take that already became text stays.
    discard: () => {
      if (!dictation.starting) return;
      dropTakeSend();
      dictation.discard();
    },
  });
  const dictationKey = React.useEffectEvent((e: KeyboardEvent) => {
    if (pressesCommand(e, "composer.dictation", isModLetter(e, "d", true))) {
      if (!showMic || !reachesControl(e, formRef.current)) return;
      e.preventDefault();
      pressDictation(e);
      return;
    }
    // Inside the text box the composer reads its own keys.
    if (
      !(e.target instanceof Node && editorRef.current?.view?.dom.contains(e.target)) &&
      commandOf(e) === "thread.steerQueuedMessage" &&
      reachesControl(e, formRef.current)
    ) {
      if (sendFirstQueued()) e.preventDefault();
      return;
    }
    if (e.key !== "Escape" || e.isComposing || e.defaultPrevented) return;
    if (!recording && dictationKind !== "busy" && !dictation.starting) return;
    const at = e.target;
    if (at !== document.body && !(at instanceof Node && formRef.current?.contains(at))) return;
    // The first Escape drops the take; it must not also stop the running reply.
    e.preventDefault();
    e.stopPropagation();
    dropTakeSend();
    dictation.discard();
  });
  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => dictationKey(e);
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  const keyDown = (e: KeyboardEvent, view: EditorView) => {
    // An IME owns its keys; Safari sends keyCode 229 without isComposing.
    if (e.isComposing || e.keyCode === 229) return;
    if (isModLetter(e, "v", true)) plainPasteAt.current = e.timeStamp;
    if (stash && pressesCommand(e, "composer.stash", isModLetter(e, "s", false))) {
      e.preventDefault();
      if (!e.repeat) toggleStash(stash);
      return;
    }
    const controlledPopupId = view.dom.getAttribute("aria-controls");
    const controlledPopup = controlledPopupId
      ? view.dom.ownerDocument.getElementById(controlledPopupId)
      : null;
    const menuOpen =
      view.dom.getAttribute("aria-expanded") === "true" ||
      controlledPopup?.getAttribute("data-state") === "open";
    const popupOpen = Boolean(suggestion || menuOpen);
    if (heldKeyActs(e, popupOpen)) {
      e.preventDefault();
      return;
    }
    if (
      handleComposerEscape(
        e,
        {
          streaming: Boolean(streaming),
          popupOpen,
          composing: false,
          stops: pressesCommand(e, "thread.stop", e.key === "Escape"),
        },
        onStop,
      )
    )
      return;
    const bareKey = !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey;
    if (step) {
      const track = effortTrackRef.current;
      const next = bareKey
        ? stepEffort(
            step.model.efforts ?? [],
            stepLevel,
            e.key,
            !!track && getComputedStyle(track).direction === "rtl",
            knownDefault(step.model) === undefined,
          )
        : undefined;
      if (next !== undefined) {
        e.preventDefault();
        setStepLevel(next);
        return;
      }
      // Without a tag yet, both keys go back to the models: the "@query" is still there.
      if (e.key === "Escape" || (e.key === "Backspace" && bareKey && !step.edit)) {
        e.preventDefault();
        e.stopPropagation();
        setEffortStep(null);
        return;
      }
      if ((e.key === "Tab" || e.key === "Enter") && !e.shiftKey) {
        e.preventDefault();
        pickEffort(stepLevel);
        return;
      }
    }
    if (ready.length && view.state.selection.empty) {
      const { head } = view.state.selection;
      const token = docModelTokens(view.state.doc).find((t) => head > t.from && head <= t.to);
      if (token && e.key === "ArrowDown" && e.altKey && editTag(token)) {
        e.preventDefault();
        return;
      }
      // A part of an effort word names no level, so Backspace removes the word.
      if (token && e.key === "Backspace" && bareKey && head === token.to && token.nameEnd < head) {
        e.preventDefault();
        const { value: model, label } = token.tag;
        const name = view.state.doc.textBetween(token.from, token.nameEnd);
        const tag = { value: model, label };
        view.dispatch(pickTag(view.state.tr, tag, name, token.from, token.to, false));
        return;
      }
    }
    if (mention) {
      const next = stepSlashMenu(mentionRow, mentionItems.length, e.key);
      if (next !== undefined) {
        e.preventDefault();
        moveMention(next);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setMentionDismissed(cursor.base + mention.start);
        return;
      }
      if ((e.key === "Tab" || e.key === "Enter") && !e.shiftKey && mentionItems.length) {
        e.preventDefault();
        pickMention(mentionRow);
        return;
      }
    }
    if (menu) {
      const step = stepSlashMenu(slashRow, menu.items.length, e.key);
      if (step !== undefined) {
        e.preventDefault();
        moveSlash(step);
        return;
      }
      if (e.key === "Escape" || (e.key === "Backspace" && picking && !draft.text)) {
        e.preventDefault();
        e.stopPropagation();
        if (picking) {
          setPicking(null);
          onChange("");
        } else setSlashDismissed(draft.text);
        return;
      }
      if ((e.key === "Tab" || e.key === "Enter") && !e.shiftKey) {
        e.preventDefault();
        const row = menu.kind === "commands" ? menu.items[slashRow] : undefined;
        // A CLI's command typed to its end needs no fill, so one Enter sends it.
        if (
          e.key === "Enter" &&
          row?.send &&
          draft.text === `/${row.name}` &&
          !parseSlashCommand(draft.text, slash?.commands ?? [])
        ) {
          handleSubmit(e);
          return;
        }
        // In a picker or a labels-only menu the draft is only a filter, so
        // Tab picks the row too; filling it would put a hidden value there.
        pickSlash(
          slashRow,
          e.key === "Enter" || !!picking || (menu.kind === "options" && !!menu.command.labelsOnly),
        );
        return;
      }
    }
    const suggestAction = suggestKeyAction(e, {
      suggestion,
      draft: value,
      streaming: Boolean(streaming),
    });
    if (suggestAction === "accept") {
      e.preventDefault();
      onChange(suggestion);
      refocus();
      return;
    }
    if (suggestAction === "dismiss") {
      e.preventDefault();
      e.stopPropagation();
      dismissSuggestion();
      return;
    }
    // In a list, a heading or code, Enter and Tab edit the draft instead of sending it.
    if (bareKey && e.key === "Enter" && !sourceDraft && enterIsEditing(view.state)) return;
    if (bareKey && e.key === "Tab" && tabIsEditing(view)) return;
    const { sendKey, followUp } = readDevicePrefs();
    // With Cmd/Ctrl+Enter as the send key, plain Enter is the editor's new line.
    if (bareKey && e.key === "Enter" && sendKey === "mod-enter") return;
    // The rest of the keys send or queue the draft, which a held key must not do after a pick.
    if (e.repeat && bareKey && (e.key === "Enter" || (e.key === "Tab" && streaming))) {
      e.preventDefault();
      return;
    }
    const byRules = hasKeyRules();
    const command = commandOf(
      e,
      {
        composerFocus: true,
        composerEmpty: !canSend && !mediaWaiting && !isArriving,
        turnRunning: Boolean(streaming),
        draftThreadRoute: Boolean(onSubmitInBackground) && !streaming,
      },
      sendKey === "mod-enter",
    );
    if (command) {
      if (!e.repeat && runKeyCommand(command, e)) {
        e.preventDefault();
        return;
      }
      // Keys of another command must not send. Without a queue and a draft, these two go on.
      const goesOn = command === "thread.steerQueuedMessage" || command === "composer.sendAlternate";
      if (e.key === "Enter" && !goesOn) return;
    }
    if (!byRules && onSubmitAndGo && e.key === "Enter" && (e.metaKey || e.ctrlKey) && e.altKey) {
      e.preventDefault();
      if (!e.repeat) handleSubmit(e, e.shiftKey ? "next" : "new");
      return;
    }
    // The user's rules own Shift+Enter with Cmd/Ctrl.
    if (midTurn && !disabled && !(byRules && e.key === "Enter" && e.shiftKey)) {
      const action = midTurnKeyAction(e, {
        streaming: Boolean(streaming),
        draft: value,
        queuedCount: midTurn.queued.length,
        holdsMore: sendsEmpty || isArriving,
        // Cmd/Ctrl+Enter that no rule claims does as the send key.
        sendKey: byRules && !bareKey ? "mod-enter" : sendKey,
        followUp,
      });
      if (action === "send-now") {
        e.preventDefault();
        sendFirstQueued();
        return;
      }
      if (action === "recall") {
        if (editLastQueued()) e.preventDefault();
        return;
      }
      if (action) {
        e.preventDefault();
        // Enter and Tab during a reply skip handleSubmit, so run a command here.
        if (runDraft()) return;
        sendMidTurn(action);
        return;
      }
    }
    const inCode = Boolean(view.state.selection.$from.parent.type.spec.code);
    const direction = menuOpen || inCode ? null : historyKeyDirection(e, historyField(view));
    if (direction) {
      const now = { text: value, tags: modelTags, parts: modelParts };
      const step = stepHistory(history, historyNav.current, now, direction);
      if (step) {
        e.preventDefault();
        historyNav.current = step.nav;
        putDraft(step.entry.text, step.entry.tags, step.entry.parts);
        refocus();
      }
      return;
    }
    // With Cmd/Ctrl+Enter as the send key, Shift makes the background start.
    if (
      !byRules &&
      onSubmitInBackground &&
      e.key === "Enter" &&
      (e.metaKey || e.ctrlKey) &&
      !e.altKey &&
      e.shiftKey === (sendKey === "mod-enter")
    ) {
      e.preventDefault();
      handleSubmit(e, "background");
      return;
    }
    if (e.key === "Enter" && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  return (
    <form
      ref={formRef}
      data-chat-composer-form
      onSubmit={(e) => handleSubmit(e)}
      className={cn(
        "app-own-colors border-t border-border/40 px-3 pt-3 shrink-0",
        hasBar ? "pb-1.5" : "pb-3",
        className,
      )}
    >
      {lengthNotice === value && (
        <p role="alert" className="px-2 py-1 text-xs text-destructive">
          {tooLong(value.trim().length)}
        </p>
      )}
      {midTurn && (
        <PendingMessages
          key={chatKey}
          queued={midTurn.queued}
          steering={midTurn.steering}
          canPromote={
            Boolean(streaming && onStop) || midTurn.canSteer || (midTurn.paused && !streaming)
          }
          paused={midTurn.paused && !midTurn.interrupting}
          noPlanMode={noPlanMode}
          filesWait={Boolean(streaming) && midTurn.canSteer && midTurn.files === "wait"}
          streaming={Boolean(streaming)}
          sendNowReason={headLength > maxLength ? tooLong(headLength) : undefined}
          canEdit={canEditPending}
          onResume={() => midTurn.resume(noPlanMode)}
          onPromote={promotePending}
          onEdit={(id) => void editPending(id)}
          onRemove={midTurn.remove}
          onReorderQueued={midTurn.reorderQueued}
          onReorderSteering={midTurn.reorderSteering}
        />
      )}
      <ComposerLoader active={Boolean(streaming)} radius={8} hue={streamingHue}>
        <div
          data-slot="composer-host"
          className={cn(
            "relative rounded-soft border border-border bg-muted/20 transition-colors duration-300",
            "focus-within:border-[var(--composer-accent,var(--primary-fill))]",
            // While the agent answers, the surface takes a faint tint of the rim light's
            // color, so the border and the light read as one piece.
            streaming &&
              "border-[color-mix(in_srgb,var(--composer-accent,var(--primary-fill))_35%,var(--border))] bg-[color-mix(in_srgb,var(--composer-accent,var(--primary-fill))_6%,transparent)] focus-within:border-[color-mix(in_srgb,var(--composer-accent,var(--primary-fill))_55%,var(--border))]",
            inline && "flex min-h-[44px] items-end gap-1 p-1",
            dropping && "border-[var(--composer-accent,var(--primary-fill))]",
          )}
          style={
            streamingHue
              ? ({ "--composer-accent": streamingHue } as React.CSSProperties)
              : undefined
          }
          onDragEnter={(e) => {
            if (!canDrop || !dragsFiles(e)) return;
            e.preventDefault();
            dropDepth.current += 1;
            setDropping(true);
          }}
          onDragOver={(e) => {
            if (!canDrop || !dragsFiles(e)) return;
            e.preventDefault();
            e.dataTransfer.dropEffect = "copy";
          }}
          onDragLeave={() => {
            // The depth, not the state: a leave can come before the enter's render.
            if (!dropDepth.current) return;
            dropDepth.current -= 1;
            if (!dropDepth.current) setDropping(false);
          }}
          onDrop={(e) => {
            dropDepth.current = 0;
            setDropping(false);
            if (!canDrop || !dragsFiles(e)) return;
            e.preventDefault();
            const files: File[] = [];
            const folders: File[] = [];
            for (const item of Array.from(e.dataTransfer.items)) {
              const file = item.kind === "file" ? item.getAsFile() : null;
              if (file) (item.webkitGetAsEntry?.()?.isDirectory ? folders : files).push(file);
            }
            if (files.length) attachFiles(files);
            // A folder is not a file to read. An agent on this computer gets its path; it still asks
            // before it reads there.
            const pathOf = window.skynetDesktop?.pathForFile;
            // Only the desktop app knows the paths.
            if (folderFiles && folders.length && pathOf) {
              arrive(
                Promise.all(folders.map((folder) => pathOf(folder))).then((paths) => ({
                  folders: paths.filter((path) => path !== null),
                })),
              );
            }
          }}
        >
          {dropping && (
            <div
              aria-hidden
              className="pointer-events-none absolute inset-0 z-30 flex items-center justify-center rounded-soft border border-dashed border-primary-fill bg-background/85 text-sm font-medium text-foreground"
            >
              {msg("agent.composer.drop_files")}
            </div>
          )}
          {menu && (
            // The highlight block sits beside the listbox, so the listbox owns only its rows.
            <div
              data-state="open"
              // A click on the header, padding or scrollbar must not blur the textarea and close the menu.
              onMouseDown={(e) => e.preventDefault()}
              className={cn(
                "bui-menu absolute inset-x-0 bottom-full z-20 mb-2 origin-bottom",
                "isolate max-h-72 overflow-y-auto overscroll-contain border border-border/70 bg-popover p-1 shadow-[var(--shadow-float)]",
              )}
            >
              <SlidingHighlight />
              <div
                id={slashListId}
                role="listbox"
                aria-label={
                  menu.kind === "commands" ? msg("agent.slash.menu") : `/${menu.command.name}`
                }
                className="flex flex-col"
              >
                {/* The command list has no visible header; the listbox label names it for screen readers.
                The listbox label already names the argument header, so screen readers skip it. */}
                {menu.kind !== "commands" && (
                  <div
                    aria-hidden
                    className="flex items-baseline gap-2 px-2.5 pb-1 pt-1 text-xs text-muted-foreground"
                  >
                    <span className="font-mono text-foreground">
                      <bdi dir="ltr">/{menu.command.name}</bdi>
                    </span>
                    <span className="min-w-0 truncate">{menu.command.description}</span>
                  </div>
                )}
                {menu.kind === "commands"
                  ? menu.items.map((c, i) => {
                      const Icon = c.icon;
                      const row = (
                        <SlashRow
                          key={commandKey(c)}
                          id={`${slashListId}-${i}`}
                          active={i === slashRow}
                          onPick={() => pickSlash(i, true)}
                          onHover={() => moveSlash(i)}
                          icon={Icon ? <Icon className="size-4" /> : null}
                        >
                          {/* The name reads left to right inside a row that follows the page direction. */}
                          <span className="max-w-[60%] shrink-0 truncate text-start font-mono text-xs text-foreground">
                            <bdi dir="ltr">/{c.name}</bdi>
                          </span>
                          {c.cli && c.argHint ? (
                            <span className="max-w-[30%] shrink-0 truncate font-mono text-xs text-muted-foreground">
                              <bdi dir="ltr">{c.argHint}</bdi>
                            </span>
                          ) : null}
                          <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
                            <bdi dir="auto">{c.description}</bdi>
                          </span>
                          {c.options?.length && !c.picker ? (
                            <CaretRight
                              aria-hidden
                              className="size-3 shrink-0 text-muted-foreground rtl:-scale-x-100"
                            />
                          ) : null}
                        </SlashRow>
                      );
                      return c.cli && c.cli !== menu.items[i - 1]?.cli ? (
                        <React.Fragment key={commandKey(c)}>
                          <GroupHeading>
                            <bdi dir="auto">{c.cli}</bdi>
                          </GroupHeading>
                          {row}
                        </React.Fragment>
                      ) : (
                        row
                      );
                    })
                  : menu.items.map((o, i) => {
                      const current = menu.command.current === o.value;
                      return (
                        <SlashRow
                          key={o.value}
                          id={`${slashListId}-${i}`}
                          active={i === slashRow}
                          // A command with no current value (/fork) is not a choice list, so its rows are not "not checked".
                          checked={menu.command.current === undefined ? undefined : current}
                          onPick={() => pickSlash(i, true)}
                          onHover={() => moveSlash(i)}
                          icon={o.icon}
                        >
                          {/* One line keeps the rows slim; a typed filter also matches the value, unless the command is labels-only. */}
                          <span
                            className={cn(
                              "min-w-0 flex-1 truncate text-start text-foreground",
                              current && "font-medium",
                            )}
                          >
                            <bdi dir="auto">{o.label}</bdi>
                          </span>
                          <Check
                            aria-hidden
                            className={cn(
                              "size-3.5 shrink-0 text-primary",
                              !current && "invisible",
                            )}
                          />
                        </SlashRow>
                      );
                    })}
                {!menu.items.length && (
                  <p aria-hidden className="px-2.5 py-1.5 text-xs text-muted-foreground">
                    {msg("agent.slash.no_option_match")}
                  </p>
                )}
              </div>
            </div>
          )}
          {step && (
            <div
              data-state="open"
              onMouseDown={(e) => e.preventDefault()}
              className={cn(
                "bui-menu absolute inset-x-0 bottom-full z-20 mb-2 origin-bottom",
                "isolate max-w-xs border border-border/70 bg-popover p-1 shadow-[var(--shadow-float)]",
              )}
            >
              <div className="flex min-w-0 items-center gap-2 px-2.5 pb-1 pt-1 text-xs text-muted-foreground">
                {!step.edit && (
                  <button
                    type="button"
                    // Focus stays in the editor, where Escape does the same.
                    tabIndex={-1}
                    aria-label={msg("app.nav.back")}
                    onClick={() => setEffortStep(null)}
                    className="-ms-1 flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-soft hover:bg-muted hover:text-foreground any-pointer-coarse:size-11"
                  >
                    <CaretLeft aria-hidden className="size-3.5 rtl:-scale-x-100" />
                  </button>
                )}
                <span aria-hidden className="flex size-4 shrink-0 items-center justify-center">
                  {step.model.icon}
                </span>
                <bdi dir="ltr" className="min-w-0 truncate text-foreground">
                  {step.model.name}
                </bdi>
                <span className="shrink-0">{msg("agent.model_menu.effort_label")}</span>
              </div>
              <EffortSlider
                ref={effortTrackRef}
                efforts={step.model.efforts ?? []}
                value={stepLevel}
                onChange={setStepLevel}
                onCommit={pickEffort}
                hintFor={effortHint}
                defaultLevel={knownDefault(step.model)}
                showReset={false}
              />
            </div>
          )}
          {mention && (
            // The highlight block sits beside the listbox, so the listbox owns only its rows.
            <div
              data-state="open"
              onMouseDown={(e) => e.preventDefault()}
              className={cn(
                "bui-menu absolute inset-x-0 bottom-full z-20 mb-2 origin-bottom",
                "isolate max-h-72 overflow-y-auto overscroll-contain border border-border/70 bg-popover p-1 shadow-[var(--shadow-float)]",
              )}
            >
              <SlidingHighlight />
              <div
                id={mentionListId}
                role="listbox"
                aria-label={msg(mentionLabel)}
                className="flex flex-col"
              >
                {mentionItems.map((item, i) => {
                  const heading =
                    i === 0 || item.kind !== mentionItems[i - 1]!.kind ? (
                      <MentionHeading kind={item.kind} />
                    ) : null;
                  if (item.kind === "model") {
                    return (
                      <React.Fragment key={`model:${item.model.value}`}>
                        {heading}
                        <SlashRow
                          id={`${mentionListId}-${i}`}
                          active={i === mentionRow}
                          onPick={() => pickMention(i)}
                          onHover={() => moveMention(i)}
                          icon={item.model.icon}
                        >
                          <span className="flex min-w-0 flex-1 items-baseline gap-2">
                            <bdi dir="ltr" className="min-w-0 truncate text-foreground">
                              {item.model.name}
                            </bdi>
                            {item.model.source && (
                              <bdi className="shrink-0 text-xs text-muted-foreground">
                                {item.model.source}
                              </bdi>
                            )}
                          </span>
                          {Boolean(item.model.efforts?.length) && (
                            <CaretRight
                              aria-hidden
                              className="size-3 shrink-0 text-muted-foreground rtl:-scale-x-100"
                            />
                          )}
                        </SlashRow>
                      </React.Fragment>
                    );
                  }
                  if (item.kind === "skill") {
                    return (
                      <React.Fragment key={`skill:${item.skill.name}`}>
                        {heading}
                        <SlashRow
                          id={`${mentionListId}-${i}`}
                          active={i === mentionRow}
                          onPick={() => pickMention(i)}
                          onHover={() => moveMention(i)}
                          icon={<BookOpenText className="size-4" />}
                        >
                          <span className="flex min-w-0 flex-1 items-baseline gap-2">
                            <bdi dir="ltr" className="shrink-0 text-foreground">
                              {item.skill.name}
                            </bdi>
                            {item.skill.description && (
                              <span className="min-w-0 truncate text-xs text-muted-foreground">
                                {item.skill.description}
                              </span>
                            )}
                          </span>
                        </SlashRow>
                      </React.Fragment>
                    );
                  }
                  if (item.kind === "chat") {
                    return (
                      <React.Fragment key={`chat:${item.chat.id}`}>
                        {heading}
                        <SlashRow
                          id={`${mentionListId}-${i}`}
                          active={i === mentionRow}
                          onPick={() => pickMention(i)}
                          onHover={() => moveMention(i)}
                          icon={<ChatText className="size-4" />}
                        >
                          <span dir="auto" className="min-w-0 flex-1 truncate text-foreground">
                            {item.chat.title}
                          </span>
                        </SlashRow>
                      </React.Fragment>
                    );
                  }
                  const path = item.path;
                  const isFolder = path.endsWith("/");
                  const cut = path.replace(/\/$/, "").lastIndexOf("/") + 1;
                  return (
                    <React.Fragment key={`file:${path}`}>
                      {heading}
                      <SlashRow
                        id={`${mentionListId}-${i}`}
                        active={i === mentionRow}
                        onPick={() => pickMention(i)}
                        onHover={() => moveMention(i)}
                        icon={
                          isFolder ? (
                            <FolderOpen aria-hidden className="size-4" />
                          ) : (
                            <FileTypeIcon name={path} className="size-4" />
                          )
                        }
                      >
                        {/* A path reads left to right inside a row that follows the page direction. */}
                        <span className="flex min-w-0 flex-1 items-baseline gap-2">
                          <bdi dir="ltr" className="shrink-0 text-foreground">
                            {path.slice(cut)}
                          </bdi>
                          {cut > 0 && (
                            <bdi
                              dir="ltr"
                              className="min-w-0 truncate text-xs text-muted-foreground"
                            >
                              {path.slice(0, cut - 1)}
                            </bdi>
                          )}
                        </span>
                      </SlashRow>
                    </React.Fragment>
                  );
                })}
                {filesPending && <Skeleton aria-hidden className="mx-2.5 my-2 h-3.5 w-32" />}
                {!mentionItems.length && !filesPending && (
                  <p aria-hidden className="px-2.5 py-1.5 text-xs text-muted-foreground">
                    {msg(mentionNoMatch)}
                  </p>
                )}
              </div>
            </div>
          )}
          {/* A listbox owns only options, and a region that mounts with its text
            is often not read, so this one stays mounted outside the menu. */}
          <p role="status" className="sr-only">
            {menu && !menu.items.length
              ? msg("agent.slash.no_option_match")
              : mention && !mentionItems.length && !filesPending
                ? msg(mentionNoMatch)
                : ""}
          </p>
          {/* Focus stays in the editor, so the slider's level is read from here. */}
          <p role="status" className="sr-only">
            {step
              ? `${step.model.name}, ${msg("agent.model_menu.effort_label")}: ${msg(
                  "agent.model_menu.effort_slider_value",
                  {
                    level: stepLevel
                      ? effortLabel(stepLevel)
                      : msg("agent.model_menu.effort_default"),
                    index: Math.max(0, stepStops.indexOf(stepLevel)) + 1,
                    count: stepStops.length,
                  },
                )}`
              : ""}
          </p>
          {/* The voice strip mounts with its text, so its state is read from here. */}
          <p role="status" className="sr-only">
            {dictation.state.kind === "rec"
              ? msg("agent.composer.recording")
              : dictation.state.kind === "busy"
                ? msg("agent.composer.transcribing")
                : dictation.state.kind === "err"
                  ? dictation.state.message
                  : ""}
          </p>
          {/* A removed attachment closes its place. A send or another chat clears them at once. */}
          <RowPresence key={chatKey} gone={() => removing}>
            {chips && !inline && (
              <RemovableRow
                as="div"
                key="chips"
                className="flex flex-wrap gap-2 px-3 pt-3"
                // The host owns the chips, so a click that removes the last one is seen here.
                onClick={() => setRemoving(true)}
              >
                {chips}
              </RemovableRow>
            )}
            {(draft.files.length > 0 || Boolean(media?.items.length)) && !inline && (
              <RemovableRow as="div" key="files" className="flex px-3 pt-3">
                <TileRow>
                  <DraftAttachments
                    media={media?.items}
                    onRemoveMedia={
                      media?.onRemove &&
                      ((id) => {
                        setRemoving(true);
                        media.onRemove?.(id);
                      })
                    }
                    onReplaceMedia={media?.onReplace}
                    files={draft.files}
                    originals={originals}
                    onRemove={(i) => {
                      setRemoving(true);
                      setFiles(draft.files.filter((_, j) => j !== i));
                    }}
                  />
                </TileRow>
              </RemovableRow>
            )}
            {draft.pastes.length > 0 && !inline && (
              <RemovableRow as="div" key="pastes" className="flex px-3 pt-3">
                <RowList as="div" className="flex min-w-0 flex-1 flex-wrap gap-2">
                  {draft.pastes.map((paste, i) => (
                    <RemovableRow as="div" axis="x" key={rowKey(draft.pastes, i)} className="max-w-full">
                      <PastedTextCard
                        text={paste}
                        onRemove={() => {
                          setRemoving(true);
                          setPastes(draft.pastes.filter((_, j) => j !== i));
                        }}
                        onRestore={() => {
                          setPastes(
                            draft.pastes.filter((_, j) => j !== i),
                            draft.text ? `${draft.text.replace(/\s+$/, "")}\n\n${paste}` : paste,
                          );
                          refocus();
                        }}
                      />
                    </RemovableRow>
                  ))}
                </RowList>
              </RemovableRow>
            )}
          </RowPresence>
          {!inline && (
            <PastedSecrets
              key={`secrets-${secretsKey}`}
              secrets={secrets}
              onChange={changeSecrets}
              onStore={storeSecret}
              onInsert={(text) => {
                updateDraft(inTypedText((typed) => appendToDraft(typed, text)));
                if (shownChat.current.key === chatKey) refocus();
              }}
            />
          )}
          {!inline && media?.progress}
          {!dictating ? (
            // `contents` keeps the layout; the box only catches the pointer on skill and model tokens.
            <div
              data-agent-composer=""
              className="contents"
              onPointerOver={skillHover.onPointerOver}
              onPointerOut={skillHover.onPointerOut}
              onPointerDown={skillHover.onPointerDown}
              onKeyDown={skillHover.onKeyDown}
              onClick={(e) => {
                const at = (e.target as Element).closest<HTMLElement>("[data-skill-at^='model-']");
                const view = editorRef.current?.view;
                if (!at || !view || !view.state.selection.empty) return;
                const token = docModelTokens(view.state.doc)[
                  Number(at.dataset.skillAt!.slice("model-".length))
                ];
                // A second click on the tag closes its menu.
                if (step?.edit && step.from === token?.from) setEffortStep(null);
                else editTag(token);
              }}
            >
              <RichMarkdownEditor
                key={`${sourceDraft ? "source" : "rich"}:${chatKey ?? ""}`}
                source={sourceDraft}
                handleRef={editorRef}
                value={draft.text}
                tags={draftTags}
                parts={draftParts}
                kept={chatKey === undefined ? undefined : editorDocs?.get(chatKey)}
                onClose={(kept) => {
                  if (chatKey !== undefined) editorDocs?.set(chatKey, kept);
                }}
                onChange={(text, tags, parts) => {
                  setSlashDismissed(null);
                  onChange(joinPastes({ ...draft, text }), tags, parts);
                }}
                onSelectionChange={(view) => {
                  const next = cursorBlock(view);
                  const typed = mentionAt(next.text, next.offset);
                  setCursor(next);
                  setEffortStep((open) => (open && holdsStep(open, next) ? open : null));
                  setMentionDismissed((at) =>
                    typed && at === next.base + typed.start ? at : null,
                  );
                }}
                onPaste={inline || !attachments ? undefined : handlePaste}
                onKeyDown={handleKeyDown}
                onFocus={() => setFocused(true)}
                onBlur={() => {
                  setFocused(false);
                  setEffortStep(null);
                  // In a picker the draft is only the options' filter, so it
                  // must not stay behind as a message to send.
                  if (picking) {
                    setPicking(null);
                    onChange("");
                  }
                }}
                disabled={disabled || locked}
                placeholder={placeholder}
                paint={paint}
                attributes={{
                  "aria-describedby": suggestion ? suggestionHintId : undefined,
                  role: popup ? "combobox" : undefined,
                  "aria-autocomplete": popup ? "list" : undefined,
                  "aria-controls": popup ? listId : undefined,
                  "aria-expanded": popup ? "true" : undefined,
                  "aria-activedescendant": slashActiveId,
                }}
                wrapperClassName={inline ? "min-w-0 flex-1" : undefined}
                className={cn(
                  // The wheel must scroll a draft past the height cap, not the page (SKY-772).
                  // Codex's cap: the draft grows to a quarter of the window, in whole lines so the
                  // last line is never cut, plus the vertical padding.
                  "composer-scroll block w-full overflow-y-auto text-sm leading-[20px]",
                  "aria-disabled:cursor-not-allowed aria-disabled:opacity-50",
                  inline
                    ? "max-h-[calc(max(1lh,round(down,25dvh,1lh))_+_16px)] min-h-[44px] px-3 py-2 sm:min-h-9 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]"
                    : "max-h-[calc(max(1lh,round(down,25dvh,1lh))_+_22px)] min-h-[44px] px-4 py-[11px] sm:min-h-[42px] [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
                )}
              >
                {suggestion && (
                  <SuggestionGhost
                    key={suggestion}
                    text={suggestion}
                    hintId={suggestionHintId}
                    className={inline ? "px-3 py-2" : "px-4 py-[11px]"}
                  />
                )}
              </RichMarkdownEditor>
              {skillHover.card}
            </div>
          ) : dictation.state.kind === "err" ? (
            <div
              className={cn(
                "flex items-center gap-2 text-sm",
                inline
                  ? "h-[44px] min-w-0 flex-1 px-3 sm:h-9 [@media(hover:none)_and_(pointer:coarse)]:h-[44px]"
                  : "h-[44px] px-4 sm:h-[42px] [@media(hover:none)_and_(pointer:coarse)]:h-[44px]",
              )}
            >
              <span
                className="line-clamp-2 text-xs leading-snug text-destructive"
                title={dictation.state.message}
              >
                {dictation.state.message}
              </span>
            </div>
          ) : (
            <DictationDraft
              draft={value}
              live={dictation.live}
              placeholder={msg(
                recording ? "agent.composer.recording" : "agent.composer.transcribing",
              )}
              className={
                inline
                  ? "max-h-[calc(max(1lh,round(down,25dvh,1lh))_+_16px)] min-h-[44px] min-w-0 flex-1 px-3 py-2 sm:min-h-9 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]"
                  : "max-h-[calc(max(1lh,round(down,25dvh,1lh))_+_22px)] min-h-[44px] px-4 py-[11px] sm:min-h-[42px] [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]"
              }
            />
          )}

          <div
            className={cn(
              "flex min-w-0 items-center gap-1.5",
              inline ? "shrink-0" : "px-2 pb-2 pt-0.5",
            )}
          >
            {!inline && attachments && (
              <>
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  className="hidden"
                  onChange={(e) => {
                    const picked = Array.from(e.target.files ?? []);
                    e.target.value = "";
                    attachFiles(picked);
                  }}
                />
                {React.Children.toArray(addMenuItems).length > 0 ? (
                  <DropdownMenu>
                    <TooltipButton tooltip={msg("agent.composer.add")} side="top">
                      <DropdownMenuTrigger asChild>
                        <Button
                          type="button"
                          size={null}
                          variant="ghost"
                          disabled={disabled || locked}
                          className={cn(
                            COMPOSER_ACTION,
                            "text-muted-foreground hover:text-foreground",
                          )}
                          aria-label={msg("agent.composer.add")}
                        >
                          <Plus className="size-5" />
                        </Button>
                      </DropdownMenuTrigger>
                    </TooltipButton>
                    <DropdownMenuContent side="top" align="start">
                      <DropdownMenuItem onSelect={() => fileInputRef.current?.click()}>
                        <FileIcon
                          className="size-4 shrink-0 text-muted-foreground"
                          aria-hidden="true"
                        />
                        {msg("agent.composer.attach")}
                      </DropdownMenuItem>
                      {addMenuItems}
                    </DropdownMenuContent>
                  </DropdownMenu>
                ) : (
                  <TooltipButton tooltip={msg("agent.composer.attach")} side="top">
                    <Button
                      type="button"
                      size={null}
                      variant="ghost"
                      onClick={() => fileInputRef.current?.click()}
                      disabled={disabled || locked}
                      className={cn(COMPOSER_ACTION, "text-muted-foreground hover:text-foreground")}
                      aria-label={msg("agent.composer.attach")}
                    >
                      <Plus className="size-5" />
                    </Button>
                  </TooltipButton>
                )}
              </>
            )}
            {stash && stash.entries.length > 0 && !dictating && (
              <DraftStashMenu
                entries={stash.entries}
                open={stashOpen}
                onOpenChange={setStashOpen}
                onRestore={restoreStashed}
                onRemove={stash.remove}
                disabled={disabled || locked}
                className={cn(COMPOSER_ACTION, "text-muted-foreground hover:text-foreground")}
              />
            )}
            {(recording || dictation.state.kind === "busy" || dictation.downloading) && (
              <div
                className={cn("flex min-w-0 items-center gap-2", inline ? "w-36" : "flex-1 px-2")}
              >
                {/* A short wait shows the wave alone, which fills the place. */}
                {!recording && dictation.wait && (
                  <Spinner now className="size-3.5 shrink-0 text-muted-foreground" />
                )}
                {dictation.downloading ? (
                  <WaitProgress
                    wait={dictation.downloading}
                    label={msg("agent.composer.offline_downloading")}
                  />
                ) : dictation.wait ? (
                  <WaitProgress wait={dictation.wait} label={msg("agent.composer.transcribing")} />
                ) : (
                  <DictationWave
                    stream={dictation.stream}
                    processing={!recording}
                    className={cn(
                      "min-w-8 flex-1 transition-colors duration-300 motion-reduce:transition-none",
                      recording ? "text-foreground" : "text-muted-foreground",
                    )}
                  />
                )}
              </div>
            )}
            <div className="relative ms-auto flex min-w-0 items-center justify-end gap-1.5">
              {showMic && dictation.available && !recording && (
                <TooltipButton tooltip={msg("agent.composer.record")} side="top">
                  <Button
                    ref={micRef}
                    type="button"
                    size={null}
                    variant="ghost"
                    onClick={(e) => {
                      keyboardStart.current = e.detail === 0;
                      // A send that never found its words must not fire after a later take.
                      dropTakeSend();
                      takeUpdate.current = updateDraft;
                      takeHold.current = onHold;
                      takeRecording.current = onRecording;
                      void dictation.start();
                    }}
                    disabled={
                      disabled || locked || dictation.starting || dictation.state.kind === "busy"
                    }
                    className={cn(COMPOSER_ACTION, "text-muted-foreground hover:text-foreground")}
                    aria-label={msg("agent.composer.record")}
                  >
                    <Microphone className="size-5" />
                  </Button>
                </TooltipButton>
              )}
              {/* Send and Stop trade places in one slot with the shared icon swap: the leaving one keeps its place while it fades. */}
              <AnimatePresence mode="popLayout" initial={false} custom={showSend}>
                {stop && (
                  <motion.div
                    key="stop"
                    // The next turn can start before the exit ends, so Stop needs an explicit target, as Send does.
                    animate={{ opacity: 1 }}
                    transition={reduceMotion ? { duration: 0 } : SWAP_TRANSITION}
                    className="flex shrink-0"
                    variants={{
                      // Stop fades out only where Send takes its place; else the mic moves there at once.
                      exit: (swaps: boolean) =>
                        swaps && !reduceMotion
                          ? { ...SWAP_OUT, pointerEvents: "none", transition: SWAP_TRANSITION }
                          : { opacity: 0, transition: { duration: 0 } },
                    }}
                    exit="exit"
                  >
                    <TooltipButton tooltip={stop.label} side="top">
                      <Button
                        type="button"
                        size={null}
                        variant="ghost"
                        onClick={stop.onClick}
                        ref={(el) => {
                          if (!el || !recording || !keyboardStart.current) return;
                          keyboardStart.current = false;
                          el.focus();
                        }}
                        className={cn(
                          COMPOSER_ACTION,
                          // Stop wears the ink fill where the Claude app uses gray, so it reads as Skynet's own (Gilad, 2026-12-22).
                          "bg-ink-fill text-on-ink-fill animate-in fade-in-0 zoom-in-50 blur-in-[2px] [--tw-animation-duration:120ms] motion-reduce:animate-none hover:bg-ink-fill-hover hover:text-on-ink-fill",
                        )}
                        aria-label={stop.label}
                      >
                        <Square weight="fill" className="size-5" aria-hidden="true" />
                      </Button>
                    </TooltipButton>
                  </motion.div>
                )}
                {/* While an agent chat answers, a draft keeps Send: Send queues or steers as Settings says, Escape stops. */}
                {/* Send appears only once there is something to send: it slides in and moves the mic left. */}
                {/* During a take Send sits at the inline end of Stop, as in the Claude app. */}
                {(!stop || sendsTake) && (
                  <motion.div
                    key="send"
                    // An explicit target: a cut exit would else return to the opacity it read at the start.
                    animate={{ opacity: showSend ? 1 : 0 }}
                    transition={{ duration: reduceMotion ? 0 : 0.2, ease: [0.22, 1, 0.36, 1] }}
                    exit={
                      reduceMotion
                        ? undefined
                        : { ...SWAP_OUT, pointerEvents: "none", transition: SWAP_TRANSITION }
                    }
                    inert={!showSend}
                    className={cn(
                      "flex shrink-0 justify-end transition-[width,margin] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none",
                      showSend
                        ? "w-7 [@media(hover:none)_and_(pointer:coarse)]:w-[44px]"
                        : "-ms-1.5 w-0 overflow-hidden",
                    )}
                  >
                    <TooltipButton
                      side="top"
                      tooltip={
                        !streaming && sendBlocked
                          ? sendBlocked
                          : streaming && midTurn
                            ? midTurnLabel
                            : sendAriaLabel
                      }
                    >
                      <Button
                        type="submit"
                        size={null}
                        autoTooltip={false}
                        // A blocked Send stays hoverable and focusable, so its tooltip can say why.
                        className={cn(
                          COMPOSER_ACTION,
                          "transition-[box-shadow,scale] duration-200 motion-reduce:transition-none",
                          !showSend && "scale-75",
                          "bg-composer-send text-white hover:bg-composer-send-hover disabled:bg-transparent disabled:text-foreground/40 disabled:opacity-100 aria-disabled:cursor-not-allowed aria-disabled:opacity-50",
                        )}
                        aria-disabled={(!streaming && !!sendBlocked) || undefined}
                        disabled={disabled || (dictating ? !sendsTake : !canSend)}
                        aria-label={streaming && midTurn ? midTurnLabel : sendAriaLabel}
                      >
                        <ArrowUp className="size-5" aria-hidden="true" />
                      </Button>
                    </TooltipButton>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>
        </div>
      </ComposerLoader>
      {hasBar && (
        <div className="mt-1 flex min-w-0 items-center gap-1 px-1">
          {barStart}
          <div className="ms-auto flex min-w-0 items-center justify-end gap-1">{barEnd}</div>
        </div>
      )}
    </form>
  );
}
