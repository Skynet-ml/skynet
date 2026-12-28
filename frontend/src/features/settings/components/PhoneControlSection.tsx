"use client";

/** Settings > Security > Phone control: turn it on, pair a phone, and set what a phone can do. */

import * as React from "react";
import { QRCodeSVG } from "qrcode.react";
import { toast } from "react-toastify";
import {
  confirmPhoneChange,
  connectedPhones,
  isolateName,
  type PhoneControlBridge,
  type PhonePowerState,
  usePhoneControlBridge,
  useRemoteControl,
} from "@/shared/hooks/use-remote-control";
import {
  addRemoteFolder,
  disconnectRemotePhone,
  endRemotePairing,
  getRemoteCommands,
  getRemotePairing,
  removeRemoteFolder,
  removeRemotePhone,
  setRemoteMode,
  setRemoteSwitch,
  startRemotePairing,
  type RemoteCommandEntry,
  type RemoteControlState,
  type RemoteGroup,
  type RemoteMode,
  type RemotePairing,
  type RemotePairingState,
  type RemoteSwitch,
} from "@/shared/lib/api";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { userErrorMessage } from "@/shared/lib/user-error";
import { Disclosure } from "@/shared/ui/disclosure";
import {
  ChatText,
  Clock,
  DeviceMobile,
  FileText,
  Folder,
  FolderOpen,
  GitBranch,
  type Icon,
  LinkSimple,
  Plus,
  Power,
  Robot,
  Shield,
  ShieldCheck,
  Sun,
  Terminal,
  Trash,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { usePathPicker } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { SettingsRow } from "@/shared/ui/settings-row";
import { Spinner } from "@/shared/ui/spinner";
import { PrefSelect, PrefSwitch } from "./PrefRows";

const CONNECTION_KEYS: Record<NonNullable<RemoteControlState["connection"]>, MessageKey> = {
  off: "settings.phone.state.off",
  connecting: "settings.phone.state.connecting",
  online: "settings.phone.state.online",
  offline: "settings.phone.state.offline",
  unapproved: "settings.phone.state.unapproved",
};

/** The groups with an own switch. The backend says which ones it supports. */
const GROUPS: Array<{
  group: RemoteGroup;
  icon: Icon;
  label: MessageKey;
  description: MessageKey;
}> = [
  {
    group: "terminal",
    icon: Terminal,
    label: "settings.phone.terminal.label",
    description: "settings.phone.terminal.description",
  },
  {
    group: "files",
    icon: FileText,
    label: "settings.phone.files.label",
    description: "settings.phone.files.description",
  },
  {
    group: "git",
    icon: GitBranch,
    label: "settings.phone.git.label",
    description: "settings.phone.git.description",
  },
  {
    group: "route",
    icon: LinkSimple,
    label: "settings.phone.route.label",
    description: "settings.phone.route.description",
  },
];

const MODES: Array<{ value: RemoteMode; label: MessageKey; icon: Icon }> = [
  { value: "supervised", label: "agent.mode.supervised.label", icon: ShieldCheck },
  { value: "auto_accept_edits", label: "agent.mode.auto_accept_edits.label", icon: FileText },
  { value: "auto", label: "agent.mode.auto.label", icon: Robot },
];

/** The section, only in the desktop app for macOS and Windows. */
export function PhoneControlSection({ formatDate }: { formatDate: (iso: string) => string }) {
  const bridge = usePhoneControlBridge();
  return bridge ? <Section bridge={bridge} formatDate={formatDate} /> : null;
}

function Section({
  bridge,
  formatDate,
}: {
  bridge: PhoneControlBridge;
  formatDate: (iso: string) => string;
}) {
  const { state, failed, busy, change, reload } = useRemoteControl(bridge);
  const pickPath = usePathPicker();
  const [pairing, setPairing] = React.useState(false);

  if (state === null) return null;
  const error = failed && (
    <InlineErrorRow message={msg("settings.phone.load_failed")} className="items-center py-2" />
  );
  if (!state) return error || null;

  // To turn a switch on opens a dialog, so a second click must wait. To turn it off always works.
  const toggle = (name: RemoteSwitch) => (on: boolean) => {
    if (!on || !busy) void change(() => setRemoteSwitch(name, on));
  };
  const addFolder = async () => {
    const path = await pickPath?.("folder");
    if (path) await change(() => addRemoteFolder(path));
  };
  const approve = async () => {
    if (!(await bridge.approve().catch(() => false))) toast.error(msg("settings.phone.approve_failed"));
  };
  const unapproved = state.connection === "unapproved";
  const supported = state.supported_groups;

  return (
    <div className="space-y-1">
      {error}
      <PrefSwitch
        icon={DeviceMobile}
        label={msg("settings.phone.label")}
        description={msg("settings.phone.description")}
        checked={state.enabled}
        onChange={toggle("enabled")}
      />

      {state.enabled && (
        <>
          {state.connection && (
            <div className="flex flex-col items-start gap-2 py-2 ps-7 text-xs text-muted-foreground">
              <span role="status">
                {msg(
                  unapproved && state.other_account
                    ? "settings.phone.state.other_account"
                    : CONNECTION_KEYS[state.connection],
                )}
              </span>
              {unapproved ? (
                <Button size="sm" variant="outline" onClick={() => void approve()}>
                  {msg("settings.phone.approve")}
                </Button>
              ) : (
                <span>{msg("settings.phone.offline_note")}</span>
              )}
              {connectedPhones(state).map(({ phone_id, name }) => (
                <span key={phone_id} className="flex max-w-full items-center gap-2 text-foreground">
                  <span role="status" className="min-w-0 truncate">
                    {msg("settings.phone.connected", { name: isolateName(name) })}
                  </span>
                  <Button
                    size="sm"
                    variant="outline"
                    className="shrink-0"
                    aria-label={msg("settings.phone.disconnect_aria", { name: isolateName(name) })}
                    onClick={() => void change(() => disconnectRemotePhone(phone_id))}
                  >
                    {msg("settings.phone.disconnect")}
                  </Button>
                </span>
              ))}
            </div>
          )}
          {/* A backend that reports no connection, or that has no approval, cannot pair a phone yet. */}
          {state.connection && !unapproved && (
            <SettingsRow
              inline
              icon={Plus}
              label={msg("settings.phone.pair.button")}
              description={msg("settings.phone.pair.description")}
            >
              <Button size="sm" variant="outline" onClick={() => setPairing(true)}>
                {msg("settings.phone.pair.button")}
              </Button>
            </SettingsRow>
          )}
        </>
      )}

      {state.phones.length > 0 && (
        <>
          <SettingsRow
            inline
            icon={DeviceMobile}
            label={msg("settings.phone.phones.label")}
            description={msg("settings.phone.phones.description")}
          >
            <span />
          </SettingsRow>
          <RowList className="flex flex-col gap-2.5 ps-7">
            {state.phones.map((phone) => (
              <ItemRow
                key={phone.phone_id}
                name={phone.name}
                note={msg("settings.phone.phones.paired_at", { date: formatDate(phone.paired_at) })}
                removeLabel={msg("settings.security.macs.remove_aria", {
                  name: isolateName(phone.name),
                })}
                onRemove={() => void change(() => removeRemotePhone(phone.phone_id))}
              />
            ))}
          </RowList>
        </>
      )}

      {state.enabled && (
        <>
          <PrefSwitch
            icon={ChatText}
            label={msg("settings.phone.all_chats.label")}
            description={msg("settings.phone.all_chats.description")}
            checked={state.all_chats}
            onChange={toggle("all_chats")}
          />
          <SettingsRow
            icon={Folder}
            label={msg("settings.phone.folders.label")}
            description={msg(
              state.folders.length > 0
                ? "settings.phone.folders.description"
                : "settings.phone.folders.empty",
            )}
          >
            {pickPath && (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void addFolder()}>
                <FolderOpen className="size-3.5" aria-hidden="true" />
                {msg("settings.phone.folders.add")}
              </Button>
            )}
            {!state.folders.some((folder) => folder.kind === "clones") && (
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void change(() => addRemoteFolder(null))}
              >
                {msg("settings.phone.folders.add_clones")}
              </Button>
            )}
          </SettingsRow>
          {state.folders.length > 0 && (
            <RowList className="flex flex-col gap-2.5 ps-7">
              {state.folders.map((folder) => {
                const clones = folder.kind === "clones";
                const name = clones ? msg("settings.phone.folders.clones") : folder.path;
                return (
                  <ItemRow
                    key={folder.id}
                    name={name}
                    ltr={!clones}
                    removeLabel={msg("settings.security.macs.remove_aria", {
                      name: isolateName(name),
                    })}
                    onRemove={() => void change(() => removeRemoteFolder(folder.id))}
                  />
                );
              })}
            </RowList>
          )}
          <PrefSelect
            icon={ShieldCheck}
            label={msg("settings.phone.mode.label")}
            description={msg("settings.phone.mode.description")}
            value={state.max_mode}
            options={MODES.map((mode) => ({ ...mode, label: msg(mode.label) }))}
            onChange={(mode) => {
              if (mode !== state.max_mode) void change(() => setRemoteMode(mode));
            }}
          />
          <PrefSwitch
            icon={Shield}
            label={msg("settings.phone.full_access.label")}
            description={msg("settings.phone.full_access.description")}
            checked={state.full_access}
            onChange={toggle("full_access")}
          />
          {GROUPS.filter(({ group }) => supported?.includes(group)).map((row) => (
            <PrefSwitch
              key={row.group}
              icon={row.icon}
              label={msg(row.label)}
              description={msg(row.description)}
              checked={state[row.group]}
              onChange={toggle(row.group)}
            />
          ))}
          {supported && (
            <PrefSwitch
              icon={ShieldCheck}
              label={msg("settings.phone.session_approval.label")}
              description={msg("settings.phone.session_approval.description")}
              checked={state.session_approval}
              onChange={toggle("session_approval")}
            />
          )}
        </>
      )}

      <PowerRows bridge={bridge} />
      <CommandLog />

      {pairing && state.enabled && (
        <PairDialog bridge={bridge} onClose={() => setPairing(false)} onPaired={reload} />
      )}
    </div>
  );
}

