/** What the user does to organise the chat list: done, snooze, group and tags, with T3's settings for them. */
import type { Context } from "./context.ts";
import { newCommandId, orderKeyOf } from "./ids.ts";
import { activeOrderKeyAt, DateTime, DEFAULT_SNOOZE_PRESETS, id, planPinnedReorder, WS_METHODS, type T3ThreadShell } from "./t3.ts";
import { type ChatListSettings, type ChatOrderKeys, LocalChatError, type OrganiseApi, type SnoozeChoice } from "./types.ts";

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

/** The order of now, with each moved chat after the neighbour that it has in the list of the window that moved it. */
function withMoved(now: readonly string[], listed: readonly string[], moved: ReadonlySet<string>): string[] {
  const order = now.filter((chatId) => !moved.has(chatId));
  listed.forEach((chatId, index) => {
    if (!moved.has(chatId)) return;
    const neighbour = listed[index - 1];
    order.splice(neighbour === undefined ? 0 : order.indexOf(neighbour) + 1, 0, chatId);
  });
  return order;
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

  async function arrange(chatIds: readonly string[], adopt: boolean, movedIds?: readonly string[]): Promise<ChatOrderKeys> {
    await shell.ready();
    let rewritten = false;
    for (const pinned of [true, false]) {
      const stored = (thread: T3ThreadShell) => (pinned ? thread.pinOrderKey : thread.activeOrderKey) ?? null;
      const rows = new Map(
        [...shell.threads()].filter((thread) => orderKeyOf(thread) !== null && !!thread.pinnedAt === pinned).map((thread) => [thread.id as string, thread]),
      );
      if (adopt && [...rows.values()].some((thread) => stored(thread) !== null)) continue;
      const place = (chatId: string) => orderKeyOf(rows.get(chatId)!)!;
      // A chat that is done, archived or deleted since the user saw the list has no place in it.
      const listed = [...new Set(chatIds)].filter((chatId) => rows.has(chatId));
      // As T3's own list: two devices can give the same key, and then the id decides.
      const now = [...listed].sort((a, b) => (place(a) < place(b) ? -1 : place(a) > place(b) ? 1 : a.localeCompare(b)));
      const wanted = movedIds ? withMoved(now, listed, new Set(movedIds)) : listed;
      const first = wanted.findIndex((chatId, index) => chatId !== now[index]);
      if (first < 0) continue;
      const without = (list: readonly string[], chatId: string) => list.filter((other) => other !== chatId);
      // Between two neighbours, each of them can be the moved chat. The user's own one gets the new key, as in T3.
      const moved = [...(movedIds ?? []), wanted[first]!, now[first]!].find((chatId) => same(without(wanted, chatId), without(now, chatId)));
      const keysById = new Map([...rows].map(([chatId, thread]) => [chatId, pinned ? stored(thread) : place(chatId)]));
      // More than one chat moved: without their old keys, T3's plan gives each of them a new one.
      if (!moved) for (const chatId of wanted) keysById.delete(chatId);
      const plan = planPinnedReorder({
        orderedIds: wanted,
        keysById,
        movedId: moved ?? wanted[0]!,
        // As T3's web app: between two equal keys, only the chats on one side get new keys.
        writableIds: new Set(wanted),
        ...(pinned ? {} : { topKey: activeOrderKeyAt(Date.now()) }),
      });
      rewritten ||= plan.some((change) => change.id !== moved);
      for (const { id: chatId, orderKey } of plan) {
        await connection.command({ type: pinned ? "thread.pin.reorder" : "thread.active.reorder", commandId: newCommandId(), threadId: id(chatId), orderKey });
        await shows(chatId, (thread) => stored(thread) === orderKey);
      }
    }
    const listed = new Set(chatIds);
    const keys = [...shell.threads()].flatMap((thread) => {
      const key = listed.has(thread.id) ? orderKeyOf(thread) : null;
      return key === null ? [] : [[thread.id as string, key] as const];
    });
    return { keys: Object.fromEntries(keys), rewritten };
  }

  /** One change of the order after the other: each one reads the keys that the last one wrote. */
  let ordering: Promise<unknown> = Promise.resolve();
  function inTurn(chatIds: readonly string[], adopt: boolean, movedIds?: readonly string[]): Promise<ChatOrderKeys> {
    const next = ordering.then(() => arrange(chatIds, adopt, movedIds));
    ordering = next.catch(() => {});
    return next;
  }

  return {
    setOrder: (chatIds, movedIds) => inTurn(chatIds, false, movedIds),
    adoptOrder: (chatIds) => inTurn(chatIds, true),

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
