"use client";

/*
 * The settings of one CLI on this Mac, as rows of Settings → CLI providers.
 * Each row saves on its own, when the user leaves it or picks a value.
 */

import * as React from "react";
import { cancelSetup, loadLoginFolders } from "@/features/local-usage";
import type { CliSettings, CliSettingsField } from "@/shared/lib/api";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  BracketsCurly,
  Folder,
  FolderPlus,
  Gauge,
  Globe,
  GoogleChromeLogo,
  Hash,
  Key,
  LinkSimple,
  Plus,
  SignIn,
  Terminal,
  TerminalWindow,
  Trash,
  type Icon,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { NumberInput } from "@/shared/ui/number-input";
import { PathPickerButton, usePathPicker, type PathKind } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { useCliSettings, type SaveSettings, type SettingsFailure } from "../hooks/use-cli-settings";
import type { HostCliProvider } from "../lib/add-provider";
import { tellAccountsChanged } from "../lib/cli-accounts";
import { SignInMethodSelect } from "./SignInMethodSelect";

/** The width of a text control, so all controls of the tab end on one line. */
const CONTROL = "flex w-full min-w-0 flex-col gap-1 sm:w-64";

/** The title, help and icon of each field, by the backend's key. */
const FIELDS: Record<string, { icon: Icon; title: MessageKey; hint?: MessageKey; stored?: MessageKey }> = {
  chrome: { icon: GoogleChromeLogo, title: "cli_settings.chrome.title", hint: "cli_settings.chrome.hint" },
  autoCompactTokens: {
    icon: Gauge,
    title: "cli_settings.autoCompactTokens.title",
    hint: "cli_settings.autoCompactTokens.hint",
  },
  extraFolders: {
    icon: FolderPlus,
    title: "cli_settings.extraFolders.title",
    hint: "cli_settings.extraFolders.hint",
  },
  configFolder: {
    icon: Folder,
    title: "cli_settings.configFolder.title",
    hint: "cli_settings.configFolder.hint",
  },
  launchFlags: {
    icon: TerminalWindow,
    title: "cli_settings.launchFlags.title",
    hint: "cli_settings.launchFlags.hint",
  },
  serverUrl: { icon: LinkSimple, title: "cli_settings.serverUrl.title", hint: "cli_settings.serverUrl.hint" },
  serverPassword: {
    icon: Key,
    title: "cli_settings.serverPassword.title",
    stored: "cli_settings.serverPassword.stored",
  },
  apiKey: { icon: Key, title: "cli_settings.apiKey.title", stored: "cli_settings.apiKey.stored" },
  gcpProject: { icon: Hash, title: "cli_settings.gcpProject.title" },
  gcpLocation: { icon: Globe, title: "cli_settings.gcpLocation.title" },
  signInMethod: {
    icon: SignIn,
    title: "cli_settings.signInMethod.title",
    hint: "cli_settings.signInMethod.hint",
  },
};

function FieldError({ id, children }: { id: string; children: React.ReactNode }) {
  if (!children) return null;
  return (
    <p id={id} role="alert" className="text-xs text-destructive" dir="auto">
      {children}
    </p>
  );
}

/**
 * The text of a field that saves when the focus leaves it. It follows a new saved value, but never
 * replaces an edit that the user made while an earlier save was still open.
 */
function useSavedDraft<T>(saved: T) {
  const [draft, setDraft] = React.useState(saved);
  const [error, setError] = React.useState<string | null>(null);
  const [seen, setSeen] = React.useState(saved);
  const [sent, setSent] = React.useState<{ draft: T; value: T; open: boolean } | null>(null);
  const latest = React.useRef(sent);
  if (seen !== saved && !sent?.open) {
    setSeen(saved);
    setSent(null);
    // After a save, the old value in the field is an edit too: the user typed it while the save was open.
    if (draft === (sent ? sent.draft : seen)) setDraft(saved);
  }
  const save = async (value: T, commit: () => Promise<SettingsFailure | null>) => {
    if (sent?.open && value === sent.value) return;
    if (!sent?.open && value === saved) {
      setDraft(saved);
      setError(null);
      return;
    }
    const mine = { draft, value, open: true };
    latest.current = mine;
    setSent(mine);
    const failure = await commit();
    // The answer of a later save decides the state of the field.
    if (latest.current !== mine) return;
    setSent(failure ? null : { ...mine, open: false });
    setError(failure?.text ?? null);
  };
  return { draft, setDraft, error, setError, save };
}