/** A phone or a folder in its list, with the button that removes it. */
function ItemRow({
  name,
  note,
  ltr = false,
  removeLabel,
  onRemove,
}: {
  name: string;
  note?: string;
  /** A path reads from left to right in each language. */
  ltr?: boolean;
  removeLabel: string;
  onRemove: () => void;
}) {
  return (
    <RemovableRow className="flex items-center justify-between gap-3 rounded-lg border border-border/50 px-3 py-2.5">
      <div className="flex min-w-0 flex-col items-start">
        <p
          dir={ltr ? "ltr" : "auto"}
          title={name}
          className="max-w-full truncate text-sm text-foreground"
        >
          {name}
        </p>
        {note && <p className="text-xs text-muted-foreground">{note}</p>}
      </div>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={removeLabel}
        onClick={onRemove}
        className="shrink-0 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
      >
        <Trash className="size-4" />
      </Button>
    </RemovableRow>
  );
}

/** "Keep awake" and "Start at login". The desktop app owns both, and the system can change the second one. */
function PowerRows({ bridge }: { bridge: PhoneControlBridge }) {
  const [power, setPower] = React.useState<PhonePowerState | null>(null);
  const latest = React.useRef(0);
  const ask = React.useCallback(
    async (send: () => Promise<PhonePowerState | null>) => {
      const turn = ++latest.current;
      try {
        const answer = await send();
        // An answer that comes after a newer question is old.
        if (answer && turn === latest.current) setPower(answer);
      } catch (err) {
        toast.error(userErrorMessage(err, msg("settings.phone.failed")));
        // A refused change can still hold, so show what the desktop app says now.
        const now = await bridge.power().catch(() => null);
        if (now && turn === latest.current) setPower(now);
      }
    },
    [bridge],
  );
  React.useEffect(() => {
    // The person can change the login items in the settings of the system, and then come back.
    const read = () => void ask(bridge.power);
    read();
    window.addEventListener("focus", read);
    return () => window.removeEventListener("focus", read);
  }, [ask, bridge]);

  if (!power) return null;
  const { supported, on, blocked } = power.login;
  return (
    <>
      <PrefSwitch
        icon={Sun}
        label={msg("settings.phone.awake.label")}
        description={msg("settings.phone.awake.description")}
        checked={power.keepAwake}
        onChange={(next) => void ask(() => bridge.setKeepAwake(next))}
      />
      {/* Not in a development run: the system would start plain Electron. */}
      {supported && (
        <PrefSwitch
          icon={Power}
          label={msg("settings.phone.login.label")}
          description={msg(
            blocked ? "settings.phone.login.blocked" : "settings.phone.login.description",
          )}
          checked={on}
          onChange={(next) => void ask(() => bridge.setStartAtLogin(next))}
        />
      )}
    </>
  );
}

