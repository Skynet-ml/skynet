/** Scheduled tasks and webhooks: prompts that T3 sends at a time, on an interval, or when a web request comes. */
import type { Context } from "./context.ts";
import { fromModelSelection, newCommandId, requirePermissionMode, toModelSelection } from "./ids.ts";
import { projectFor } from "./project.ts";
import {
  id,
  reportedScheduledRunStatus,
  scheduledTaskEffectiveSendMode,
  scheduledTaskThreadMode,
  type T3ScheduledTask,
  type T3ScheduledTaskUpsert,
  type T3WebhookDelivery,
  WS_METHODS,
} from "./t3.ts";
import {
  LocalChatError,
  type ScheduledTaskInfo,
  type ScheduleRuleInfo,
  type ScheduleRuleInput,
  type SchedulesApi,
  type WebhookDeliveryInfo,
  type WebhookDeliveryOutcome,
} from "./types.ts";

const EVERY_DAY = [0, 1, 2, 3, 4, 5, 6];

/** T3 may add an outcome, so an unknown one shows as "other". */
const OUTCOMES: ReadonlySet<string> = new Set<WebhookDeliveryOutcome>([
  "accepted",
  "dispatch_failed",
  "duplicate",
  "coalesced",
  "rejected_signature",
  "disabled",
  "rate_limited",
  "expired",
  "filtered",
]);

function toRule(schedule: T3ScheduledTask["schedule"]): ScheduleRuleInfo {
  switch (schedule.type) {
    case "interval":
      return { type: "interval", everyMs: schedule.everyMs };
    case "fixed_time":
      return { type: "fixed_time", time: schedule.timeOfDay, weekdays: schedule.weekdays?.length ? [...schedule.weekdays] : EVERY_DAY };
    case "once":
      return { type: "once", at: schedule.runAt };
    case "webhook":
      return {
        type: "webhook",
        // Only these three: a saved secret never leaves the engine.
        signature: schedule.signature && { header: schedule.signature.header, encoding: schedule.signature.encoding, prefix: schedule.signature.prefix },
        maxAgeMinutes: schedule.maxDeliveryAgeMinutes ?? null,
        dedupe: schedule.dedupe ?? {},
        filters: schedule.filters ?? [],
      };
  }
}

function fromRule(rule: ScheduleRuleInput): T3ScheduledTaskUpsert["schedule"] {
  switch (rule.type) {
    case "interval":
      return { type: "interval", everyMs: rule.everyMs };
    case "fixed_time":
      return { type: "fixed_time", timeOfDay: rule.time, weekdays: [...rule.weekdays] };
    case "once":
      return { type: "once", runAt: rule.at };
    case "webhook":
      return {
        type: "webhook",
        signature: rule.signature,
        maxDeliveryAgeMinutes: rule.maxAgeMinutes,
        ...(rule.dedupe ? { dedupe: rule.dedupe } : {}),
        ...(rule.filters ? { filters: rule.filters as never } : {}),
      };
  }
}

function toDelivery(delivery: Omit<T3WebhookDelivery, "query" | "headers" | "body" | "bodyTruncated" | "renderedPrompt">): WebhookDeliveryInfo {
  return {
    id: delivery.id,
    receivedAt: delivery.receivedAt,
    method: delivery.method,
    outcome: OUTCOMES.has(delivery.outcome) ? (delivery.outcome as WebhookDeliveryOutcome) : "other",
    signatureVerified: delivery.signatureVerified === true,
    waits: delivery.pendingWindow === true,
    missingFields: delivery.missingFields,
    error: delivery.error,
  };
}