/** A one-line field that saves when the user leaves it or presses Enter. */
function CommitInput({
  id,
  label,
  saved,
  placeholder,
  secret = false,
  disabled,
  problem = null,
  pick,
  commit,
}: {
  id: string;
  label: string;
  saved: string;
  placeholder?: string;
  /** Hides the text, and empties the field after a save. */
  secret?: boolean;
  disabled?: boolean;
  /** A failure from outside the field, which shows until the field has its own. */
  problem?: string | null;
  /** Adds a button that picks the path in the system's dialog. */
  pick?: PathKind;
  commit: (value: string) => Promise<SettingsFailure | null>;
}) {
  const { draft, setDraft, error, setError, save } = useSavedDraft(saved);
  const submit = async () => {
    const next = draft.trim();
    if (secret && !next) {
      setDraft("");
      setError(null);
      return;
    }
    await save(next, async () => {
      const failure = await commit(next);
      if (secret && !failure) setDraft((current) => (current === draft ? "" : current));
      return failure;
    });
  };
  const shown = error ?? problem;
  return (
    <>
      <div className="flex items-start gap-1">
        <Input
          id={id}
          type={secret ? "password" : "text"}
          dir="ltr"
          value={draft}
          placeholder={placeholder}
          data-tab-fill={secret ? undefined : ""}
          disabled={disabled}
          aria-label={label}
          aria-invalid={shown !== null || undefined}
          aria-describedby={shown ? `${id}-error` : undefined}
          autoComplete={secret ? "new-password" : "off"}
          autoCapitalize="none"
          spellCheck={false}
          className={TOUCH_FIELD_SM}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={() => void submit()}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.nativeEvent.isComposing) event.currentTarget.blur();
          }}
        />
        {pick && (
          <PathPickerButton
            kind={pick}
            disabled={disabled}
            onPick={(path) => {
              setDraft(path);
              void save(path, () => commit(path));
            }}
          />
        )}
      </div>
      <FieldError id={`${id}-error`}>{shown}</FieldError>
    </>
  );
}

/** A switch that shows the new state at once, and goes back when the save fails. */
function ToggleControl({
  id,
  label,
  checked,
  disabled,
  commit,
}: {
  id: string;
  label: string;
  checked: boolean;
  disabled: boolean;
  commit: (value: boolean) => Promise<SettingsFailure | null>;
}) {
  const [pending, setPending] = React.useState<boolean | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const changes = React.useRef(0);
  return (
    <>
      <Switch
        checked={pending ?? checked}
        disabled={disabled}
        aria-label={label}
        aria-describedby={error ? `${id}-error` : undefined}
        onCheckedChange={async (next) => {
          setPending(next);
          const change = ++changes.current;
          const failure = await commit(next);
          // The switch shows the last click, not the answer to an earlier one.
          if (change !== changes.current) return;
          setError(failure?.text ?? null);
          setPending(null);
        }}
      />
      <FieldError id={`${id}-error`}>{error}</FieldError>
    </>
  );
}

function NumberControl({
  id,
  label,
  field,
  commit,
}: {
  id: string;
  label: string;
  field: CliSettingsField;
  commit: (value: number | null) => Promise<SettingsFailure | null>;
}) {
  const saved = typeof field.value === "number" ? field.value : null;
  const { draft, setDraft, error, save } = useSavedDraft(saved);
  return (
    <div
      className={CONTROL}
      onBlur={async (event) => {
        // The field and its step buttons are one control: save when the focus leaves all of it.
        if (event.currentTarget.contains(event.relatedTarget)) return;
        await save(draft, () => commit(draft));
      }}
    >
      <NumberInput
        id={id}
        size="sm"
        className="w-full"
        aria-label={label}
        aria-invalid={error !== null || undefined}
        aria-describedby={error ? `${id}-error` : undefined}
        value={draft ?? ""}
        placeholder={typeof field.default === "number" ? field.default : undefined}
        min={field.min ?? undefined}
        max={field.max ?? undefined}
        step={10_000}
        onChange={setDraft}
        onClear={() => setDraft(null)}
      />
      <FieldError id={`${id}-error`}>{error}</FieldError>
    </div>
  );
}