/** The commands that phones sent. It reads them each time it opens. */
function CommandLog() {
  const [open, setOpen] = React.useState(false);
  const [entries, setEntries] = React.useState<RemoteCommandEntry[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const id = React.useId();

  React.useEffect(() => {
    if (!open) return;
    let current = true;
    setFailed(false);
    getRemoteCommands().then(
      (commands) => current && setEntries(commands),
      () => current && setFailed(true),
    );
    return () => {
      current = false;
    };
  }, [open]);

  const time = (iso: string) =>
    new Date(iso).toLocaleString(getActiveIntlLocale(), { dateStyle: "short", timeStyle: "short" });
  const result = (entry: RemoteCommandEntry) => {
    if (entry.state === "running") return msg("settings.phone.log.running");
    if (entry.state === "unknown") return msg("settings.phone.log.unknown");
    return <code dir="ltr">{entry.result}</code>;
  };

  return (
    <>
      <SettingsRow
        icon={Clock}
        label={msg("settings.phone.log.label")}
        description={msg("settings.phone.log.description")}
      >
        <span />
      </SettingsRow>
      <div className="ps-7">
        <Disclosure
          id={id}
          label={msg("settings.phone.log.show")}
          open={open}
          onOpenChange={setOpen}
        >
          {failed ? (
            <InlineErrorRow message={msg("settings.phone.load_failed")} />
          ) : !entries ? (
            <Spinner />
          ) : entries.length === 0 ? (
            <p className="text-xs text-muted-foreground">{msg("settings.phone.log.empty")}</p>
          ) : (
            <ul className="max-h-64 space-y-1.5 overflow-y-auto text-xs">
              {entries.map((entry) => (
                <li key={entry.command_id} className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-muted-foreground">{time(entry.received_at)}</span>
                  <bdi>{entry.phone_name}</bdi>
                  <code dir="ltr">{entry.command}</code>
                  <span className="text-muted-foreground">{result(entry)}</span>
                </li>
              ))}
            </ul>
          )}
        </Disclosure>
      </div>
    </>
  );
}

const PAIR_POLL_MS = 1_000;
const PAIR_END_KEYS: Partial<Record<RemotePairingState["state"], MessageKey>> = {
  refused: "settings.phone.pair.refused",
  expired: "settings.phone.pair.expired",
  failed: "settings.phone.pair.failed",
};

/** The QR code and the typing code. It follows the pairing, and opens the native dialog when a phone asks. */
function PairDialog({
  bridge,
  onClose,
  onPaired,
}: {
  bridge: PhoneControlBridge;
  onClose: () => void;
  onPaired: () => void;
}) {
  // A new code is a new attempt.
  const [attempt, setAttempt] = React.useState(0);
  const [pairing, setPairing] = React.useState<RemotePairing | null>(null);
  const [state, setState] = React.useState<RemotePairingState["state"]>("waiting");
  const done = React.useRef({ onClose, onPaired });
  React.useLayoutEffect(() => {
    done.current = { onClose, onPaired };
  });

  React.useEffect(() => {
    let current = true;
    let id: string | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let asked: string | null = null;
    setPairing(null);
    setState("waiting");

    const end = () => {
      if (id) endRemotePairing(id).catch(() => undefined);
      id = null;
    };
    const poll = async () => {
      if (!id) return;
      try {
        const now = await getRemotePairing(id);
        if (!current) return;
        setState(now.state);
        if (now.state === "paired") {
          id = null;
          toast.success(msg("settings.phone.pair.done"));
          done.current.onPaired();
          done.current.onClose();
          return;
        }
        if (PAIR_END_KEYS[now.state]) {
          id = null;
          return;
        }
        if (now.state === "asking" && now.change_id && now.change_id !== asked) {
          asked = now.change_id;
          // The poll goes on while the dialog is open, so a pairing that ends shows here at once.
          confirmPhoneChange(bridge, now.change_id).then(
            (result) => {
              // Another dialog was open, so the next poll asks again.
              if (result === "busy") asked = null;
            },
            () => toast.error(msg("settings.phone.failed")),
          );
        }
      } catch {
        // The backend can be busy for a moment. The next poll tells.
      }
      if (current) timer = setTimeout(() => void poll(), PAIR_POLL_MS);
    };

    startRemotePairing().then(
      (started) => {
        id = started.id;
        // The person closed this dialog, or asked for a new code, while the request was open.
        if (!current) return end();
        setPairing(started);
        void poll();
      },
      (err: unknown) => {
        if (!current) return;
        setState("failed");
        toast.error(userErrorMessage(err, msg("settings.phone.pair.failed")));
      },
    );
    return () => {
      current = false;
      clearTimeout(timer);
      end();
    };
  }, [attempt, bridge]);

  const ended = PAIR_END_KEYS[state];
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        data-settings-text-buttons
        className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
      >
        <DialogHeader>
          <DialogTitle>{msg("settings.phone.pair.button")}</DialogTitle>
          <DialogDescription role="status">
            {msg(
              ended ??
                (state === "asking" ? "settings.phone.pair.asking" : "settings.phone.pair.hint"),
            )}
          </DialogDescription>
        </DialogHeader>
        {ended ? (
          <Button onClick={() => setAttempt((count) => count + 1)}>
            {msg("settings.phone.pair.new_code")}
          </Button>
        ) : !pairing ? (
          <Spinner />
        ) : (
          state === "waiting" && (
            <div className="flex flex-col items-center gap-3">
              <div className="rounded-lg bg-white p-3">
                <QRCodeSVG
                  value={pairing.qr_text}
                  size={200}
                  role="img"
                  aria-label={msg("settings.phone.pair.qr_aria")}
                />
              </div>
              <span className="text-xs text-muted-foreground">
                {msg("settings.phone.pair.code")}
              </span>
              <code dir="ltr" className="font-mono text-lg break-all text-foreground select-all">
                {pairing.typing_code}
              </code>
            </div>
          )
        )}
      </DialogContent>
    </Dialog>
  );
}
