"use client";

/*
 * The settings of one CLI on this Mac, as rows of Settings → CLI providers.
 * Each row saves on its own, when the user leaves it or picks a value.
 */

import * as React from "react";
import { isReference, SecretPlace } from "@/features/local-engine/secret-place";
import { ManagedSetting, type ManagedPolicy } from "@/features/managed-policy";
import type {
  CliListChange,
  CliSettings,
  CliSettingsChange,
  CliSettingsField,
} from "@/shared/lib/api";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  ArrowsClockwise,
  BracketsCurly,
  Check,
  Folder,
  FolderOpen,
  FolderPlus,
  Gauge,
  GoogleChromeLogo,
  Key,
  LinkSimple,
  PencilSimple,
  Plus,
  Terminal,
  TerminalWindow,
  Trash,
  X,
  type Icon,
} from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { NumberInput } from "@/shared/ui/number-input";
import { usePathPicker, type PathKind } from "@/shared/ui/path-picker-button";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import {
  SETTINGS_DESCRIPTION_CLASS,
  SETTINGS_ICON_CLASS,
  SETTINGS_TITLE_CLASS,
  SettingsRow,
} from "@/shared/ui/settings-row";
import { Bone, IconBone, IconButtonBone, TextBone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import type { SaveSettings, SettingsFailure } from "../hooks/use-cli-settings";

/** The width of a text control, so all controls of the tab end on one line. */
const CONTROL = "flex w-full min-w-0 flex-col gap-1 sm:w-64";

/** The title, help and icon of each field, by the backend's key. */
const FIELDS: Record<
  string,
  { icon: Icon; title: MessageKey; hint?: MessageKey; stored?: MessageKey }
> = {
  autoSwitchAccount: {
    icon: ArrowsClockwise,
    title: "cli_settings.autoSwitchAccount.title",
    hint: "cli_settings.autoSwitchAccount.hint",
  },
  chrome: {
    icon: GoogleChromeLogo,
    title: "cli_settings.chrome.title",
    hint: "cli_settings.chrome.hint",
  },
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
  serverUrl: {
    icon: LinkSimple,
    title: "cli_settings.serverUrl.title",
    hint: "cli_settings.serverUrl.hint",
  },
  serverPassword: {
    icon: Key,
    title: "cli_settings.serverPassword.title",
    stored: "cli_settings.serverPassword.stored",
  },
};

export function FieldError({ id, children }: { id: string; children: React.ReactNode }) {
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
  className,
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
  className?: string;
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
        className={cn(TOUCH_FIELD_SM, className)}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={() => void submit()}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.nativeEvent.isComposing) event.currentTarget.blur();
        }}
      />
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

/** A chosen path that looks like a field. A click opens the system's dialog. */
function PathButton({
  id,
  label,
  path,
  placeholder,
  kind,
  error,
  onPick,
}: {
  id?: string;
  label: string;
  path: string;
  placeholder: string;
  kind: PathKind;
  /** The id of the error text below the field. */
  error?: string;
  onPick: (path: string) => void;
}) {
  const pick = usePathPicker(kind);
  const Glyph = kind === "folder" ? FolderOpen : Terminal;
  return (
    <button
      type="button"
      id={id}
      aria-label={`${label}: ${path || placeholder}`}
      aria-describedby={error}
      title={path || undefined}
      className={cn(
        TOUCH_FIELD_SM,
        "flex min-w-0 flex-1 cursor-pointer items-center gap-2 rounded-xl border border-input/90 bg-background/75 px-3 text-start text-sm outline-none transition-[background-color,border-color,box-shadow] duration-120 hover:border-foreground/40 hover:bg-foreground/8 focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 motion-reduce:transition-none",
        error && "border-destructive hover:border-destructive",
      )}
      onClick={async () => {
        const next = await pick?.(kind);
        if (next) onPick(next);
      }}
    >
      <Glyph className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <bdi dir={path ? "ltr" : "auto"} className={cn("truncate", !path && "text-muted-foreground")}>
        {path || placeholder}
      </bdi>
    </button>
  );
}