interface PathRow {
  id: number;
  path: string;
}

/** One row for each folder, and a button that adds one from the system's dialog. Each save sends the whole list. */
function PathsControl({
  id,
  label,
  saved,
  commit,
}: {
  id: string;
  label: string;
  saved: string[];
  commit: (value: string[]) => Promise<SettingsFailure | null>;
}) {
  const pick = usePathPicker();
  const nextId = React.useRef(saved.length);
  const [rows, setRows] = React.useState<PathRow[]>(() =>
    saved.map((path, index) => ({ id: index, path })),
  );
  const [error, setError] = React.useState<{ row: number; text: string } | null>(null);
  const addRef = React.useRef<HTMLButtonElement>(null);
  const removing = React.useRef(false);
  // The folders of the newest save that has no answer yet.
  const open = React.useRef<string[] | null>(null);

  /** Save the list after a change of the row `changed`. An empty or a second equal row goes away. */
  const store = async (next: PathRow[], changed: number) => {
    const trimmed = next.map((row) => ({ ...row, path: row.path.trim() }));
    const kept = trimmed.filter(
      (row, index) => row.path && trimmed.findIndex((each) => each.path === row.path) === index,
    );
    setRows(kept);
    const paths = kept.map((row) => row.path);
    const last = open.current ?? saved;
    if (paths.length === last.length && paths.every((path, index) => path === last[index])) {
      setError(null);
      return;
    }
    open.current = paths;
    const failure = await commit(paths);
    if (open.current !== paths) return;
    open.current = null;
    setError((shown) => {
      if (!failure) return null;
      // A refused row stays in the list, so the next save can fail on it too.
      const row = shown && kept.some((each) => each.id === shown.row) ? shown.row : changed;
      return { row, text: failure.text };
    });
  };
  const add = (path: string) => {
    const row = { id: nextId.current++, path };
    if (path) void store([...rows, row], row.id);
    else setRows([...rows, row]);
  };

  return (
    <div
      className={cn(CONTROL, rows.length ? "sm:w-80" : "sm:w-auto")}
      role="group"
      aria-label={label}
    >
      {rows.map((row) => {
        const failed = error?.row === row.id;
        return (
          <div
            key={row.id}
            className="flex flex-col gap-1"
            onBlur={(event) => {
              if (!removing.current && !event.currentTarget.contains(event.relatedTarget))
                void store(rows, row.id);
            }}
          >
            <div className="flex items-center gap-1">
              <Input
                dir="ltr"
                autoFocus={!row.path && row.id >= saved.length}
                value={row.path}
                aria-label={label}
                aria-invalid={failed || undefined}
                aria-describedby={failed ? `${id}-error-${row.id}` : undefined}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                className={cn(TOUCH_FIELD_SM, "flex-1")}
                onChange={(event) =>
                  setRows((all) =>
                    all.map((each) =>
                      each.id === row.id ? { ...each, path: event.target.value } : each,
                    ),
                  )
                }
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.nativeEvent.isComposing)
                    event.currentTarget.blur();
                }}
              />
              <TooltipButton tooltip={msg("cli_settings.extraFolders.remove")} side="top">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("cli_settings.extraFolders.remove")}
                  onClick={() => {
                    // The focus leaves the removed row, which must not save the row once more.
                    removing.current = true;
                    addRef.current?.focus();
                    removing.current = false;
                    void store(
                      rows.filter((each) => each.id !== row.id),
                      row.id,
                    );
                  }}
                >
                  <Trash className="size-4 group-hover/btn:scale-110" aria-hidden />
                </Button>
              </TooltipButton>
            </div>
            {failed && <FieldError id={`${id}-error-${row.id}`}>{error.text}</FieldError>}
          </div>
        );
      })}
      {/* A removal that is refused has no row left to show the reason. */}
      {error && !rows.some((row) => row.id === error.row) && (
        <FieldError id={`${id}-error`}>{error.text}</FieldError>
      )}
      <TooltipButton tooltip={msg("cli_settings.extraFolders.add")} side="top">
        <Button
          ref={addRef}
          variant="ghost"
          size="icon-sm"
          className="self-start text-muted-foreground hover:text-foreground sm:self-end"
          aria-label={msg("cli_settings.extraFolders.add")}
          onClick={async () => {
            const path = pick ? await pick("folder") : "";
            if (path !== null) add(path);
          }}
        >
          <Plus className="size-4" aria-hidden />
        </Button>
      </TooltipButton>
    </div>
  );
}

