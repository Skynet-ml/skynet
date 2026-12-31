"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { BookmarkSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { MenuChoice } from "@/shared/ui/repo-item";
import {
  readViews,
  sameChoice,
  writeViews,
  type ListChoice,
  type SavedView,
} from "../lib/saved-views";
import { text } from "../text";

/** Keeps the scope, the filters and the order of the list under a name on this device. */
export function SavedViews({
  choice,
  onChoice,
}: {
  choice: ListChoice;
  onChoice: (choice: ListChoice) => void;
}) {
  const [views, setViews] = React.useState<SavedView[]>([]);
  const [usedId, setUsedId] = React.useState<string | null>(null);
  /** The view that gets a name: a new one, or the used one. */
  const [naming, setNaming] = React.useState<"new" | "rename" | null>(null);
  const [name, setName] = React.useState("");
  React.useEffect(() => setViews(readViews()), []);

  const used = views.find((view) => view.id === usedId) ?? null;
  const changed = used !== null && !sameChoice(used.choice, choice);
  const store = (next: SavedView[]): boolean => {
    if (!writeViews(next)) {
      toast.error(text("view_failed"));
      return false;
    }
    setViews(next);
    return true;
  };
  const clean = name.trim();
  const taken = views.some(
    (view) =>
      view.name.toLowerCase() === clean.toLowerCase() &&
      !(naming === "rename" && view.id === usedId),
  );
  const save = () => {
    if (!clean || taken) return;
    if (naming === "rename") {
      if (store(views.map((view) => (view.id === usedId ? { ...view, name: clean } : view))))
        setNaming(null);
      return;
    }
    const view = { id: crypto.randomUUID(), name: clean, choice };
    if (!store([...views, view])) return;
    setUsedId(view.id);
    setNaming(null);
  };

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={text("views")}
            className="max-w-44 text-muted-foreground max-lg:min-h-11"
          >
            <BookmarkSimple />
            {used && (
              <bdi className="truncate">
                {used.name}
                {changed && " *"}
              </bdi>
            )}
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="max-w-72 min-w-44">
          {views.map((view) => (
            <MenuChoice
              key={view.id}
              selected={view.id === usedId}
              onSelect={() => {
                setUsedId(view.id);
                onChoice(view.choice);
              }}
            >
              <bdi className="truncate">{view.name}</bdi>
            </MenuChoice>
          ))}
          {views.length > 0 && <DropdownMenuSeparator />}
          <DropdownMenuItem
            onSelect={() => {
              const suggested = choice.scope === "reviewing" ? text("view_review") : "";
              setName(views.some((view) => view.name === suggested) ? "" : suggested);
              setNaming("new");
            }}
          >
            {text("view_new")}
          </DropdownMenuItem>
          {used && (
            <>
              {changed && (
                <DropdownMenuItem
                  onSelect={() =>
                    store(views.map((view) => (view.id === used.id ? { ...view, choice } : view)))
                  }
                >
                  {text("view_update")}
                </DropdownMenuItem>
              )}
              <DropdownMenuItem
                onSelect={() => {
                  setName(used.name);
                  setNaming("rename");
                }}
              >
                {text("view_rename")}
              </DropdownMenuItem>
              <DropdownMenuItem
                onSelect={() => {
                  if (store(views.filter((view) => view.id !== used.id))) setUsedId(null);
                }}
              >
                {text("view_delete")}
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      <ConfirmDialog
        open={naming !== null}
        onOpenChange={(open) => !open && setNaming(null)}
        title={text(naming === "rename" ? "view_rename" : "view_new")}
        confirmLabel={msg("issues.save")}
        cancelLabel={text("cancel")}
        confirmDisabled={!clean || taken}
        onConfirm={save}
      >
        <div className="flex flex-col gap-1.5">
          <Input
            dir="auto"
            autoFocus
            aria-label={text("view_name")}
            placeholder={text("view_name")}
            value={name}
            className="max-lg:min-h-11"
            onChange={(event) => setName(event.target.value)}
            onKeyDown={(event) => event.key === "Enter" && save()}
          />
          {taken && (
            <p role="alert" className="text-xs text-[var(--danger)]">
              {text("view_taken")}
            </p>
          )}
        </div>
      </ConfirmDialog>
    </>
  );
}
