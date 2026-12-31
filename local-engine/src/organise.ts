/** What the user does to organise the chat list: done, snooze, group and tags, with T3's settings for them. */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { DateTime, DEFAULT_SNOOZE_PRESETS, id, WS_METHODS, type T3ThreadShell } from "./t3.ts";
import { type ChatListSettings, LocalChatError, type OrganiseApi, type SnoozeChoice } from "./types.ts";

const MAX_GROUP_NAME = 80;
const MAX_TAG = 64;

/** The week starts on Sunday in Skynet. T3's own list, which is on Monday, comes only from its default. */
const OUR_CHOICES: readonly SnoozeChoice[] = [
  ...DEFAULT_SNOOZE_PRESETS.slice(0, -1),
  { kind: "at", day: "sunday", time: "09:00" },
];

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

function line(value: string, max: number, what: string): string {
  const text = value.trim();
  if (!text || text.length > max || /\p{Cc}/u.test(text)) {
    throw new LocalChatError("invalid", `${what} is one line of 1 to ${max} characters.`);
  }
  return text;
}

export function createOrganise({ connection, shell }: Context): OrganiseApi {
  const readSettings = () => connection.call(WS_METHODS.serverGetSettings, {});
  const toSettings = (settings: Awaited<ReturnType<typeof readSettings>>): ChatListSettings => ({
    doneAfterDays: settings.sidebarAutoSettleAfterDays,
    doneOnMerge: settings.sidebarAutoSettleOnMerge,
    keepWithPullRequest: settings.sidebarAutoSettleKeepPullRequests,
    snoozeAtLimit: settings.snoozeLimitedThreads,
    snoozeChoices: same(settings.snoozePresets, DEFAULT_SNOOZE_PRESETS) ? OUR_CHOICES : settings.snoozePresets,
    hideTagged: settings.hideTaggedThreads,
    hiddenTags: settings.hiddenThreadTags.map((tag) => tag.trim()).filter(Boolean),
  });

  async function requireChat(chatId: string): Promise<T3ThreadShell> {
    await shell.ready();
    return shell.thread(chatId);
  }

  const shows = (chatId: string, test: (thread: T3ThreadShell) => boolean) =>
    shell.until(() => (test(shell.thread(chatId)) ? true : undefined));

  return {
    async setDone(chatId, done) {
      const isDone = (thread: T3ThreadShell) => thread.settledOverride === "settled";
      if (isDone(await requireChat(chatId)) === done) return;
      const target = { commandId: newCommandId(), threadId: id<never>(chatId) };
      await connection.command(done ? { type: "thread.settle", ...target } : { type: "thread.unsettle", ...target, reason: "user" });
      await shows(chatId, (thread) => isDone(thread) === done);
    },

    async setAutoDone(chatId, on) {
      const isOn = (thread: T3ThreadShell) => (thread.autoSettleDisabledAt ?? null) === null;
      if (isOn(await requireChat(chatId)) === on) return;
      await connection.command({ type: "thread.auto-settle.set", commandId: newCommandId(), threadId: id<never>(chatId), enabled: on });
      await shows(chatId, (thread) => isOn(thread) === on);
    },

    async snooze(chatId, until) {
      const thread = await requireChat(chatId);
      const target = { commandId: newCommandId(), threadId: id<never>(chatId) };
      if (until === undefined) {
        if ((thread.snoozedUntil ?? null) === null) return;
        await connection.command({ type: "thread.unsnooze", ...target, reason: "user" });
        await shows(chatId, ({ snoozedUntil }) => (snoozedUntil ?? null) === null);
        return;
      }
      const at = Date.parse(until);
      if (!(at > Date.now())) throw new LocalChatError("invalid", "The wake time is not in the future.");
      await connection.command({ type: "thread.snooze", ...target, snoozedUntil: new Date(at).toISOString() as never });
      await shows(chatId, ({ snoozedUntil }) => !!snoozedUntil && DateTime.toEpochMillis(snoozedUntil) === at);
    },

    async setGroup(chatId, name) {
      const thread = await requireChat(chatId);
      const wanted = name === undefined ? null : line(name, MAX_GROUP_NAME, "A group name");
      if ((thread.group?.name ?? null) === wanted) return;
      // T3 refuses each group change while its own "Thread groups" switch is off, also one that leaves a group.
      if (!(await readSettings()).threadGroupsEnabled) {
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { threadGroupsEnabled: true } });
      }
      // T3 knows a group by its id. The list knows it by its name, so a name that exists keeps its id.
      const known = [...shell.threads()].find(({ group }) => group?.name === wanted)?.group;
      const group = wanted === null ? null : (known ?? { id: crypto.randomUUID(), name: wanted });
      await connection.command({ type: "thread.group.set", commandId: newCommandId(), threadId: id(chatId), group: group as never });
      await shows(chatId, (now) => (now.group?.name ?? null) === wanted);
    },

    async setTag(chatId, name, tagged) {
      const thread = await requireChat(chatId);
      const tag = line(name, MAX_TAG, "A tag");
      const has = ({ tags }: T3ThreadShell) => (tags ?? []).includes(tag);
      if (has(thread) === tagged) return;
      await connection.command({ type: "thread.tag.set", commandId: newCommandId(), threadId: id(chatId), tag: id(tag), tagged });
      await shows(chatId, (now) => has(now) === tagged);
    },

    settings: async () => toSettings(await readSettings()),

    async changeSettings({ doneAfterDays, doneOnMerge, keepWithPullRequest, snoozeAtLimit, snoozeChoices, hideTagged, hiddenTags }) {
      if (doneAfterDays !== undefined && doneAfterDays !== null && !(Number.isInteger(doneAfterDays) && doneAfterDays >= 1 && doneAfterDays <= 90)) {
        throw new LocalChatError("invalid", "doneAfterDays is null or 1 to 90.");
      }
      // The user's own list can equal T3's default. In another order it stays the user's list; the menu sorts it.
      const presets = snoozeChoices && same(snoozeChoices, DEFAULT_SNOOZE_PRESETS) ? [...snoozeChoices].reverse() : snoozeChoices;
      const patch = {
        ...(doneAfterDays !== undefined ? { sidebarAutoSettleAfterDays: doneAfterDays } : {}),
        ...(doneOnMerge !== undefined ? { sidebarAutoSettleOnMerge: doneOnMerge } : {}),
        ...(keepWithPullRequest !== undefined ? { sidebarAutoSettleKeepPullRequests: keepWithPullRequest } : {}),
        ...(snoozeAtLimit !== undefined ? { snoozeLimitedThreads: snoozeAtLimit } : {}),
        ...(presets !== undefined ? { snoozePresets: presets } : {}),
        ...(hideTagged !== undefined ? { hideTaggedThreads: hideTagged } : {}),
        ...(hiddenTags !== undefined ? { hiddenThreadTags: [...new Set(hiddenTags.map((tag) => line(tag, MAX_TAG, "A tag")))] } : {}),
      };
      return toSettings(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },
  };
}