/** One setting of the CLI, with the control of its kind. */
export function FieldRow({ field, save }: { field: CliSettingsField; save: SaveSettings }) {
  const id = React.useId();
  const [removeError, setRemoveError] = React.useState<string | null>(null);
  const text = FIELDS[field.key];
  if (!text) return null;
  const label = msg(text.title);
  const commit = (value: CliSettingsField["value"]) => save({ values: { [field.key]: value } }, field);
  const value = field.value ?? field.default;
  let hint = text.hint && msg(text.hint);
  let control: React.ReactNode;
  switch (field.kind) {
    case "toggle":
      if (!field.available) hint = msg("cli_settings.chrome.missing");
      control = (
        <ToggleControl
          id={id}
          label={label}
          checked={field.available && value === true}
          disabled={!field.available}
          commit={commit}
        />
      );
      break;
    case "number":
      control = <NumberControl id={id} label={label} field={field} commit={commit} />;
      break;
    case "paths":
      control = (
        <PathsControl
          id={id}
          label={label}
          saved={Array.isArray(field.value) ? field.value : []}
          commit={commit}
        />
      );
      break;
    case "secret":
      control = (
        <div className={CONTROL}>
          <div className="flex items-start gap-1">
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <CommitInput
                id={id}
                label={label}
                saved=""
                secret
                placeholder={field.stored && text.stored ? msg(text.stored) : undefined}
                problem={removeError}
                commit={(next) => {
                  setRemoveError(null);
                  return commit(next);
                }}
              />
            </div>
            {field.stored && (
              <TooltipButton tooltip={msg("cli_settings.secret_remove")} side="top">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:text-foreground"
                  aria-label={msg("cli_settings.secret_remove")}
                  onClick={async () => {
                    // The button goes away with the value, so the field takes the focus.
                    document.getElementById(id)?.focus();
                    setRemoveError((await commit(null))?.text ?? null);
                  }}
                >
                  <Trash className="size-4 group-hover/btn:scale-110" aria-hidden />
                </Button>
              </TooltipButton>
            )}
          </div>
        </div>
      );
      break;
    default:
      control = (
        <div className={CONTROL}>
          <CommitInput
            id={id}
            label={label}
            saved={typeof field.value === "string" ? field.value : ""}
            pick={field.kind === "path" ? "folder" : undefined}
            commit={(next) => commit(next || null)}
          />
        </div>
      );
  }
  return (
    <SettingsRow icon={text.icon} label={label} description={hint}>
      {control}
    </SettingsRow>
  );
}

interface EnvRow {
  id: number;
  name: string;
  value: string;
}