/** One path: a click opens the system's dialog in the Mac app, and a browser gets a text field. */
function PathField({
  id,
  label,
  saved,
  found,
  kind,
  commit,
}: {
  id: string;
  label: string;
  saved: string;
  /** The path in use while none is set. */
  found?: string;
  kind: PathKind;
  commit: (value: string) => Promise<SettingsFailure | null>;
}) {
  const pick = usePathPicker(kind);
  const { draft, setDraft, error, save } = useSavedDraft(saved);
  if (!pick)
    return <CommitInput id={id} label={label} saved={saved} placeholder={found} commit={commit} />;
  const store = (path: string) => {
    setDraft(path);
    void save(path, () => commit(path));
  };
  return (
    <>
      <div className="flex items-center gap-1">
        <PathButton
          id={id}
          label={label}
          path={draft}
          placeholder={
            found ??
            msg(kind === "folder" ? "shared.path.choose_folder" : "shared.path.choose_file")
          }
          kind={kind}
          error={error ? `${id}-error` : undefined}
          onPick={store}
        />
        {draft && (
          <TooltipButton tooltip={msg("explore.datepicker.clear")} side="top">
            <Button
              variant="ghost"
              size="icon-sm"
              className="text-muted-foreground hover:text-foreground"
              aria-label={msg("explore.datepicker.clear")}
              onClick={() => {
                // The button goes away with the path, so the field takes the focus.
                document.getElementById(id)?.focus();
                store("");
              }}
            >
              <Trash className="size-4 group-hover/btn:scale-110" aria-hidden />
            </Button>
          </TooltipButton>
        )}
      </div>
      <FieldError id={`${id}-error`}>{error}</FieldError>
    </>
  );
}

interface PathRow {
  id: number;
  path: string;
}

/** One row for each folder, and a button that adds one from the system's dialog. A save sends only the changed rows. */
function PathsControl({
  id,
  label,
  saved,
  commit,
}: {
  id: string;
  label: string;
  saved: string[];
  commit: (value: CliListChange) => Promise<SettingsFailure | null>;
}) {
  const pick = usePathPicker("folder");
  const nextId = React.useRef(saved.length);
  const [rows, setRows] = React.useState<PathRow[]>(() =>
    saved.map((path, index) => ({ id: index, path })),
  );
  const [error, setError] = React.useState<{ row: number; text: string } | null>(null);
  const addRef = React.useRef<HTMLButtonElement>(null);
  const removing = React.useRef(false);
  // The rows of this list that the backend has. Another window can save more, and they stay.
  const stored = React.useRef(saved);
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
    const last = open.current ?? stored.current;
    if (paths.length === last.length && paths.every((path, index) => path === last[index])) {
      setError(null);
      return;
    }
    open.current = paths;
    // The open save can still fail, so this one sends its changes again.
    const failure = await commit({
      add: paths.filter((path) => !stored.current.includes(path) || !last.includes(path)),
      remove: [...new Set([...stored.current, ...last])].filter((path) => !paths.includes(path)),
    });
    if (!failure) stored.current = paths;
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
              {pick ? (
                <PathButton
                  label={label}
                  path={row.path}
                  placeholder={msg("shared.path.choose_folder")}
                  kind="folder"
                  error={failed ? `${id}-error-${row.id}` : undefined}
                  onPick={(path) =>
                    void store(
                      rows.map((each) => (each.id === row.id ? { ...each, path } : each)),
                      row.id,
                    )
                  }
                />
              ) : (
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
              )}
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
      <Button
        ref={addRef}
        type="button"
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground self-start sm:self-end"
        aria-label={msg("cli_settings.extraFolders.add")}
        onClick={async () => {
          const path = pick ? await pick("folder") : "";
          if (path !== null) add(path);
        }}
      >
        <FolderPlus className="size-4" aria-hidden />
      </Button>
    </div>
  );
}

