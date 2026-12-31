/**
 * The widgets that agents write for the home screen of a phone. T3 keeps the widgets. It does not know who
 * asked for one, so this file keeps each request until the widget shows it, or the agent ends without it.
 */
import { closeSync, mkdirSync, openSync, readFileSync, renameSync, writeSync } from "node:fs";
import { dirname } from "node:path";
import type { Context } from "./context.ts";
import { WS_METHODS, id, type RpcStreamValue, type T3ThreadShell } from "./t3.ts";
import {
  LocalChatError,
  type HomeWidget,
  type HomeWidgetAction,
  type HomeWidgetElement,
  type HomeWidgetFailure,
  type HomeWidgetRequest,
  type HomeWidgetsApi,
  type HomeWidgetsState,
  type TurnsApi,
} from "./types.ts";

type T3Widget = RpcStreamValue<typeof WS_METHODS.homeWidgetsSubscribe>["widgets"][number];

interface Job extends HomeWidgetRequest {
  readonly id: string;
  readonly askedAt: string;
  /** The last run of the chat when the user asked. A later run is the one that does the work. */
  readonly run: string | null;
  readonly failure: HomeWidgetFailure | null;
}

/** The request is stored before its chat exists. A chat that is still not there after this was deleted. */
const CHAT_COMES_MS = 120_000;
const WORKING: ReadonlySet<string> = new Set(["preparing", "starting", "running", "waiting", "queued"]);

function toAction(action: Extract<T3Widget["elements"][number], { type: "button" }>["action"]): HomeWidgetAction {
  return action.type === "runTask" ? { type: "task", taskId: action.scheduledTaskId } : action;
}

function toElement(element: T3Widget["elements"][number]): HomeWidgetElement {
  switch (element.type) {
    case "button":
      return { type: "button", label: element.label, action: toAction(element.action), ...(element.tone ? { tone: element.tone } : {}) };
    case "row":
      return { type: "row", items: element.items.map((item) => toElement(item) as Extract<HomeWidgetElement, { type: "text" | "gauge" | "button" }>) };
    case "list":
      return { type: "list", items: element.items, ...(element.toggleable ? { toggleable: true } : {}) };
    case "counter":
      return { type: "counter", label: element.label, value: element.value, ...(element.step ? { step: element.step } : {}), ...(element.tone ? { tone: element.tone } : {}) };
    default:
      return element;
  }
}

function readJobs(file: string | undefined): Job[] {
  if (!file) return [];
  try {
    return JSON.parse(readFileSync(file, "utf8")) as Job[];
  } catch {
    // No file yet, or a damaged one. The widgets themselves are in T3, so only the open requests are lost.
    return [];
  }
}