/** The variables Skynet gives the CLI. Each save sends the whole set. */
function EnvRows({ env, save }: { env: CliSettings["env"]; save: SaveSettings }) {
  const id = React.useId();
  const nextId = React.useRef(env.length);
  const [rows, setRows] = React.useState<EnvRow[]>(() =>
    env.map((each, index) => ({ id: index, ...each })),
  );
  const [error, setError] = React.useState<{ row: number | null; text: string } | null>(null);
  const addRef = React.useRef<HTMLButtonElement>(null);
  const removing = React.useRef(false);
  // The variables of the newest save that has no answer yet.
  const open = React.useRef<CliSettings["env"] | null>(null);

  const commit = async (next: EnvRow[]) => {
    const nameless = next.find((row) => row.value && !row.name.trim());
    if (nameless) {
      setError({ row: nameless.id, text: msg("cli_settings.error.env_name") });
      return;
    }
    const named = next.flatMap((row) => (row.name.trim() ? [{ ...row, name: row.name.trim() }] : []));
    const double = named.find((row, index) => named.findIndex((each) => each.name === row.name) < index);
    if (double) {
      setError({ row: double.id, text: msg("cli_settings.error.env_duplicate") });
      return;
    }
    const last = open.current ?? env;
    const same =
      named.length === last.length &&
      named.every((row) => last.some((each) => each.name === row.name && each.value === row.value));
    if (same) {
      setError(null);
      return;
    }
    open.current = named;
    const failure = await save({
      env: Object.fromEntries(named.map((row) => [row.name, row.value])),
    });
    if (open.current !== named) return;
    open.current = null;
    setError(
      failure && {
        row: named.find((row) => row.name === failure.name)?.id ?? null,
        text: failure.text,
      },
    );
  };
  const edit = (row: EnvRow, change: Partial<EnvRow>) =>
    setRows((all) => all.map((each) => (each.id === row.id ? { ...each, ...change } : each)));

  return (
    <SettingsRow
      icon={BracketsCurly}
      label={msg("cli_settings.env.title")}
      description={msg("cli_settings.env.hint")}
    >
      <div className={cn(CONTROL, rows.length ? "sm:w-80" : "sm:w-auto")} role="group" aria-label={msg("cli_settings.env.title")}>
        {rows.map((row) => {
          const failed = error?.row === row.id;
          const field = {
            dir: "ltr" as const,
            autoComplete: "off",
            autoCapitalize: "none",
            spellCheck: false,
            className: cn(TOUCH_FIELD_SM, "flex-1"),
            "aria-invalid": failed || undefined,
            "aria-describedby": failed ? `${id}-error-${row.id}` : undefined,
          };
          return (
            <div
              key={row.id}
              className="flex flex-col gap-1"
              onBlur={(event) => {
                if (!removing.current && !event.currentTarget.contains(event.relatedTarget)) void commit(rows);
              }}
            >
              <div className="flex items-center gap-1">
                <Input
                  {...field}
                  autoFocus={row.id >= env.length && !row.name && !row.value}
                  value={row.name}
                  placeholder={msg("cli_settings.env.name")}
                  aria-label={msg("cli_settings.env.name")}
                  onChange={(event) => edit(row, { name: event.target.value })}
                />
                <Input
                  {...field}
                  value={row.value}
                  placeholder={msg("cli_settings.env.value")}
                  aria-label={msg("cli_settings.env.value")}
                  onChange={(event) => edit(row, { value: event.target.value })}
                />
                <TooltipButton tooltip={msg("cli_settings.env.remove")} side="top">
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    className="text-muted-foreground hover:text-foreground"
                    aria-label={msg("cli_settings.env.remove")}
                    onClick={() => {
                      const next = rows.filter((each) => each.id !== row.id);
                      setRows(next);
                      // The focus leaves the removed row, which must not save the row once more.
                      removing.current = true;
                      addRef.current?.focus();
                      removing.current = false;
                      void commit(next);
                    }}
                  >
                    <Trash className="size-4 group-hover/btn:scale-110" aria-hidden />
                  </Button>
                </TooltipButton>
              </div>
              {failed && <FieldError id={`${id}-error-${row.id}`}>{error.text}</FieldError>}
            </div>
          );
        })}
        {error?.row === null && <FieldError id={`${id}-error`}>{error.text}</FieldError>}
        <TooltipButton tooltip={msg("cli_settings.env.add")} side="top">
          <Button
            ref={addRef}
            variant="ghost"
            size="icon-sm"
            className="self-start text-muted-foreground hover:text-foreground sm:self-end"
            aria-label={msg("cli_settings.env.add")}
            onClick={() => {
              const row = { id: nextId.current++, name: "", value: "" };
              setRows((all) => [...all, row]);
            }}
          >
            <Plus className="size-4" aria-hidden />
          </Button>
        </TooltipButton>
      </div>
    </SettingsRow>
  );
}

