"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  ApiError,
  deleteSavedSecret,
  listSavedSecrets,
  saveSecret,
  type SavedSecret,
} from "@/shared/lib/api";
import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import { timedRead, useFirstLoadWait } from "@/shared/hooks/use-first-load-wait";
import { formatMsg, msg } from "@/shared/lib/messages";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { isSecretHost, MAX_SECRET_HOSTS, parseSecretHosts } from "@/shared/lib/secret-hosts";
import {
  cancelDelete,
  deleteWithUndo,
  isDeleteHeld,
  saveOverDelete,
  useHeldDeletes,
} from "@/shared/ui/undo-delete";
import { EmptyState } from "@/shared/ui/empty-state";
import { FieldMessage } from "@/shared/ui/field-error";
import { LoadingArea } from "@/shared/ui/loading-area";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { Info, Key, PencilSimple, Plus, Trash } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { SettingsHeading } from "@/shared/ui/settings-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { cn } from "@/shared/lib/utils";

import { SECRET_NAME, secretNameFromSearch, withoutSecretParam } from "../lib/secret-prefill";

// The list holds names and approved hosts only; a saved value never comes back from the server.
const SECRETS_KEY = "settings:secrets";
const readSecrets = timedRead(SECRETS_KEY, () => listSavedSecrets());

/** A secret saved again keeps its id, so the time of the save tells the two apart. */
const heldId = (secret: SavedSecret) => `secret:${secret.id}:${secret.updated_at}`;

