"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  getLocalSkillsSync,
  getLocalSkillVersionFiles,
  previewLocalSkillsSync,
  restoreLocalSkillCopy,
  updateLocalSkillsSync,
  type LocalSkillsSync,
  type LocalSkillVersion,
  type SkillsSyncServer,
  type SkillsSyncTarget,
} from "@/shared/lib/api";
import { useEngineInLinux } from "@/features/computer-links/wsl-bridge";
import { useCachedResource } from "@/shared/hooks/use-cached-resource";
import { useWait } from "@/shared/hooks/use-wait";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ArrowCounterClockwise, BookOpenText } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SettingsHeading, SettingsRow } from "@/shared/ui/settings-row";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { addServersToAccount, compareWithAccount } from "../lib/plugin-server-sync";

const POLL_MS = 3000;
const LIST = "flex flex-col divide-y divide-border/50 rounded-lg border border-border/50";
const ITEM = "flex items-center justify-between gap-3 px-3 py-2 text-xs";

type Preview = Awaited<ReturnType<typeof previewLocalSkillsSync>>;
type RunningSync = Extract<LocalSkillsSync, { on: true }>;

/** What the dialog shows, so the user agrees to exactly this. */
interface Asked {
  /** The switch that asks, or null for new versions of what is on already. */
  target: SkillsSyncTarget | null;
  preview: Preview;
  servers: SkillsSyncServer[];
  taken: string[];
}

/** Keep the direction of a name apart from the sentence around it. */
const isolated = (name: string) => `\u2068${name}\u2069`;

const nameList = (names: string[]) =>
  new Intl.ListFormat(getActiveIntlLocale(), { style: "long", type: "conjunction" }).format(
    names.map(isolated),
  );

/** Say why a skill did not sync, or where it is off. */
export function skipText(reason: string, skill: string): string {
  const name = isolated(skill);
  switch (reason) {
    case "link":
      return formatMsg("settings.skills.sync.skip_link", { name });
    case "too_large":
      return formatMsg("settings.skills.sync.skip_too_large", { name });
    case "full":
      return formatMsg("settings.skills.sync.skip_full", { name });
    case "unreadable":
      return formatMsg("settings.skills.sync.skip_unreadable", { name });
    case "off":
      return formatMsg("settings.skills.sync.skip_off", { name });
    case "taken":
      return formatMsg("settings.skills.sync.skip_taken", { name });
    case "removed":
      return formatMsg("settings.skills.sync.skip_removed", { name });
    case "web_off":
      return formatMsg("settings.skills.sync.web_off", { name });
    default:
      return formatMsg("settings.skills.sync.skip_refused", { name });
  }
}

/** Say when the last sync ended, or that one runs now. */
function stateText(sync: RunningSync): string {
  if (sync.syncing) return msg("settings.skills.sync.running");
  if (!sync.synced_at) return msg("settings.skills.sync.never");
  return formatMsg("settings.skills.sync.last", { time: formatRelativeTime(sync.synced_at) });
}

/** Say why the last sync stopped. */
function errorText(error: "offline" | "failed" | "folder"): string {
  if (error === "offline") return msg("settings.skills.sync.offline");
  if (error === "folder") return msg("settings.skills.sync.folder");
  return msg("settings.skills.sync.failed");
}

/** Say who wrote a version. */
function sourceText(source: string): string {
  if (source === "mac") return msg("settings.skills.sync.source_mac");
  if (source === "this_mac") return msg("settings.skills.sync.source_this_mac");
  if (source === "api_token") return msg("settings.skills.sync.source_api_token");
  return msg("settings.skills.sync.source_unknown");
}

/** Say what a version is for this Mac. */
function versionText({ name: skill, digest, replaces }: LocalSkillVersion): string {
  const name = isolated(skill);
  if (replaces === null) return formatMsg("settings.skills.sync.review_blocked", { name });
  if (replaces === "") return formatMsg("settings.skills.sync.review_new", { name });
  if (replaces === digest) return formatMsg("settings.skills.sync.review_same", { name });
  return formatMsg("settings.skills.sync.review_changed", { name });
}

const CHANGES = {
  added: "replay.files.added",
  changed: "replay.files.modified",
  removed: "replay.files.removed",
} as const;

/**
 * A version that needs an approval: what it is, who wrote it, and its files against this Mac.
 * Another device wrote the names and the texts, so they show only as plain text.
 * The parent gives it a new `key` for another version or another state of this Mac.
 */