/** The program path and the environment variables, which every CLI has. */
export function SharedRows({ settings, save }: { settings: CliSettings; save: SaveSettings }) {
  const id = React.useId();
  return (
    <>
      <SettingsRow
        icon={Terminal}
        label={msg("cli_settings.program.title")}
        description={msg("cli_settings.program.hint")}
      >
        <div className={CONTROL}>
          <CommitInput
            id={id}
            label={msg("cli_settings.program.title")}
            saved={settings.program ?? ""}
            placeholder={settings.found_program ?? undefined}
            pick="file"
            commit={(next) => save({ program: next || null })}
          />
        </div>
      </SettingsRow>
      <EnvRows env={settings.env} save={save} />
    </>
  );
}

/** The error of a settings read, with its retry. */
export function SettingsLoadError({ onRetry }: { onRetry: () => void }) {
  return (
    <InlineErrorRow
      message={msg("cli_settings.load_failed")}
      action={
        <Button variant="ghost" size="xs" onClick={onRetry}>
          {msg("local_providers.retry")}
        </Button>
      }
    />
  );
}

const TYPE_FIELDS: Record<string, readonly string[]> = {
  "oauth-business": ["gcpProject", "gcpLocation"],
  "gemini-api-key": ["apiKey"],
  "agent-platform": ["apiKey", "gcpProject", "gcpLocation"],
};

/**
 * Antigravity's sign-in: the method is a saved setting with its own fields, over
 * the terminal that signs in with a browser. A saved key needs no terminal.
 */
export function SignInFields({
  provider,
  onReady,
  children,
}: {
  provider: HostCliProvider;
  /** A saved key, or project, signs in on its own. */
  onReady?: () => void;
  /** The browser sign-in. */
  children?: React.ReactNode;
}) {
  const { settings, failed, reload, save } = useCliSettings(provider.id);
  const [error, setError] = React.useState<string | null>(null);
  const field = (key: string) => settings?.fields.find((each) => each.key === key);
  const picked = field("signInType");
  const type = String(picked?.value ?? picked?.default ?? "oauth-personal");
  const browser = type.startsWith("oauth-");
  const ready =
    type === "gemini-api-key"
      ? field("apiKey")?.stored === true
      : type === "agent-platform" &&
        (field("apiKey")?.stored === true ||
          Boolean(field("gcpProject")?.value && field("gcpLocation")?.value));
  const tell = React.useRef(onReady);
  React.useEffect(() => {
    tell.current = onReady;
  });
  React.useEffect(() => {
    if (ready) tell.current?.();
  }, [ready]);
  if (failed && !settings) return <SettingsLoadError onRetry={reload} />;
  if (!settings) return <RowsSkeleton rows={1} rowClassName="py-3" icon={16} end={180} />;
  const saveSignIn: SaveSettings = async (change, changed) => {
    const failure = await save(change, changed);
    if (!failure) {
      void loadLoginFolders(true);
      tellAccountsChanged(provider.id);
    }
    return failure;
  };
  const shown = TYPE_FIELDS[type] ?? [];
  return (
    <div className="flex flex-col gap-3">
      <SignInMethodSelect
        value={type}
        methods={(picked?.options ?? []).map((id) => ({ id }))}
        error={error}
        onChange={async (next) => {
          // A browser sign-in that still runs belongs to the method the user left.
          await cancelSetup("antigravity");
          setError((await saveSignIn({ values: { signInType: next } }, picked))?.text ?? null);
        }}
      />
      {shown.length > 0 && (
        <div className="flex flex-col">
          {settings.fields
            .filter((each) => shown.includes(each.key))
            .map((each) => (
              <FieldRow key={each.key} field={each} save={saveSignIn} />
            ))}
        </div>
      )}
      {(browser || !provider.installed) && children}
    </div>
  );
}
