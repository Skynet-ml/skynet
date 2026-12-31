"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { guardOpenChange } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Segmented } from "@/shared/ui/segmented";
import { Bone } from "@/shared/ui/skeleton";
import { BusyLabel } from "@/shared/ui/spinner";

import type { SourceControlApi, SourceControlHost } from "../types";
import { engineCall } from "../lib/client";
import type { RepositoryGitStatus } from "../lib/files-types";
import { engineMsg } from "../lib/text";

type Published = Awaited<ReturnType<SourceControlApi["publish"]>>;
type Visibility = Parameters<SourceControlApi["publish"]>[1]["visibility"];

/** A service that does not say whether an account is signed in can still work, so the try decides. */
const isReady = ({ available, signedIn }: SourceControlHost) => available && signedIn !== false;
const isName = (name: string) => /^[^/\s]+(\/[^/\s]+)+$/.test(name.trim());

/**
 * Makes a repository on a Git service for a local repository without a remote, and pushes the branch.
 *
 * The caller mounts it for each question, so every one starts empty.
 */
export function EnginePublishDialog({
  chatId,
  repository,
  onClose,
}: {
  chatId: string;
  repository: Pick<RepositoryGitStatus, "path" | "name">;
  onClose: () => void;
}) {
  const id = React.useId();
  const { path, name: folder } = repository;
  const [hosts, setHosts] = React.useState<readonly SourceControlHost[] | "failed" | null>(null);
  const [attempt, retry] = React.useReducer((count: number) => count + 1, 0);
  const [picked, setPicked] = React.useState<string | null>(null);
  const [typed, setTyped] = React.useState<string | null>(null);
  const [visibility, setVisibility] = React.useState<Visibility>("private");
  /** The address of the service. Undefined while the engine looks for it. */
  const [address, setAddress] = React.useState<string | null | undefined>();
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState<string | null>(null);
  const [made, setMade] = React.useState<Published | null>(null);

  React.useEffect(() => {
    let live = true;
    setHosts(null);
    engineCall<Awaited<ReturnType<SourceControlApi["discover"]>>>("sourceControl", "discover").then(
      (found) =>
        live &&
        setHosts(
          found.hosts
            .filter((each) => each.offered)
            .sort(
              (a, b) => Number(isReady(b)) - Number(isReady(a)) || a.label.localeCompare(b.label),
            ),
        ),
      () => live && setHosts("failed"),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const ready = Array.isArray(hosts) ? (hosts as readonly SourceControlHost[]).filter(isReady) : [];
  const host = ready.find(({ kind }) => kind === picked) ?? ready[0] ?? null;
  const kind = host?.kind;
  React.useEffect(() => {
    if (!kind) return;
    let live = true;
    setAddress(undefined);
    engineCall<string | null>(
      "sourceControl",
      "publishHost",
      chatId,
      kind,
      ...(path ? [path] : []),
    ).then(
      (found) => live && setAddress(found),
      // The service then uses its own address, and the result shows it.
      () => live && setAddress(null),
    );
    return () => {
      live = false;
    };
  }, [chatId, kind, path]);

  const owner = (host?.accounts.find(({ active }) => active) ?? host?.accounts[0])?.account;
  const name = typed ?? (owner ? `${owner}/${folder.trim().replace(/\s+/g, "-")}` : "");
  const allowed = host !== null && address !== undefined && isName(name) && !busy;

  const publish = async () => {
    if (!allowed) return;
    setBusy(true);
    setFailure(null);
    try {
      setMade(
        await engineCall<Published>("sourceControl", "publish", chatId, {
          kind: host.kind,
          name: name.trim(),
          visibility,
          host: address,
          ...(path ? { repository: path } : {}),
        }),
      );
    } catch (error) {
      setFailure(error instanceof Error ? error.message : "");
    }
    setBusy(false);
  };

  return (
    <Dialog open onOpenChange={guardOpenChange(busy, (open) => !open && onClose())}>
      <DialogContent className="sm:max-w-md">
        <DialogTitleRow
          title={engineMsg("local_engine.git.publish")}
          description={made ? undefined : engineMsg("local_engine.publish.hint")}
        />
        {made ? (
          <div role="status" className="flex flex-col gap-2 text-sm">
            <p>
              {engineMsg("local_engine.publish.done")}{" "}
              {made.pushed
                ? engineMsg("local_engine.publish.pushed", { branch: made.branch })
                : engineMsg("local_engine.publish.not_pushed")}
            </p>
            <a
              href={made.url}
              target="_blank"
              rel="noreferrer"
              className="w-fit underline-offset-2 hover:underline"
            >
              {engineMsg("local_engine.publish.open")}
            </a>
          </div>
        ) : hosts === null ? (
          <SkeletonStatus className="flex flex-col gap-4">
            <Bone className="h-9 w-full" />
            <Bone className="h-9 w-full" />
            <Bone className="h-9 w-full" />
          </SkeletonStatus>
        ) : hosts === "failed" || !host ? (
          <InlineErrorRow
            message={engineMsg(
              hosts === "failed"
                ? "local_engine.publish.load_failed"
                : "local_engine.publish.none_ready",
            )}
            action={
              <RetryIconButton label={engineMsg("local_engine.publish.retry")} onClick={retry} />
            }
          />
        ) : (
          <form
            id={`${id}-form`}
            className="flex flex-col gap-4"
            onSubmit={(event) => {
              event.preventDefault();
              void publish();
            }}
          >
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-service`}>{engineMsg("local_engine.publish.service")}</Label>
              <Select value={host.kind} onValueChange={setPicked} disabled={busy}>
                <SelectTrigger id={`${id}-service`} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {hosts.map((each) => (
                    <SelectItem key={each.kind} value={each.kind} disabled={!isReady(each)}>
                      <bdi>{each.label}</bdi>
                      {!isReady(each) && (
                        <span className="text-xs text-muted-foreground">
                          {engineMsg(
                            each.available
                              ? "local_engine.publish.not_signed_in"
                              : "local_engine.publish.not_installed",
                          )}
                        </span>
                      )}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {address && (
                <p className="text-xs text-muted-foreground">
                  {engineMsg("local_engine.publish.host", { host: address })}
                </p>
              )}
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-name`}>{engineMsg("local_engine.publish.name")}</Label>
              <Input
                id={`${id}-name`}
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                value={name}
                disabled={busy}
                onChange={(event) => setTyped(event.target.value)}
                aria-describedby={`${id}-hint`}
              />
              <p id={`${id}-hint`} className="text-xs text-muted-foreground">
                {engineMsg("local_engine.publish.name_hint")}
              </p>
            </div>
            <Segmented<Visibility>
              label={engineMsg("local_engine.publish.visibility")}
              value={visibility}
              onChange={setVisibility}
              options={[
                { value: "private", label: engineMsg("local_engine.publish.private"), disabled: busy },
                { value: "public", label: engineMsg("local_engine.publish.public"), disabled: busy },
              ]}
            />
            {failure !== null && (
              <p role="alert" className="text-sm break-words text-destructive">
                {engineMsg("local_engine.publish.failed")} {failure && <bdi>{failure}</bdi>}
              </p>
            )}
          </form>
        )}
        <DialogFooter>
          <Button variant={made ? "default" : "outline"} onClick={onClose} disabled={busy}>
            {made ? engineMsg("local_engine.publish.close") : msg("submit.agentic_ide.review.cancel")}
          </Button>
          {!made && host && (
            <Button type="submit" form={`${id}-form`} disabled={!allowed} aria-busy={busy || undefined}>
              <BusyLabel busy={busy} name="engine-publish">
                {engineMsg("local_engine.git.publish")}
              </BusyLabel>
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
