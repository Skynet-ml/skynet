"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import type { IssueTemplates } from "@/features/local-engine/types";
import { ArrowSquareOut } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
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
import { Textarea } from "@/shared/ui/primitives/textarea";
import { useTemplates } from "../hooks/use-templates";
import { placeName } from "../lib/place-name";
import type { IssuePlace, NewIssue } from "../types";

const FIELD = "flex flex-col gap-1.5";
const NO_TEMPLATE = "none";

type Template = IssueTemplates["templates"][number];

/** What the user wrote stays. Only an empty field, or the text of the last template, changes. */
const filled = (now: string, last = "", next = "") => (!now.trim() || now === last ? next : now);

export function NewIssueDialog({
  repositories,
  onClose,
  onCreate,
}: {
  repositories: readonly IssuePlace[];
  onClose: () => void;
  /** Tells whether the tracker made the issue. The text stays here when it did not. */
  onCreate: (issue: NewIssue) => Promise<boolean>;
}) {
  const id = React.useId();
  const [repository, setRepository] = React.useState(repositories[0]?.id ?? "");
  const [title, setTitle] = React.useState("");
  const [body, setBody] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const [template, setTemplate] = React.useState<Template | null>(null);
  const { templates, failed, retry } = useTemplates(repository);
  const mustChoose = templates?.blank === false && !template;
  const choose = (next: Template | null) => {
    setTitle(filled(title, template?.title, next?.title));
    setBody(filled(body, template?.body, next?.body));
    setTemplate(next);
  };
  const send = async () => {
    setSending(true);
    const { labels, assignees } = template ?? {};
    const issue = { repository, title: title.trim(), body: body.trim() };
    if (await onCreate({ ...issue, ...(template && { labels, assignees }) })) onClose();
    else setSending(false);
  };
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg" aria-describedby={undefined}>
        <DialogTitleRow title={msg("issues.new")} />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void send();
          }}
        >
          {repositories.length > 1 && (
            <div className={FIELD}>
              <Label htmlFor={`${id}-repository`} className="text-xs">
                {msg("issues.repository")}
              </Label>
              <Select
                value={repository}
                onValueChange={(next) => {
                  choose(null);
                  setRepository(next);
                }}
              >
                <SelectTrigger id={`${id}-repository`} className="w-full max-lg:min-h-11">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {repositories.map((place) => (
                    <SelectItem key={place.id} value={place.id}>
                      <bdi>{placeName(place, repositories)}</bdi>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          {failed && (
            <InlineErrorRow
              message={msg("issues.template.failed")}
              className="items-center py-2"
              action={<RetryIconButton label={msg("issues.retry")} onClick={retry} />}
            />
          )}
          {templates && templates.templates.length > 0 && (
            <div className={FIELD}>
              <Label htmlFor={`${id}-template`} className="text-xs">
                {msg("issues.template.label")}
              </Label>
              <Select
                value={template?.key ?? (templates.blank ? NO_TEMPLATE : "")}
                onValueChange={(key) =>
                  choose(templates.templates.find((one) => one.key === key) ?? null)
                }
              >
                <SelectTrigger id={`${id}-template`} className="w-full max-lg:min-h-11">
                  <SelectValue placeholder={msg("issues.template.choose")} />
                </SelectTrigger>
                <SelectContent>
                  {templates.blank && (
                    <SelectItem value={NO_TEMPLATE}>{msg("issues.template.none")}</SelectItem>
                  )}
                  {templates.templates.map(({ key, name }) => (
                    <SelectItem key={key} value={key}>
                      <bdi>{name}</bdi>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {template?.about && (
                <p dir="auto" className="text-xs text-muted-foreground">
                  {template.about}
                </p>
              )}
            </div>
          )}
          {templates && templates.links.length > 0 && (
            <div className={FIELD}>
              <span className="text-xs font-medium">{msg("issues.template.links")}</span>
              <ul className="flex flex-wrap gap-x-4 gap-y-1">
                {templates.links.map(({ name, about, url }) => (
                  <li key={url}>
                    <a
                      href={url}
                      target="_blank"
                      rel="noreferrer noopener"
                      title={about || undefined}
                      className="inline-flex items-center gap-1 rounded-sm text-sm text-primary underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-lg:min-h-11"
                    >
                      <bdi>{name}</bdi>
                      <ArrowSquareOut aria-hidden className="size-3.5" />
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className={FIELD}>
            <Label htmlFor={`${id}-title`} className="text-xs">
              {msg("issues.name")}
            </Label>
            <Input
              id={`${id}-title`}
              dir="auto"
              autoFocus
              autoComplete="off"
              value={title}
              className="max-lg:min-h-11"
              onChange={(event) => setTitle(event.target.value)}
            />
          </div>
          <div className={FIELD}>
            <Label htmlFor={`${id}-body`} className="text-xs">
              {msg("issues.description")}
            </Label>
            <Textarea
              id={`${id}-body`}
              dir="auto"
              rows={6}
              value={body}
              onChange={(event) => setBody(event.target.value)}
            />
          </div>
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={onClose}>
              {msg("issues.cancel")}
            </Button>
            <Button type="submit" disabled={sending || mustChoose || !title.trim()}>
              {msg("issues.create")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
