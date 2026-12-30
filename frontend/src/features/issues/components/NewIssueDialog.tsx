"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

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
import type { NewIssue } from "../types";

const FIELD = "flex flex-col gap-1.5";

export function NewIssueDialog({
  repositories,
  onClose,
  onCreate,
}: {
  repositories: string[];
  onClose: () => void;
  onCreate: (issue: NewIssue) => void;
}) {
  const id = React.useId();
  const [repository, setRepository] = React.useState(repositories[0] ?? "");
  const [title, setTitle] = React.useState("");
  const [body, setBody] = React.useState("");
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg" aria-describedby={undefined}>
        <DialogTitleRow title={msg("issues.new")} />
        <form
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            onCreate({ repository, title: title.trim(), body: body.trim() });
            onClose();
          }}
        >
          {repositories.length > 1 && (
            <div className={FIELD}>
              <Label htmlFor={`${id}-repository`} className="text-xs">
                {msg("issues.repository")}
              </Label>
              <Select value={repository} onValueChange={setRepository}>
                <SelectTrigger id={`${id}-repository`} className="w-full max-lg:min-h-11">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {repositories.map((name) => (
                    <SelectItem key={name} value={name}>
                      <bdi>{name}</bdi>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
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
            <Button type="submit" disabled={!title.trim()}>
              {msg("issues.create")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