export function createSchedules(context: Context): SchedulesApi {
  const { connection, shell } = context;

  const toInfo = (task: T3ScheduledTask): ScheduledTaskInfo => ({
    id: task.id,
    title: task.title,
    prompt: task.prompt,
    enabled: task.enabled,
    folder: shell.folderPath(task.projectId),
    chatId: task.threadId,
    destination: scheduledTaskThreadMode(task),
    sendMode: scheduledTaskEffectiveSendMode(task),
    workspace: task.workspaceStrategy,
    model: fromModelSelection(task.modelSelection),
    permissionMode: task.runtimeMode,
    interactionMode: task.interactionMode,
    gateScript: task.gateScript ?? null,
    rule: toRule(task.schedule),
    nextRunAt: task.nextRunAt,
    lastRunAt: task.lastRunAt,
    lastRunStatus: reportedScheduledRunStatus(task),
    lastRunError: task.lastRunError,
    createdInChatId: task.createdFrom?.threadId ?? null,
    webhook: task.webhook ? { url: task.webhook.url ?? new URL(task.webhook.path, connection.http.baseUrl).href, public: task.webhook.url !== null, hasSecret: task.webhook.hasSecret } : null,
    blocked: task.blockedByPolicy !== undefined,
  });

  return {
    watch(onChange, onError) {
      let open = true;
      let last = 0;
      const stop = connection.subscribe(
        WS_METHODS.scheduledTasksSubscribe,
        () => ({}),
        ({ tasks, timeZone }) => {
          const turn = ++last;
          // The folder of a task is known only after the first list of projects.
          shell.ready().then(
            () => open && turn === last && onChange({ tasks: tasks.map(toInfo), timeZone: timeZone ?? null }),
            (error) => open && turn === last && onError(error),
          );
        },
        onError,
      );
      return () => {
        open = false;
        stop();
      };
    },

    async save(input) {
      const { rule } = input;
      const runtimeMode = requirePermissionMode(input.permissionMode);
      if (input.destination === "new_thread" && input.chatId !== null) {
        throw new LocalChatError("invalid", "A task with a new chat for each run has no chat.");
      }
      if (rule.type === "webhook" && rule.signature && !input.id && !rule.signature.secret) {
        throw new LocalChatError("invalid", "A signature check needs a secret.");
      }
      const projectId = await projectFor(context, input.folder);
      if (input.chatId !== null) shell.thread(input.chatId);
      const { task } = await connection.call(WS_METHODS.scheduledTasksUpsert, {
        ...(input.id ? { id: id<never>(input.id), requireExisting: true } : { createdBy: "user", creationSource: "web" }),
        commandId: newCommandId(),
        title: input.title,
        prompt: input.prompt,
        enabled: input.enabled,
        schedule: fromRule(rule),
        projectId: id(projectId),
        // A run can bind a chat while the form is open. Only a new chat for each run clears it.
        ...(input.chatId !== null ? { threadId: id<never>(input.chatId) } : input.id && input.destination === "new_thread" ? { unbindThread: true } : {}),
        threadMode: input.destination,
        sendMode: input.destination === "continue" ? input.sendMode : "queue",
        workspaceStrategy: input.workspace as T3ScheduledTaskUpsert["workspaceStrategy"],
        modelSelection: toModelSelection(input.model),
        runtimeMode,
        interactionMode: input.interactionMode,
        gateScript: input.gateScript,
      });
      return toInfo(task);
    },

    async setEnabled(taskId, enabled) {
      await connection.call(WS_METHODS.scheduledTasksSetEnabled, { id: id<never>(taskId), enabled });
    },

    async runNow(taskId) {
      await connection.call(WS_METHODS.scheduledTasksRunNow, { id: id<never>(taskId) });
    },

    async remove(taskId) {
      await connection.call(WS_METHODS.scheduledTasksDelete, { id: id<never>(taskId) });
    },

    async rotateWebhook(taskId) {
      await shell.ready();
      return toInfo((await connection.call(WS_METHODS.scheduledTasksRotateWebhookToken, { id: id<never>(taskId) })).task);
    },

    async deliveries(taskId) {
      const { deliveries } = await connection.call(WS_METHODS.scheduledTasksListWebhookDeliveries, { id: id<never>(taskId), acceptAnyOutcome: true });
      return deliveries.map(toDelivery);
    },

    async delivery(taskId, deliveryId) {
      const { delivery } = await connection.call(WS_METHODS.scheduledTasksGetWebhookDelivery, { id: id<never>(taskId), deliveryId: id<never>(deliveryId), acceptAnyOutcome: true });
      return {
        ...toDelivery(delivery),
        query: delivery.query,
        headers: delivery.headers,
        body: delivery.body,
        bodyTruncated: delivery.bodyTruncated,
        prompt: delivery.renderedPrompt,
      };
    },
  };
}