function VersionReview({
  version,
  busy,
  onAdd,
}: {
  version: LocalSkillVersion;
  busy: boolean;
  onAdd: () => void;
}) {
  const { id, name, digest, source, replaces } = version;
  const key = `local:skills-sync:${versionKey(version)}`;
  const { data, failed, loading, reload } = useCachedResource(
    key,
    timedRead(key, () => getLocalSkillVersionFiles(id, digest)),
  );
  // The folder changed between the two reads, so these files are not the difference that the row names.
  const moved = data !== undefined && data.replaces !== replaces;
  const files = moved ? undefined : data?.files;
  const reading = !files && !failed && (!moved || loading);
  const wait = useFirstLoadWait(key, reading, failed || moved, "skills-sync-version-files");
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-1.5">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-0.5 break-words">
          <span dir="auto">{versionText(version)}</span>
          <span className="text-muted-foreground">{sourceText(source)}</span>
          {replaces !== digest && <span>{msg("settings.skills.sync.review_risk")}</span>}
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="shrink-0"
          // No approval of files that the user cannot see.
          disabled={busy || !files || replaces === null}
          onClick={onAdd}
          aria-label={formatMsg("settings.skills.sync.add_aria", { name })}
        >
          {msg("settings.skills.sync.add")}
        </Button>
      </div>
      {(failed || (moved && !loading)) && (
        <InlineErrorRow
          message={msg("settings.skills.sync.review_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      )}
      {reading && !wait && (
        <SkeletonStatus>
          <div className="flex flex-col gap-1">
            <Bone className="my-0.5 h-3 w-3/5" />
            <Bone className="my-0.5 h-3 w-2/5" />
          </div>
        </SkeletonStatus>
      )}
      <WaitProgress wait={wait} label={msg("share.loading")} />
      {files && files.length > 0 && (
        <ul className="flex flex-col gap-1">
          {files.map(({ path, change, text, cut, runs }) => {
            const line = (
              <>
                {msg(CHANGES[change])}{" "}
                <bdi dir="ltr" className="break-all font-mono">
                  {path}
                </bdi>
              </>
            );
            // The user agrees to a program that nobody can read here, so this shows without a click.
            const hidden = text === null && (runs || cut);
            return (
              <li key={path}>
                {change === "removed" || hidden ? (
                  line
                ) : (
                  <details>
                    <summary className="cursor-pointer">{line}</summary>
                    {text === null ? (
                      <p className="text-muted-foreground">{msg("agent.tool.file.binary")}</p>
                    ) : (
                      <pre
                        dir="auto"
                        className="max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/40 p-2 font-mono [unicode-bidi:plaintext]"
                      >
                        {text}
                      </pre>
                    )}
                  </details>
                )}
                {hidden && (
                  <p>
                    {runs
                      ? msg("settings.skills.sync.file_runs")
                      : msg("settings.skills.sync.file_hidden")}
                  </p>
                )}
                {cut && !hidden && <p>{msg("settings.skills.sync.file_cut")}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Name one version against one state of this Mac. */
const versionKey = ({ id, digest, replaces }: LocalSkillVersion) => `${id}:${digest}:${replaces}`;

/** The title and the first text of the dialog: a plugin sends other things than a skill. */
function askedText({ target, preview }: Asked): { title: string; description: string } {
  if (target?.kind === "all")
    return {
      title: msg("settings.skills.sync.confirm_title"),
      description: msg("settings.skills.sync.confirm_body"),
    };
  if (target?.kind === "skill")
    return {
      title: formatMsg("settings.skills.sync.one_off", { name: isolated(target.name) }),
      description: msg("settings.skills.sync.confirm_body"),
    };
  const plugin = target?.kind === "plugin" && preview.plugins[0];
  return {
    title: plugin
      ? formatMsg("settings.skills.sync.one_off", { name: isolated(plugin.name) })
      : msg("settings.plugins.sync.label"),
    description: msg("settings.plugins.sync.description"),
  };
}

/** The list the user agrees to before anything leaves this Mac. */
function AskedList({ preview, servers, taken }: Asked) {
  const { send } = preview;
  const plugins = preview.plugins
    .map((plugin) => ({
      ...plugin,
      // Two plugins can bring one server; it goes once, under the first one.
      servers: servers.filter(
        ({ url }) =>
          preview.plugins.find(({ servers }) => servers.some((held) => held.url === url))?.id ===
          plugin.id,
      ),
    }))
    .filter((plugin) => plugin.send.length + plugin.servers.length > 0);
  const skipped = [
    ...preview.skipped,
    ...preview.plugins.flatMap((plugin) => plugin.skipped),
    ...taken.map((name) => ({ name, reason: "taken" })),
  ];
  return (
    <>
      {send.length + plugins.length === 0 && (
        <p className="text-sm text-muted-foreground">{msg("settings.skills.sync.none")}</p>
      )}
      {send.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-sm">{msg("settings.skills.sync.list")}</p>
          <ul className={`${LIST} max-h-60 overflow-y-auto`}>
            {send.map(({ name, secret }) => (
              <li key={name} className="flex flex-col px-3 py-2">
                <span dir="auto" className="break-words text-sm">
                  {name}
                </span>
                {secret && (
                  <span className="text-xs text-muted-foreground">
                    {msg("settings.skills.sync.secret")}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {plugins.length > 0 && (
        <div className="flex flex-col gap-2">
          <p className="text-sm">{msg("settings.plugins.sync.list")}</p>
          <ul className={`${LIST} max-h-60 overflow-y-auto`}>
            {plugins.map((plugin) => {
              const safe = plugin.send.filter(({ secret }) => !secret);
              return (
                <li
                  key={plugin.id}
                  className="flex flex-col gap-0.5 px-3 py-2 text-xs text-muted-foreground"
                >
                  <span dir="auto" className="break-words text-sm text-foreground">
                    {plugin.name}
                  </span>
                  {safe.length > 0 && (
                    <span className="break-words">
                      {msg("settings.tab.skills")}: {nameList(safe.map(({ name }) => name))}
                    </span>
                  )}
                  {plugin.send
                    .filter(({ secret }) => secret)
                    .map(({ name }) => (
                      <span key={name} className="break-words">
                        <bdi>{name}</bdi>: {msg("settings.skills.sync.secret")}
                      </span>
                    ))}
                  {plugin.servers.map(({ name, url }) => (
                    <span key={url} className="break-words">
                      {msg("connectors.mcp.heading")}: <bdi>{name}</bdi>{" "}
                      <bdi dir="ltr" className="break-all">
                        {new URL(url).host}
                      </bdi>
                    </span>
                  ))}
                </li>
              );
            })}
          </ul>
        </div>
      )}
      {skipped.length > 0 && (
        <ul className="flex max-h-40 flex-col gap-1 overflow-y-auto text-xs text-muted-foreground">
          {skipped.map(({ name, reason }, index) => (
            <li key={`${index}-${name}`} dir="auto" className="break-words">
              {skipText(reason, name)}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/**
 * The skills sync and its actions, for the switch for all and for the button of each skill and plugin.
 * Call it once on a screen and render `dialog` once: nothing leaves this Mac before the user confirms the list in it.
 */
export function useSkillsSync() {
  const read = useCachedResource("local:skills-sync", getLocalSkillsSync);
  const { failed, loading, reload, set, stale } = read;
  const inLinux = useEngineInLinux();
  // The sync works with the skills of Windows, so it waits while the chats and these pages use those of Linux.
  const data = inLinux === false ? read.data : undefined;
  const sync = data?.on ? data : null;
  const on = sync !== null;
  // One action at a time, so an older answer cannot replace a newer one.
  const [busy, setBusy] = React.useState(false);
  // The dialog keeps its last content while it closes.
  const [asked, setAsked] = React.useState<Asked | null>(null);
  const [asking, setAsking] = React.useState(false);
  // What `ask` reads now. It asks the account over the network, so it can take a while.
  const [comparing, setComparing] = React.useState<{ target: SkillsSyncTarget | null } | null>(
    null,
  );
  const [compareFailed, setCompareFailed] = React.useState(false);
  // One skill takes less time than all of them, so each kind learns apart. It stays after the
  // read, because the wait learns when `comparing` is null again.
  const [compared, setCompared] = React.useState<string>("review");
  const wait = useWait({
    key: `skills-sync-compare:${compared}`,
    active: !!comparing,
    failed: compareFailed,
  });

  React.useEffect(() => {
    if (!on || busy) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [on, busy, reload]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    try {
      await action();
    } catch (err) {
      if (!stale()) toast.error(userErrorMessage(err));
      // Another window can be the cause, for example when it turned the sync off.
      reload();
    } finally {
      setBusy(false);
    }
  };
  const change = (action: () => Promise<LocalSkillsSync>) => run(async () => set(await action()));
  /** Show what goes when `target` goes on, or without it the new versions that wait. */
  const ask = (target: SkillsSyncTarget | null) =>
    run(async () => {
      setCompared(target?.kind ?? "review");
      setComparing({ target });
      let failure = true;
      try {
        const preview = await previewLocalSkillsSync(target ?? undefined);
        const found = preview.plugins.flatMap(({ servers }) => servers);
        setAsked({ target, preview, ...(await compareWithAccount(found)) });
        setAsking(true);
        failure = false;
      } finally {
        setCompareFailed(failure);
        setComparing(null);
      }
    });
  const confirm = ({ target, preview, servers }: Asked) =>
    run(async () => {
      const approved = preview.plugins.flatMap(({ send }) =>
        send
          .filter(({ secret }) => !secret)
          .map(({ name, digest }) => ({ name, digest, side: "mac" as const })),
      );
      // Without a target and a version, the same call would switch everything on.
      if (target || approved.length > 0)
        set(await updateLocalSkillsSync(true, approved, target ?? undefined));
      setAsking(false);
      // The servers must not go to the account of another user who took over the page.
      if (!stale()) await addServersToAccount(servers);
    });

  const dialog = (
    <ConfirmDialog
      open={asking}
      onOpenChange={setAsking}
      title=""
      {...(asked && askedText(asked))}
      confirmLabel={
        asked && !asked.target ? msg("agent.approval.approve") : msg("settings.skills.sync.turn_on")
      }
      cancelLabel={msg("settings.security.macs.cancel")}
      onConfirm={() => asked && void confirm(asked)}
      pending={busy}
    >
      {asked && <AskedList {...asked} />}
    </ConfirmDialog>
  );

  return {
    /** The chats run in Linux, so nothing of the sync shows. */
    paused: inLinux === true,
    data,
    sync,
    failed,
    loading,
    reload,
    busy,
    /** How long the read before the question takes so far. */
    wait,
    /** Whether that read runs for this switch or button. */
    isComparing: (kind: SkillsSyncTarget["kind"], name?: string) =>
      comparing?.target?.kind === kind &&
      ("name" in comparing.target ? comparing.target.name : undefined) === name,
    change,
    /** Take one waiting version, on this Mac or in the account. */
    approve: (approval: { name: string; digest: string; side: "mac" | "web" }) =>
      void change(() => updateLocalSkillsSync(true, [approval])),
    /** Switch on after the user agreed to the list, or off at once. */
    toggle: (target: SkillsSyncTarget, next: boolean) =>
      void (next
        ? ask(target)
        : change(() =>
            // Without a target, everything goes off.
            updateLocalSkillsSync(false, [], target.kind === "all" ? undefined : target),
          )),
    review: () => void ask(null),
    dialog,
  };
}

export type SkillsSyncControl = ReturnType<typeof useSkillsSync>;

/** How the sync goes, and the plugins that wait for the user. `unsent` are the plugins with a server to add. */
export function SyncStatus({
  sync,
  unsent = [],
  busy,
  onReview,
  onSend,
}: {
  sync: RunningSync;
  unsent?: string[];
  busy: boolean;
  onReview: () => void;
  onSend: (approval: { name: string; digest: string; side: "mac" }) => void;
}) {
  const rows = sync.waiting.flatMap((row) =>
    row.side === "mac" && row.plugin ? [{ ...row, plugin: row.plugin }] : [],
  );
  // One line stands for all of them, not one line for each skill. A possible key needs its own answer.
  const ids = new Set([
    ...rows.filter(({ secret }) => !secret).map(({ plugin }) => plugin),
    ...unsent,
  ]);
  const waiting = [...ids].map((id) => sync.plugins[id]?.name ?? id);
  const secrets = rows.filter(({ secret }) => secret);
  return (
    <>
      <p role="status" className="text-xs text-muted-foreground">
        {stateText(sync)}
      </p>
      {sync.error && <InlineErrorRow message={errorText(sync.error)} />}
      {waiting.length + secrets.length > 0 && (
        <ul className={LIST}>
          {waiting.length > 0 && (
            <li className={ITEM}>
              <span className="min-w-0 break-words">
                {formatMsg("settings.plugins.sync.waiting", { names: nameList(waiting) })}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="shrink-0"
                disabled={busy}
                onClick={onReview}
              >
                {msg("settings.plugins.sync.review")}
              </Button>
            </li>
          )}
          {secrets.map(({ name, digest, side }) => (
            <SecretRow
              key={name}
              name={name}
              busy={busy}
              onSend={() => onSend({ name, digest, side })}
            />
          ))}
        </ul>
      )}
    </>
  );
}

/** A skill of this Mac that can hold a key, so the user sends it by name. */
function SecretRow({ name, busy, onSend }: { name: string; busy: boolean; onSend: () => void }) {
  return (
    <li className={ITEM}>
      <span dir="auto" className="min-w-0 break-words">
        {formatMsg("settings.skills.sync.waiting", { name: isolated(name) })}
      </span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="shrink-0"
        disabled={busy}
        onClick={onSend}
        aria-label={formatMsg("settings.skills.sync.send_aria", { name })}
      >
        {msg("settings.skills.sync.send")}
      </Button>
    </li>
  );
}

/**
 * Settings → Skills in the Mac app: the switch that keeps the user's own skills
 * the same on this Mac and in the web chat (SKY-1407), and the plugins with them.
 */
export function SkillsSync({ control }: { control: SkillsSyncControl }) {
  const {
    paused,
    data,
    sync,
    failed,
    loading,
    reload,
    busy,
    wait,
    isComparing,
    change,
    approve,
    toggle,
    review,
    dialog,
  } = control;
  // `SyncStatus` shows the plugins that wait.
  const waiting = sync?.waiting.filter((row) => row.side === "web" || !row.plugin);

  if (paused)
    return (
      <p role="note" className="text-sm text-muted-foreground">
        {msg("settings.skills.sync.paused_in_linux")}
      </p>
    );

  return (
    <section className="flex flex-col gap-2.5">
      <SettingsRow
        inline
        icon={BookOpenText}
        label={msg("settings.skills.sync.label")}
        description={msg("settings.skills.sync.description")}
      >
        {isComparing("all") && <Spinner name="skills-sync-compare-all" size="sm" idle={null} />}
        <Switch
          checked={!!sync?.choice.all}
          disabled={busy || !data}
          onCheckedChange={(next) => toggle({ kind: "all" }, next)}
          aria-label={msg("settings.skills.sync.label")}
        />
      </SettingsRow>
      <WaitProgress wait={wait} label={msg("settings.skills.sync.comparing")} />
      {failed && (
        <InlineErrorRow
          message={msg("settings.skills.sync.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={reload} loading={loading} />
          }
        />
      )}
      {sync && waiting && (
        <>
          <SyncStatus sync={sync} busy={busy} onReview={review} onSend={approve} />
          {waiting.length + sync.skipped.length > 0 && (
            <ul className={LIST}>
              {waiting.map((row) => {
                const { name, digest, side } = row;
                const send = () => approve({ name, digest, side });
                return row.side === "web" ? (
                  <li key={versionKey(row)} className={ITEM}>
                    <VersionReview version={row} busy={busy} onAdd={send} />
                  </li>
                ) : (
                  <SecretRow key={`mac-${name}`} name={name} busy={busy} onSend={send} />
                );
              })}
              {sync.skipped.map(({ name, reason, plugin }) => (
                <li key={`${plugin}-${reason}-${name}`} className={ITEM}>
                  <span dir="auto" className="min-w-0 break-words text-muted-foreground">
                    {skipText(reason, name)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {data && !data.on && data.copies_hidden && (
        <>
          <SettingsHeading icon={ArrowCounterClockwise}>
            {msg("settings.skills.sync.copies")}
          </SettingsHeading>
          <p className="text-muted-foreground">{msg("settings.skills.sync.copies_hidden")}</p>
        </>
      )}
      {data && data.copies.length > 0 && (
        <>
          <SettingsHeading icon={ArrowCounterClockwise}>
            {msg("settings.skills.sync.copies")}
          </SettingsHeading>
          <ul className={LIST}>
            {data.copies.map((copy) => {
              const { id, name, side } = copy;
              const time = formatRelativeTime(copy.kept_at);
              const kept =
                side === "web"
                  ? formatMsg("settings.skills.sync.copy_web", { time })
                  : formatMsg("settings.skills.sync.copy_mac", { time });
              return copy.trusted ? (
                <li key={id} className={ITEM}>
                  <span className="flex min-w-0 flex-col">
                    <span dir="auto" className="truncate text-sm">
                      {name}
                    </span>
                    <span className="text-muted-foreground">{kept}</span>
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="shrink-0"
                    disabled={busy}
                    onClick={() => void change(() => restoreLocalSkillCopy(id))}
                    aria-label={formatMsg("submit.agentic_ide.review.restore_file", {
                      path: name,
                    })}
                  >
                    {msg("submit.agentic_ide.review.restore")}
                  </Button>
                </li>
              ) : (
                <li key={versionKey(copy)} className={`${ITEM} flex-wrap`}>
                  <span className="w-full text-muted-foreground">{kept}</span>
                  <VersionReview
                    version={copy}
                    busy={busy}
                    onAdd={() => void change(() => restoreLocalSkillCopy(id, copy.digest))}
                  />
                </li>
              );
            })}
          </ul>
        </>
      )}
      {dialog}
    </section>
  );
}