/** The list while it loads: bones in the shape of a row. */
function SecretsSkeleton({ rows }: { rows: number }) {
  return (
    <div role="status">
      <span className="sr-only">{msg("share.loading")}</span>
      <ul
        aria-hidden="true"
        className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50 empty:hidden"
      >
        {Array.from({ length: rows }, (_, row) => (
          <li key={row} className="flex items-center justify-between gap-3 px-3 py-2">
            <div className="flex min-w-0 flex-1 flex-col">
              <Skeleton width="40%" height={14} containerClassName="flex h-5 items-center" />
              <Skeleton width="65%" height={12} containerClassName="flex h-4 items-center" />
            </div>
            <div className="flex shrink-0 items-center">
              <IconButtonBone />
              <IconButtonBone />
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Start the saved secrets read before the tab opens, so the tab shows the list at once. */
export function prefetchSavedSecrets(): void {
  void prefetchResource(SECRETS_KEY, readSecrets).catch(() => undefined);
}

/**
 * Settings → Secrets: the secrets saved on the account, by name, with a form
 * to save or replace one (SKY-641). A remote MCP `request_secret` link fills
 * in the name. A saved value never comes back from the server, so the list
 * shows names and approved hosts only. A run sends a secret only to its
 * approved hosts, and the server enforces them. A secret with a header is a
 * network secret: only web chats use it, and no sandbox ever holds its value.
 */
export function SavedSecretsSection() {
  const {
    data,
    failed: loadFailed,
    loading,
    reload: load,
  } = useCachedResource(SECRETS_KEY, readSecrets);
  const held = useHeldDeletes();
  const secrets = data?.secrets.filter((secret) => !held.has(heldId(secret))) ?? null;
  useRememberedCount(SECRETS_KEY, secrets && !loadFailed ? secrets.length : null);
  const firstLoad = secrets === null && !loadFailed;
  const wait = useFirstLoadWait(SECRETS_KEY, firstLoad, loadFailed);
  const bones = useSkeletonRows(SECRETS_KEY, 50, 2);
  const [name, setName] = React.useState("");
  const [value, setValue] = React.useState("");
  const [host, setHost] = React.useState("");
  const [header, setHeader] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [notice, setNotice] = React.useState<string | null>(null);
  // The saved secret that the form replaces; its value never comes back, so the user types a new one.
  const [editing, setEditing] = React.useState<SavedSecret | null>(null);
  // The form shows only after "Add secret", an edit, or a request_secret link.
  const [formOpen, setFormOpen] = React.useState(false);
  // A popover, not a tooltip: a tooltip never opens on touch, and a click closes it.
  const [hostInfoOpen, setHostInfoOpen] = React.useState(false);
  // A click pins the hint, so the mouse can leave the button and the hint stays.
  const hostInfoPinned = React.useRef(false);
  const setHostInfo = (open: boolean) => {
    hostInfoPinned.current = false;
    setHostInfoOpen(open);
  };
  const sectionRef = React.useRef<HTMLElement>(null);
  const valueRef = React.useRef<HTMLInputElement>(null);

  React.useEffect(() => {
    const prefill = secretNameFromSearch(window.location.search);
    if (!prefill) return;
    setName(prefill);
    setFormOpen(true);
    window.history.replaceState(window.history.state, "", withoutSecretParam(window.location.href));
    sectionRef.current?.scrollIntoView({ block: "center" });
  }, []);

  // The value field mounts with the form, so focus it once the form opens.
  React.useEffect(() => {
    if (formOpen) valueRef.current?.focus();
  }, [formOpen, editing]);

  const validName = SECRET_NAME.test(name);
  const hosts = parseSecretHosts(host);
  // The hosts are optional (SKY-994): a secret with no host reaches a run only
  // as an environment variable.
  const validHost = hosts.length <= MAX_SECRET_HOSTS && hosts.every(isSecretHost);
  // The reason waits until the user leaves the field or presses Enter, so it does not move the
  // form at each key.
  const [hostLeft, setHostLeft] = React.useState(false);
  const [nameLeft, setNameLeft] = React.useState(false);
  React.useEffect(() => {
    setHostLeft(false);
    setNameLeft(false);
  }, [formOpen, editing]);
  const showHostReason = hostLeft && !validHost;
  const showNameReason = nameLeft && name !== "" && !validName;
  const leave = (setLeft: (left: boolean) => void) => {
    // A press on Cancel also leaves the field. The reason waits for the end of the click, or it
    // moves the button away from the pointer and the click is lost.
    if (!document.querySelector(":active")) setLeft(true);
    else {
      window.addEventListener("mouseup", () => setTimeout(() => setLeft(true)), {
        once: true,
        capture: true,
      });
    }
  };
  // Saving again keeps the header of the name; an edit showed it in the form.
  const sentHeader =
    header.trim() ||
    (editing?.name === name ? "" : secrets?.find((secret) => secret.name === name)?.header) ||
    undefined;

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!validName || !value || !validHost) return;
    setBusy(true);
    setNotice(null);
    // Saving again keeps the hosts already approved for the name and adds these.
    // An edit showed every approved host in the form, so the typed list replaces them.
    const approved =
      editing?.name === name
        ? []
        : (secrets?.find((secret) => secret.name === name)?.allowed_hosts ?? []);
    const replaced = data?.secrets.find((secret) => secret.name === name);
    try {
      await saveOverDelete(replaced && heldId(replaced), () =>
        saveSecret(name, value, [...new Set([...approved, ...hosts])], sentHeader),
      );
      clearForm();
      toast.success(msg("settings.secrets.saved"));
      load();
    } catch (error) {
      // The server's error text stays out of the page; it may name the input.
      // The two rules of a network secret have fixed texts, so they can show.
      const rule = error instanceof ApiError && error.code?.startsWith("secrets.network_");
      setNotice(rule ? error.message : msg("settings.secrets.save_failed"));
    } finally {
      setBusy(false);
    }
  };

  const clearForm = () => {
    setNotice(null);
    setValue("");
    setName("");
    setHost("");
    setHeader("");
    setEditing(null);
    setFormOpen(false);
  };

  const edit = (secret: SavedSecret) => {
    setNotice(null);
    setEditing(secret);
    setName(secret.name);
    setHost((secret.allowed_hosts ?? []).join(", "));
    setHeader(secret.header ?? "");
    setValue("");
    setFormOpen(true);
  };

  const add = () => {
    setNotice(null);
    setEditing(null);
    setName("");
    setHost("");
    setHeader("");
    setValue("");
    setFormOpen(true);
  };

  const remove = (secret: SavedSecret, event: React.MouseEvent<HTMLElement>) => {
    setNotice(null);
    const label = event.currentTarget.getAttribute("aria-label");
    const row = event.currentTarget.closest("li");
    const near = row?.nextElementSibling ?? row?.previousElementSibling;
    deleteWithUndo({
      id: heldId(secret),
      message: formatMsg("settings.secrets.delete_undo", { name: secret.name }),
      failed: msg("settings.secrets.delete_failed"),
      send: async () => {
        const now = (await listSavedSecrets()).secrets.find(({ id }) => id === secret.id);
        if (!isDeleteHeld(heldId(secret))) return;
        // Saved again meanwhile, for example from a chat: the new value stays.
        if (now && heldId(now) !== heldId(secret)) cancelDelete(heldId(secret));
        else if (now) await deleteSavedSecret(secret.id);
        await prefetchResource(SECRETS_KEY, readSecrets, true).catch(() => undefined);
      },
      event,
      focusAfter: () => {
        const buttons = [...(sectionRef.current?.querySelectorAll("button") ?? [])];
        // After Undo the row is back; else the next row, or "Add secret" when the list is empty.
        const target =
          buttons.find((button) => button.getAttribute("aria-label") === label) ??
          buttons.findLast((button) => near?.contains(button)) ??
          buttons.at(-1);
        target?.focus();
      },
    });
  };

  const emptyState = (
    <EmptyState
      icon={Key}
      iconWrap="tile"
      title={msg("settings.secrets.empty")}
      description={msg("settings.secrets.empty_description")}
      action={{ label: msg("settings.secrets.add"), onClick: add, icon: Plus }}
    />
  );

  return (
    <section ref={sectionRef} data-setup="saved-secrets" className="flex flex-col gap-2.5">
      <div className="flex min-h-8 items-center justify-between gap-2">
        <SettingsHeading icon={Key}>{msg("settings.secrets.title")}</SettingsHeading>
        {/* The empty state has its own Add button, but the error text replaces it. */}
        {!formOpen && (loadFailed || (secrets ? secrets.length : bones) !== 0) && (
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            onClick={add}
            aria-label={msg("settings.secrets.add")}
          >
            <Plus aria-hidden="true" />
          </Button>
        )}
      </div>

      {loadFailed ? (
        <InlineErrorRow
          message={msg("settings.secrets.load_failed")}
          className="items-center py-2"
          action={
            <RetryIconButton label={msg("settings.retry")} onClick={load} loading={loading} />
          }
        />
      ) : secrets === null ? (
        <LoadingArea wait={wait}>
          <SecretsSkeleton rows={bones} />
          {/* The last list was empty: hold the place of the empty state. */}
          {bones === 0 && !formOpen && (
            <div aria-hidden="true" className="invisible">
              {emptyState}
            </div>
          )}
        </LoadingArea>
      ) : secrets.length === 0 ? (
        formOpen ? null : emptyState
      ) : (
        <RowList className="flex flex-col divide-y divide-border/50 rounded-lg border border-border/50">
          {secrets.map((secret) => (
            <RemovableRow
              key={secret.id}
              className={cn(
                "flex items-center justify-between gap-3 px-3 py-2 transition-colors duration-200 motion-reduce:transition-none",
                editing?.id === secret.id && "bg-muted/60",
              )}
            >
              <div className="flex min-w-0 flex-col">
                <code dir="ltr" className="truncate font-mono text-sm">
                  {secret.name}
                </code>
                <span className="text-xs text-muted-foreground">
                  {secret.allowed_hosts?.length ? (
                    <bdi dir="ltr">
                      {secret.header ? `${secret.header} → ` : ""}
                      {secret.allowed_hosts.join(", ")}
                    </bdi>
                  ) : (
                    msg("settings.secrets.no_host")
                  )}
                </span>
              </div>
              <div className="flex shrink-0 items-center">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className="text-muted-foreground hover:text-foreground"
                  onClick={() => edit(secret)}
                  aria-label={formatMsg("settings.secrets.edit_aria", { name: secret.name })}
                  aria-pressed={editing?.id === secret.id}
                >
                  <PencilSimple aria-hidden="true" className="group-hover/btn:-rotate-12" />
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  onClick={(event) => remove(secret, event)}
                  aria-label={formatMsg("settings.secrets.delete_aria", { name: secret.name })}
                  className="size-8 text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                >
                  <Trash aria-hidden="true" />
                </Button>
              </div>
            </RemovableRow>
          ))}
        </RowList>
      )}

      {notice && (
        <p role="status" className="text-xs text-destructive">
          {notice}
        </p>
      )}

      {formOpen && (
        <form
          // A new key per edited secret replays the open animation when the edit moves to another row.
          key={editing?.id ?? "new"}
          onSubmit={save}
          autoComplete="off"
          className="flex flex-col gap-2 rounded-lg border border-border/50 p-3 animate-in fade-in-0 slide-in-from-top-1 duration-200 motion-reduce:animate-none"
        >
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="flex flex-col gap-1">
              <Label htmlFor="saved-secret-name">{msg("settings.secrets.name_label")}</Label>
              <Input
                id="saved-secret-name"
                dir="ltr"
                spellCheck={false}
                value={name}
                onChange={(event) => {
                  // A pasted name can bring spaces around it.
                  setName(event.target.value.trim());
                  if (validName) setNameLeft(false);
                }}
                onBlur={() => leave(setNameLeft)}
                onKeyDown={(event) => event.key === "Enter" && setNameLeft(true)}
                aria-invalid={showNameReason || undefined}
                aria-describedby={showNameReason ? "saved-secret-name-reason" : undefined}
                placeholder="MAPS_KEY"
                data-tab-fill
                className="font-mono"
              />
              {showNameReason && (
                <FieldMessage
                  id="saved-secret-name-reason"
                  message={msg("submit.blackbox.repo.validation.secret_name")}
                />
              )}
            </div>
            <div className="flex flex-col gap-1">
              <Label htmlFor="saved-secret-value">{msg("settings.secrets.value_label")}</Label>
              <Input
                id="saved-secret-value"
                ref={valueRef}
                type="password"
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                value={value}
                onChange={(event) => setValue(event.target.value)}
                className="font-mono"
              />
            </div>
          </div>
          <div className="flex flex-col gap-1">
            <div className="flex items-center gap-1">
              <Label htmlFor="saved-secret-host">{msg("settings.secrets.host_label")}</Label>
              <Popover open={hostInfoOpen} onOpenChange={setHostInfo}>
                <PopoverTrigger asChild>
                  <button
                    type="button"
                    aria-label={msg("settings.secrets.host_info")}
                    onPointerEnter={(event) =>
                      event.pointerType === "mouse" && setHostInfoOpen(true)
                    }
                    onPointerLeave={(event) =>
                      event.pointerType === "mouse" &&
                      !hostInfoPinned.current &&
                      setHostInfoOpen(false)
                    }
                    // A click (mouse, touch or keyboard) toggles the pin. A click after a hover pins the open hint.
                    onClick={(event) => {
                      event.preventDefault();
                      const pin = !hostInfoPinned.current;
                      hostInfoPinned.current = pin;
                      setHostInfoOpen(pin);
                    }}
                    className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 -my-[5px] inline-flex size-[24px] items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 ease-out hover:bg-accent hover:text-foreground motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <Info className="size-3.5" aria-hidden="true" />
                  </button>
                </PopoverTrigger>
                <PopoverContent
                  side="top"
                  onOpenAutoFocus={(event) => event.preventDefault()}
                  // A hover close must not move focus to the button while the user types in a field.
                  onCloseAutoFocus={(event) => event.preventDefault()}
                  className="w-fit max-w-60 rounded-lg border-border bg-card px-2.5 py-1.5 text-xs font-medium text-pretty"
                >
                  {msg("settings.secrets.host_hint")}
                </PopoverContent>
              </Popover>
            </div>
            <Input
              id="saved-secret-host"
              dir="ltr"
              spellCheck={false}
              value={host}
              onChange={(event) => {
                setHost(event.target.value);
                if (validHost) setHostLeft(false);
              }}
              onBlur={() => leave(setHostLeft)}
              onKeyDown={(event) => event.key === "Enter" && setHostLeft(true)}
              aria-invalid={showHostReason || undefined}
              aria-describedby="saved-secret-host-hint"
              placeholder="maps.googleapis.com"
              data-tab-fill
              className="font-mono"
            />
            {showHostReason ? (
              <FieldMessage
                id="saved-secret-host-hint"
                message={msg("settings.secrets.host_hint")}
              />
            ) : (
              <span id="saved-secret-host-hint" className="sr-only">
                {msg("settings.secrets.host_hint")}
              </span>
            )}
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="saved-secret-header">{msg("settings.secrets.header_label")}</Label>
            <Input
              id="saved-secret-header"
              dir="ltr"
              maxLength={100}
              spellCheck={false}
              value={header}
              onChange={(event) => setHeader(event.target.value)}
              aria-describedby="saved-secret-header-hint"
              placeholder="Authorization"
              data-tab-fill
              className="font-mono"
            />
            <p id="saved-secret-header-hint" className="text-xs text-muted-foreground">
              {msg("settings.secrets.header_hint")}
            </p>
          </div>
          <div className="flex items-center justify-end gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={clearForm}>
              {msg(editing ? "settings.secrets.cancel_edit" : "settings.secrets.cancel")}
            </Button>
            <Button
              type="submit"
              size="sm"
              disabled={busy || !validName || !value || !validHost}
              aria-busy={busy || undefined}
            >
              {busy && <Spinner name="secret-save" idle={null} />}
              {msg("settings.secrets.save")}
            </Button>
          </div>
        </form>
      )}
    </section>
  );
}