/** A setting whose content needs the full width, below its title and help. */
function WideSetting({
  icon: Glyph,
  label,
  description,
  action,
  children,
}: {
  icon: Icon | typeof IconBone;
  label: React.ReactNode;
  description?: React.ReactNode;
  /** A button at the end of the title row. */
  action?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 border-b border-border/40 py-3 last:border-b-0">
      <div className="flex min-w-0 items-start gap-3">
        <Glyph className={cn(SETTINGS_ICON_CLASS, "mt-0.5")} aria-hidden />
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className={SETTINGS_TITLE_CLASS}>{label}</span>
          {description && (
            <span className={cn(SETTINGS_DESCRIPTION_CLASS, "text-pretty")}>{description}</span>
          )}
        </div>
        {action}
      </div>
      {children}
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
  const commit = (value: CliSettingsField["value"] | CliListChange) =>
    save({ values: { [field.key]: value } }, field);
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
    case "flags":
      return (
        <WideSetting icon={text.icon} label={label} description={hint}>
          <div className="flex flex-col gap-1">
            <CommitInput
              id={id}
              label={label}
              saved={typeof field.value === "string" ? field.value : ""}
              placeholder="--verbose"
              className="font-mono"
              commit={(next) => commit(next || null)}
            />
          </div>
        </WideSetting>
      );
    default: {
      const shared = {
        id,
        label,
        saved: typeof field.value === "string" ? field.value : "",
        commit: (next: string) => commit(next || null),
      };
      control = (
        <div className={CONTROL}>
          {field.kind === "path" ? (
            <PathField
              {...shared}
              found={typeof field.default === "string" ? field.default : undefined}
              kind="folder"
            />
          ) : (
            <CommitInput {...shared} />
          )}
        </div>
      );
    }
  }
  return (
    <SettingsRow icon={text.icon} label={label} description={hint}>
      {control}
    </SettingsRow>
  );
}

/** What the skeleton of a field needs from the field, kept on this device without its value. */
export interface FieldShape {
  key: string;
  kind: CliSettingsField["kind"];
  /** The folders in a list. */
  rows?: number;
  /** A saved secret, which has a Remove button. */
  stored?: boolean;
  /** A switch whose help says what is missing. */
  missing?: boolean;
}

export function fieldShape(field: CliSettingsField): FieldShape {
  return {
    key: field.key,
    kind: field.kind,
    rows: Array.isArray(field.value) ? field.value.length : undefined,
    stored: field.kind === "secret" && field.stored ? true : undefined,
    missing: field.kind === "toggle" && !field.available ? true : undefined,
  };
}

/** The bones of a `FieldRow`: the real row and texts, with the control of its kind. */
export function FieldRowSkeleton({ shape }: { shape: FieldShape }) {
  const text = FIELDS[shape.key];
  if (!text) return null;
  const hint = shape.missing ? "cli_settings.chrome.missing" : text.hint;
  const label = <TextBone>{msg(text.title)}</TextBone>;
  const description = hint && <TextBone>{msg(hint)}</TextBone>;
  const input = <Bone className={cn(TOUCH_FIELD_SM, "min-w-0 flex-1 shrink rounded-xl")} />;
  if (shape.kind === "flags") {
    return (
      <WideSetting icon={IconBone} label={label} description={description}>
        <div className="flex">{input}</div>
      </WideSetting>
    );
  }
  let control: React.ReactNode;
  if (shape.kind === "toggle") {
    control = <Bone className="h-5 w-9 rounded-full" />;
  } else if (shape.kind === "paths") {
    control = (
      <div className={cn(CONTROL, shape.rows ? "sm:w-80" : "sm:w-auto")}>
        {Array.from({ length: shape.rows ?? 0 }, (_, row) => (
          <div key={row} className="flex items-center gap-1">
            {input}
            <IconButtonBone />
          </div>
        ))}
        <Bone className="size-8 self-start sm:self-end" />
      </div>
    );
  } else {
    control = (
      <div className={CONTROL}>
        <div className="flex items-start gap-1">
          {input}
          {shape.stored && <IconButtonBone />}
        </div>
      </div>
    );
  }
  return (
    <SettingsRow icon={IconBone} label={label} description={description}>
      {control}
    </SettingsRow>
  );
}

/** The bones of the sign-in terminal: one line in its padding and border; on touch a 44px button. */
export function SignInTerminalSkeleton() {
  return (
    <Bone className="h-[calc(2.75rem+2px)] w-full rounded-xl any-pointer-coarse:h-[calc(1.5rem+46px)]" />
  );
}