export function createHomeWidgets({ connection, shell }: Context, turns: TurnsApi, file?: string): HomeWidgetsApi {
  let jobs = readJobs(file);
  const listeners = new Set<() => void>();
  // A tap also gives the widget a new time. That is not the work that a request waits for.
  const editing = new Map<string, number>();
  const editedAt = new Map<string, string>();

  function save(next: Job[]): void {
    jobs = next;
    if (!file) return;
    mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
    const temporary = `${file}.${process.pid}`;
    const handle = openSync(temporary, "w", 0o600);
    try {
      writeSync(handle, JSON.stringify(jobs));
    } finally {
      closeSync(handle);
    }
    renameSync(temporary, file);
  }

  const threadOf = (chatId: string): T3ThreadShell | undefined => {
    try {
      return shell.thread(chatId);
    } catch {
      return undefined;
    }
  };

  /** Undefined: the job is over, because its widget is there or because nothing can end it. */
  function check(job: Job, widgets: ReadonlyArray<T3Widget>): Job | undefined {
    if (job.widgetId && editing.has(job.widgetId)) return job;
    const written = widgets.some(
      (widget) => (!job.widgetId || widget.id === job.widgetId) && widget.threadId === job.chatId && widget.updatedAt !== editedAt.get(widget.id) && Date.parse(widget.updatedAt) > Date.parse(job.askedAt),
    );
    if (written || (job.widgetId && !widgets.some((widget) => widget.id === job.widgetId))) return undefined;
    const thread = threadOf(job.chatId);
    if (!thread) return Date.now() - Date.parse(job.askedAt) < CHAT_COMES_MS ? job : undefined;
    const run = thread.latestRunId ?? null;
    if (run === job.run || thread.activeRunId !== null || WORKING.has(thread.status)) return job;
    const failure = thread.status === "failed" ? "agent_failed" : thread.status === "interrupted" || thread.status === "cancelled" ? "stopped" : "not_written";
    return job.failure === failure ? job : { ...job, failure };
  }

  function toState(widgets: ReadonlyArray<T3Widget>): HomeWidgetsState {
    return {
      widgets: widgets.map((widget): HomeWidget => {
        const job = jobs.find(({ widgetId }) => widgetId === widget.id);
        const chat = widget.threadId && threadOf(widget.threadId);
        return {
          id: widget.id,
          title: widget.title,
          elements: widget.elements.map(toElement),
          chat: chat ? { id: chat.id, title: chat.title } : null,
          refreshedAt: widget.updatedAt,
          busy: job && !job.failure && job.kind !== "new" ? job.kind : null,
          failure: job?.failure ?? null,
        };
      }),
      inWork: jobs.filter(({ kind }) => kind === "new").map(({ id: jobId, request, chatId, failure }) => ({ id: jobId, request, chatId, failure })),
    };
  }

  function track(request: HomeWidgetRequest): string {
    const job: Job = { ...request, id: crypto.randomUUID(), askedAt: new Date().toISOString(), run: threadOf(request.chatId)?.latestRunId ?? null, failure: null };
    // One request for each widget: the last one counts.
    save([job, ...jobs.filter(({ widgetId }) => !request.widgetId || widgetId !== request.widgetId)]);
    for (const listener of [...listeners]) listener();
    return job.id;
  }

  function dismiss(jobId: string): void {
    save(jobs.filter((job) => job.id !== jobId));
    for (const listener of [...listeners]) listener();
  }

  return {
    async track(request) {
      if ((request.kind === "new") !== (request.widgetId === undefined)) {
        throw new LocalChatError("invalid", "A new widget has no id, and each other request has one.");
      }
      await shell.ready();
      return track(request);
    },

    async refresh(widgetId, chatId, text) {
      await shell.ready();
      shell.thread(chatId);
      const jobId = track({ kind: "refreshing", widgetId, chatId, request: text });
      try {
        await turns.send(chatId, { messageId: crypto.randomUUID(), text });
      } catch (error) {
        dismiss(jobId);
        throw error;
      }
    },

    async ask(chatId, text) {
      await shell.ready();
      shell.thread(chatId);
      await turns.send(chatId, { messageId: crypto.randomUUID(), text });
    },

    async edit(widgetId, edit) {
      const { type, ...tap } = edit;
      editing.set(widgetId, (editing.get(widgetId) ?? 0) + 1);
      try {
        const { applied, updatedAt } = await connection.call(WS_METHODS.homeWidgetsApplyEdits, {
          id: id<never>(widgetId),
          items: type === "item" ? [tap as Omit<typeof edit & { type: "item" }, "type">] : [],
          counters: type === "counter" ? [tap as Omit<typeof edit & { type: "counter" }, "type">] : [],
        });
        if (updatedAt) editedAt.set(widgetId, updatedAt);
        return applied > 0;
      } finally {
        const left = editing.get(widgetId)! - 1;
        if (left > 0) editing.set(widgetId, left);
        else editing.delete(widgetId);
        for (const listener of [...listeners]) listener();
      }
    },

    async dismiss(jobId) {
      dismiss(jobId);
    },

    async remove(widgetId) {
      await connection.call(WS_METHODS.homeWidgetsDelete, { id: id<never>(widgetId) });
    },

    watch(onChange, onError) {
      let widgets: ReadonlyArray<T3Widget> | undefined;
      let last: string | undefined;
      let ready = false;
      const tell = () => {
        // A chat that is not in the list yet looks like a deleted one.
        if (!widgets || !ready) return;
        const known = widgets;
        const next = jobs.map((job) => check(job, known));
        if (next.some((job, index) => job !== jobs[index])) save(next.filter((job) => job !== undefined));
        const state = toState(known);
        const text = JSON.stringify(state);
        if (text === last) return;
        last = text;
        onChange(state);
      };
      listeners.add(tell);
      const stopShell = shell.onChange(tell, onError);
      const stopWidgets = connection.subscribe(
        WS_METHODS.homeWidgetsSubscribe,
        () => ({}),
        (event) => {
          widgets = event.widgets;
          tell();
        },
        onError,
      );
      void shell.ready().then(
        () => {
          ready = true;
          if (listeners.has(tell)) tell();
        },
        () => {},
      );
      return () => {
        listeners.delete(tell);
        stopShell();
        stopWidgets();
      };
    },
  };
}
