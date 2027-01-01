"use client";

import { useRouter } from "next/navigation";
import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, startEngineTurn } from "@/features/local-engine";
import type { LinkedComputer, LinkedStartOptions, ModelChoice, PermissionMode } from "@/features/local-engine/types";
import { MovedChatDialog } from "@/features/machine-handoff/moved-chat";
import { useSettingsActions } from "@/features/settings";
import { msg } from "@/shared/lib/messages";
import { chatHref } from "@/shared/ui/agent/file-mentions";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";
import { BusyLabel } from "@/shared/ui/spinner";
import { isLost, linkedProblemText } from "../linked-chats";
import { accessLabel } from "../text";
import { HERE, type Balancing } from "../weights";

const MODES = ["approval-required", "auto-accept-edits", "auto", "full-access"] as const satisfies readonly PermissionMode[];

interface Started {
  id: string;
  name: string;
}
/** The chat belongs on this computer. The app itself starts a chat here. */
interface Here {
  id: null;
  name: string;
  here: { folder: string; model: ModelChoice };
}
/** One press of the button. It stays while its answer is unknown, so a repeat makes no second chat. */
interface Attempt {
  input: string;
  chatId: string;
  messageId: string;
  here?: Here;
}

/** Says that a chat started here after the user closed the form, with a button that opens it. */
function toastStartedHere(name: string, open: () => void) {
  toast.success(({ closeToast }) => (
    <span className="flex w-full items-center gap-3">
      <span className="min-w-0 flex-1">{msg("computer_links.start.started", { name })}</span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="any-pointer-coarse:min-h-11"
        onClick={() => {
          open();
          closeToast();
        }}
      >
        {msg("chat_schedule.open_chat")}
      </Button>
    </span>
  ));
}

/** The least busy computer. No computer has this id. */
const AUTO = "auto";
const TITLE_LENGTH = 80;