/** The form of one variable, new or existing. */
function EnvForm({
  env,
  editing,
  busy,
  save,
  onClose,
  formRef,
}: {
  env: CliSettings["env"];
  /** The variable that the form changes; null for a new one. */
  editing: CliSettings["env"][number] | null;
  /** A save of the variables is open. */
  busy: boolean;
  save: (change: NonNullable<CliSettingsChange["env"]>) => Promise<SettingsFailure | null>;
  onClose: () => void;
  formRef: React.RefObject<HTMLFormElement | null>;
}) {
  const id = React.useId();
  const [name, setName] = React.useState(editing?.name ?? "");
  // Null is a saved value that a paired browser does not get.
  const [value, setValue] = React.useState(editing ? editing.value : "");
  const empty = editing?.value === null ? null : "";
  const [text, place] = typeof value === "string" || value === null ? [value ?? "", null] : ["", value];
  const complete =
    name.trim() !== "" &&
    (place === null || isReference(place)) &&
    // The backend finds a saved value by its name, so a new name needs the value again.
    (value !== null || name.trim() === editing?.name);
  const [error, setError] = React.useState<string | null>(null);

  const submit = async () => {
    const next = name.trim();
    const others = env.filter((each) => each.name !== editing?.name);
    if (others.some((each) => each.name === next)) {
      setError(msg("cli_settings.error.env_duplicate"));
      return;
    }
    // The backend kept this value back, and the user did not change it.
    if (value === null) return onClose();
    const renamed = editing && editing.name !== next;
    const failure = await save({ ...(renamed && { [editing.name]: null }), [next]: value });
    if (failure) setError(failure.text);
    else onClose();
  };
  const field = {
    dir: "ltr" as const,
    autoComplete: "off",
    autoCapitalize: "none",
    spellCheck: false,
    className: "font-mono",
    "aria-invalid": error !== null || undefined,
    "aria-describedby": error ? `${id}-error` : undefined,
  };

  return (
    <form
      ref={formRef}
      className="flex min-w-0 flex-1 flex-col gap-1.5 animate-in fade-in-0 duration-200 motion-reduce:animate-none"
      onSubmit={(event) => {
        event.preventDefault();
        event.stopPropagation();
        if (!busy && complete) void submit();
      }}
    >
      <div className="flex flex-wrap items-end gap-1.5">
        <div className="min-w-32 flex-[2]">
          <Label htmlFor={`${id}-name`} className="sr-only">
            {msg("cli_settings.env.name")}
          </Label>
          <Input
            {...field}
            id={`${id}-name`}
            placeholder={msg("cli_settings.env.name")}
            autoFocus={!editing}
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              setError(null);
            }}
          />
        </div>
        <div className={cn("flex-[3]", place ? "min-w-60" : "min-w-32")}>
          <SecretPlace
            value={place}
            disabled={busy}
            onChange={(next) => {
              setValue(next ?? empty);
              setError(null);
            }}
          >
            <Label htmlFor={`${id}-value`} className="sr-only">
              {msg("cli_settings.env.value")}
            </Label>
            <Input
              {...field}
              id={`${id}-value`}
              placeholder={msg(empty === null ? "cli_settings.env.stored" : "cli_settings.env.value")}
              autoFocus={editing !== null}
              value={text}
              onChange={(event) => {
                setValue(event.target.value || empty);
                setError(null);
              }}
            />
          </SecretPlace>
        </div>
        <div className="flex shrink-0 items-center">
          <Button
            type="submit"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            aria-label={msg("local_providers.wizard.save")}
            disabled={busy || !complete}
            aria-busy={busy}
          >
            {busy ? (
              <Spinner name="cli-env-save" idle={<Check className="size-4" aria-hidden />} />
            ) : (
              <Check className="size-4" aria-hidden />
            )}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            aria-label={msg(editing ? "settings.secrets.cancel_edit" : "settings.secrets.cancel")}
            disabled={busy}
            onClick={onClose}
          >
            <X className="size-4" aria-hidden />
          </Button>
        </div>
      </div>
      {error && <FieldError id={`${id}-error`}>{error}</FieldError>}
    </form>
  );
}

