import type { OrganisedChat, SnoozePreset } from "@/features/organise-chats";
import hebrew from "./organise-chats-sample.he.json";

interface Sample {
  chats: OrganisedChat[];
  groups: string[];
  tags: string[];
  snoozeTimes: Partial<Record<SnoozePreset, string>>;
}

const HOUR_MS = 3_600_000;

/** An ISO time at a full hour, some days after `now`. */
function at(now: number, days: number, hour: number): string {
  const date = new Date(now);
  date.setDate(date.getDate() + days);
  date.setHours(hour, 0, 0, 0);
  return date.toISOString();
}

/** Invented chats in English or Hebrew. */
export function organiseChatsSample(he: boolean, now: number): Sample {
  const t = (en: keyof typeof hebrew) => (he ? hebrew[en] : en);
  const release = t("Release 2.4");
  const billing = t("Billing bugs");
  const urgent = t("urgent");
  const review = t("review");
  const evening = at(now, 0, 18);
  const nextWeek = at(now, 7 - ((new Date(now).getDay() + 6) % 7), 9);
  const chat = (
    id: string,
    title: string,
    project: string,
    { pinned = false, ...more }: Partial<OrganisedChat> & { pinned?: boolean } = {},
  ): OrganisedChat => {
    // Each chat is a little older than the one before it.
    const date = new Date(now - Number(id) ** 2 * HOUR_MS).toISOString();
    // The order of creation differs, so the two date sorts give two lists.
    const created = new Date(now - (200 + ((Number(id) * 5) % 13)) * HOUR_MS).toISOString();
    return {
      chat: {
        id,
        title,
        pinned,
        archivedAt: null,
        createdAt: created,
        updatedAt: date,
        preview: "",
        workspace: { provider: "local", repository: null, path: `/projects/${project}` },
      },
      waiting: false,
      busy: false,
      unread: false,
      wakesAt: null,
      done: false,
      group: null,
      tags: [],
      ...more,
    };
  };
  return {
    groups: [release, billing],
    tags: [urgent, review, t("idea")],
    snoozeTimes: {
      "3h": new Date(now + 3 * HOUR_MS).toISOString(),
      ...(Date.parse(evening) > now && { evening }),
      tomorrow: at(now, 1, 9),
      week: nextWeek,
    },
    chats: [
      chat("1", t("Plan the week"), "notes", { pinned: true }),
      chat("2", t("Write the release notes"), "web-shop", {
        group: release,
        waiting: true,
        tags: [review],
      }),
      chat("3", t("Move the build to Node 24"), "web-shop", {
        group: release,
        busy: true,
      }),
      chat("4", t("Check the upgrade on old accounts"), "web-shop", {
        group: release,
      }),
      chat("5", t("Invoice shows the wrong tax"), "billing", {
        group: billing,
        unread: true,
        tags: [urgent],
      }),
      chat("6", t("Refund twice after a retry"), "billing", {
        group: billing,
        busy: true,
      }),
      chat("7", t("Faster search on the home page"), "web-shop"),
      chat("8", t("Clean up the test data"), "scripts"),
      chat("9", t("Ask again about the font license"), "web-shop", {
        wakesAt: at(now, 1, 9),
      }),
      chat("10", t("Remove the old API"), "billing", {
        wakesAt: nextWeek,
      }),
      chat("11", t("Dark mode for the emails"), "web-shop", { done: true }),
      chat("12", t("Fix the login redirect"), "web-shop", { done: true }),
      chat("13", t("Rename the settings page"), "notes", { done: true }),
    ],
  };
}