function Picker({
  label,
  value,
  onChange,
  disabled,
  items,
}: {
  label: string;
  value: string;
  onChange: (key: string) => void;
  disabled: boolean;
  items: ReadonlyArray<{ key: string; name: string }>;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <Select value={value} onValueChange={onChange} disabled={disabled}>
        <SelectTrigger aria-label={label} className="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {items.map(({ key, name }) => (
            <SelectItem key={key} value={key}>
              <span dir="auto">{name}</span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

interface FormProps {
  balancing: Balancing;
  linked: readonly LinkedComputer[];
  /** The chat runs on a linked computer. */
  onStarted: (chat: Started) => void;
  /** The chat runs on this computer. */
  onStartedHere: (chatId: string) => void;
}

function StartForm({ options, balancing, linked, onStarted, onStartedHere }: FormProps & { options: LinkedStartOptions }) {
  const [projectKey, setProject] = React.useState<string | null>(null);
  const [modelKey, setModel] = React.useState<string | null>(null);
  const [computerKey, setComputer] = React.useState<string | null>(null);
  const [mode, setMode] = React.useState<PermissionMode>("approval-required");
  const [text, setText] = React.useState("");
  const [starting, setStarting] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const attempt = React.useRef<Attempt | null>(null);
  // The user can close the form while the chat starts. Then nothing opens over what they do now.
  const closed = React.useRef(false);
  React.useEffect(() => {
    closed.current = false;
    return () => {
      closed.current = true;
    };
  }, []);
  const project = options.projects.find(({ key }) => key === projectKey) ?? options.projects[0];
  const models = options.models.filter(({ computers }) => computers.some((each) => project?.computers.includes(each)));
  const model = models.find(({ key }) => key === modelKey) ?? models[0];
  const computers = [
    ...(balancing.enabled ? [{ key: AUTO, name: msg("computer_links.start.auto") }] : []),
    ...[
      { key: HERE, name: msg("computer_links.weight.here") },
      ...linked.map(({ environmentId, name }) => ({ key: environmentId, name })),
    ].filter(({ key }) => project?.computers.includes(key) && model?.computers.includes(key)),
  ];
  const computer = computers.find(({ key }) => key === computerKey) ?? computers[0];
  const missing = options.missing.length > 0 && (
    <p className="text-xs text-pretty text-muted-foreground">
      {msg("computer_links.start.missing", { names: options.missing.join(", ") })}
    </p>
  );
  if (!project || !model || !computer)
    return (
      <>
        <p className="text-sm text-pretty text-muted-foreground">
          {msg(project ? "computer_links.start.no_model" : "computer_links.start.no_project")}
        </p>
        {missing}
      </>
    );
  const start = async () => {
    setStarting(true);
    setProblem(null);
    const input = {
      project: project.key,
      model: model.key,
      text,
      permissionMode: mode,
      ...(computer.key === AUTO ? { weights: balancing.weights } : { computer: computer.key }),
    };
    const key = JSON.stringify(input);
    if (attempt.current?.input !== key)
      attempt.current = { input: key, chatId: crypto.randomUUID(), messageId: crypto.randomUUID() };
    const now = attempt.current;
    try {
      if (!now.here) {
        const started = await engineCall<Started | Here>("computerLinks", "start", { ...input, chatId: now.chatId });
        if (started.id !== null) {
          if (closed.current) toast.success(msg("computer_links.start.started", { name: started.name }));
          else onStarted(started);
          return;
        }
        now.here = started;
      }
      await startEngineTurn({
        chatId: now.chatId,
        messageId: now.messageId,
        text,
        model: now.here.here.model,
        permissionMode: mode,
        folder: now.here.here.folder,
        title: text.trim().split("\n")[0]!.slice(0, TITLE_LENGTH),
      });
      if (closed.current) toastStartedHere(now.here.name, () => onStartedHere(now.chatId));
      else onStartedHere(now.chatId);
    } catch (error) {
      const words = now.here ? msg("computer_links.start.here_failed") : linkedProblemText(error);
      if (closed.current) toast.error(words);
      setProblem(words);
      if (!isLost(error)) attempt.current = null;
      setStarting(false);
    }
  };
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Textarea
        dir="auto"
        rows={4}
        value={text}
        disabled={starting}
        onChange={(event) => setText(event.target.value)}
        aria-label={msg("computer_links.start.message")}
        placeholder={msg("computer_links.start.message")}
      />
      <Picker
        label={msg("computer_links.start.project")}
        value={project.key}
        onChange={setProject}
        disabled={starting}
        items={options.projects}
      />
      <Picker
        label={msg("computer_links.start.model")}
        value={model.key}
        onChange={setModel}
        disabled={starting}
        items={models.map(({ key, name, accountName }) => ({ key, name: `${name} · ${accountName}` }))}
      />
      <Picker
        label={msg("computer_links.start.computer")}
        value={computer.key}
        onChange={setComputer}
        disabled={starting}
        items={computers}
      />
      <Picker
        label={msg("computer_links.start.mode")}
        value={mode}
        onChange={(next) => setMode(next as PermissionMode)}
        disabled={starting}
        items={MODES.map((key) => ({ key, name: accessLabel(key) }))}
      />
      {missing}
      {problem && <InlineErrorRow message={problem} />}
      <div className="flex justify-end">
        <Button size="sm" disabled={starting || !text.trim()} onClick={() => void start()}>
          <BusyLabel busy={starting} name="linked-chat-start">
            {msg("computer_links.start.confirm")}
          </BusyLabel>
        </Button>
      </div>
    </div>
  );
}

function StartBody(props: FormProps) {
  const [options, setOptions] = React.useState<LinkedStartOptions | null>(null);
  const [problem, setProblem] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  React.useEffect(() => {
    let current = true;
    setProblem(null);
    engineCall<LinkedStartOptions>("computerLinks", "startOptions").then(
      (next) => current && setOptions(next),
      (error: unknown) => current && setProblem(linkedProblemText(error)),
    );
    return () => {
      current = false;
    };
  }, [attempt]);
  if (problem)
    return (
      <InlineErrorRow
        message={problem}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={() => setAttempt((count) => count + 1)} />}
      />
    );
  if (!options)
    return (
      <div role="status" aria-label={msg("computer_links.start.loading")} className="flex flex-col gap-3 py-2">
        <Bone className="h-16 w-full" />
        <Bone className="h-9 w-full" />
        <Bone className="h-9 w-full" />
      </div>
    );
  return <StartForm options={options} {...props} />;
}

/** Starts a chat on the computer that the user picks, or on the least busy one, and then shows it. */
export function LinkedStartDialog({ balancing, linked }: Pick<FormProps, "balancing" | "linked">) {
  const router = useRouter();
  const { setOpen: setSettingsOpen } = useSettingsActions();
  const [open, setOpen] = React.useState(false);
  const [started, setStarted] = React.useState<Started | null>(null);
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => setOpen(true)}>
        {msg("computer_links.start.button")}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
          <DialogTitleRow
            title={msg("computer_links.start.title")}
            description={msg("computer_links.start.description")}
          />
          <StartBody
            balancing={balancing}
            linked={linked}
            onStartedHere={(chatId) => {
              setOpen(false);
              setSettingsOpen(false);
              router.push(chatHref(chatId));
            }}
            onStarted={(chat) => {
              setOpen(false);
              setStarted(chat);
            }}
          />
        </DialogContent>
      </Dialog>
      {started && (
        <MovedChatDialog
          key={started.id}
          chatId={started.id}
          machine={started.name}
          open
          onOpenChange={(next) => !next && setStarted(null)}
        />
      )}
    </>
  );
}