/** The variables Skynet gives the CLI, with the list and form of the Secrets settings. A save sends only the changed ones. */
function EnvRows({ env, save }: { env: CliSettings["env"]; save: SaveSettings }) {
  // The name of the variable that the form changes, "" for a new one, null for no form.
  const [open, setOpen] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  // One save at a time, so that each error belongs to the last click.
  const [busy, setBusy] = React.useState(false);
  // The closed form gives the focus back to the add button, which mounts in its place.
  const [returned, setReturned] = React.useState(false);
  const addRef = React.useRef<HTMLButtonElement>(null);
  const formRef = React.useRef<HTMLFormElement>(null);
  const editing = env.find((each) => each.name === open) ?? null;

  const close = () => {
    setReturned(true);
    setOpen(null);
  };

  const saveEnv = async (change: NonNullable<CliSettingsChange["env"]>) => {
    setBusy(true);
    setError(null);
    const failure = await save({ env: change });
    setBusy(false);
    return failure;
  };

  const remove = async (name: string) => {
    if (open === name) close();
    const failure = await saveEnv({ [name]: null });
    setError(failure?.text ?? null);
    // The removed row took the focus with it.
    if (failure) return;
    if (addRef.current) addRef.current.focus();
    // With the form open there is no add button, and the last row has no neighbour to take the focus.
    else if (env.length === 1 && !formRef.current?.contains(document.activeElement))
      formRef.current?.querySelector("input")?.focus();
  };

  const form = (
    <EnvForm
      key={open}
      env={env}
      editing={editing}
      busy={busy}
      save={saveEnv}
      onClose={close}
      formRef={formRef}
    />
  );

  return (
    <WideSetting
      icon={BracketsCurly}
      label={msg("cli_settings.env.title")}
      description={msg("cli_settings.env.hint")}
      action={
        open === null && (
          <Button
            ref={addRef}
            type="button"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            autoFocus={returned}
            aria-label={msg("cli_settings.env.add")}
            onClick={() => setOpen("")}
          >
            <Plus className="size-4" aria-hidden />
          </Button>
        )
      }
    >
      {env.length > 0 && (
        <RowList className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {env.map(({ name, value }) => (
            <RemovableRow
              key={name}
              className={cn(
                "flex justify-between gap-1.5 py-1 pe-1",
                open === name ? "items-start ps-1" : "items-center ps-3",
              )}
            >
              {open === name ? (
                form
              ) : (
                <div className="flex min-w-0 items-baseline gap-2">
                  <code dir="ltr" className="max-w-[50%] shrink-0 truncate font-mono text-sm">
                    {name}
                  </code>
                  <bdi
                    dir="ltr"
                    className="min-w-0 truncate font-mono text-xs text-muted-foreground"
                  >
                    {typeof value === "string" ? value : (value?.reference ?? "••••••")}
                  </bdi>
                </div>
              )}
              <div className={cn("flex shrink-0 items-center", open === name && "min-h-9")}>
                {open !== name && (
                  <TooltipButton
                    tooltip={formatMsg("settings.secrets.edit_aria", { name })}
                    side="top"
                  >
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      className="text-muted-foreground hover:text-foreground"
                      aria-label={formatMsg("settings.secrets.edit_aria", { name })}
                      disabled={busy}
                      onClick={() => {
                        setReturned(false);
                        setOpen(name);
                      }}
                    >
                      <PencilSimple className="size-4 group-hover/btn:-rotate-12" aria-hidden />
                    </Button>
                  </TooltipButton>
                )}
                <TooltipButton tooltip={msg("cli_settings.env.remove")} side="top">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                    aria-label={msg("cli_settings.env.remove")}
                    disabled={busy}
                    onClick={() => void remove(name)}
                  >
                    <Trash className="size-4 group-hover/btn:scale-110" aria-hidden />
                  </Button>
                </TooltipButton>
              </div>
            </RemovableRow>
          ))}
        </RowList>
      )}
      {error && (
        <p role="status" className="text-xs text-destructive">
          {error}
        </p>
      )}
      {open !== null && !editing && form}
    </WideSetting>
  );
}

/** The program path and the environment variables, which every CLI has. */
export function SharedRows({
  settings,
  save,
  programPolicy = null,
  envPolicy = null,
}: {
  settings: CliSettings;
  save: SaveSettings;
  /** The organization that locked the program path, or the variables. */
  programPolicy?: ManagedPolicy | null;
  envPolicy?: ManagedPolicy | null;
}) {
  const id = React.useId();
  return (
    <>
      <ManagedSetting policy={programPolicy}>
        <SettingsRow
          icon={Terminal}
          label={msg("cli_settings.program.title")}
          description={msg("cli_settings.program.hint")}
        >
          <div className={CONTROL}>
            <PathField
              id={id}
              label={msg("cli_settings.program.title")}
              saved={settings.program ?? ""}
              found={settings.found_program ?? undefined}
              kind="file"
              commit={(next) => save({ program: next || null })}
            />
          </div>
        </SettingsRow>
      </ManagedSetting>
      <ManagedSetting policy={envPolicy}>
        <EnvRows env={settings.env} save={save} />
      </ManagedSetting>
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
