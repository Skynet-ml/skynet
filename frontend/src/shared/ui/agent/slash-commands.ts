// The chat's slash commands. Only React types and the effort rules here, so
// `node --test` covers them.
//
// Every agent runs on the Pi harness (SKY-327), one RPC process per turn. Pi
// runs its built-in commands only in its own terminal UI, so the composer
// runs the ones that fit a hosted chat itself, on the controls the chat
// already has (SKY-604).

import type { ComponentType, ReactNode } from "react";
import { effortsFor } from "@/shared/lib/model-efforts";
import type { CatalogModel } from "@/shared/types/api";

/** One value a command's argument may take. */
export interface SlashOption {
  value: string;
  label: string;
  /** Shown before the label, e.g. a model's provider logo. */
  icon?: ReactNode;
}

/** A slash command the composer offers. */
export interface SlashCommand {
  /** The name after the slash, as Pi spells it. */
  name: string;
  /**
   * Other names a typed call matches, e.g. Pi's "/session" for "/chat". The
   * menu lists only `name`, so one command never shows twice.
   */
  aliases?: readonly string[];
  description: string;
  /** Shown after the name in the menu, e.g. "<model>"; absent when the command takes no argument. */
  argHint?: string;
  /** The values the argument may take; the menu lists them after "/name ". */
  options?: readonly SlashOption[];
  /** The option in use now; the menu marks it with a check. */
  current?: string;
  /** Shown before the name in the menu. */
  icon?: ComponentType<{ className?: string }>;
  /**
   * The chat opens a picker it already has for this command (the model
   * menu), so a pick from the menu runs the command with no argument.
   */
  picker?: boolean;
  /**
   * The command needs typed text (a chat name), so a pick from the menu
   * fills the draft with "/name " instead of running it.
   */
  needsText?: boolean;
  /**
   * Left out of the menu because the chat cannot run it now (a model without
   * effort levels, a chat not saved yet). A typed call still matches, so the
   * composer shows an error and does not send it to the agent as text.
   */
  hidden?: boolean;
  /**
   * The option values are ids the rows do not show (message indexes), so the
   * menu filter and typed text match only labels. A menu pick sends the value.
   */
  labelsOnly?: boolean;
  /** The CLI that the command belongs to. The menu shows these rows last, under this name. */
  cli?: string;
  /** The CLI runs the command, so the draft goes out as a message. */
  send?: boolean;
  /** The control of this app that runs a CLI's command; its `name` stays as the CLI spells it. */
  as?: string;
  /**
   * The chat's CLI has a command of this name too, so a call matches with any text and with
   * attachments. As a message, it would run the CLI's command.
   */
  claimed?: boolean;
  /** The command only turns a setting on, so the text after it goes out as a message. */
  prefix?: boolean;
  /** Why the command cannot run here. A typed call shows it and keeps the draft. */
  notice?: string;
}

/** What the slash menu lists for a draft. */
export type SlashMenu =
  | { kind: "commands"; items: readonly SlashCommand[] }
  | { kind: "options"; command: SlashCommand; items: readonly SlashOption[] };

const CALL = /^\/(\S+)(?:\s+([\s\S]*))?$/;

/**
 * The command a draft calls and its argument, or `null` when the draft does
 * not start with the name of an offered command. Other text that starts with
 * a slash (a path, say) stays a normal message. A command that takes no
 * argument matches only alone, as in Pi's terminal, so "/new idea" is a message.
 * A CLI's command that this app runs or refuses, by the CLI's name or by the
 * same name of this app (`claimed`), matches with any text: the CLI must never get it as a message. One that the CLI runs (`send`) is a message.
 */
export function parseSlashCommand(
  text: string,
  commands: readonly SlashCommand[],
): { command: SlashCommand; arg: string } | null {
  const match = CALL.exec(text.trim());
  if (!match) return null;
  const command = findCommand(commands, match[1]!.toLowerCase());
  if (!command) return null;
  const arg = (match[2] ?? "").trim();
  return arg && !command.argHint && !command.cli && !command.claimed ? null : { command, arg };
}

/** The command a typed name calls, by its name or one of its aliases. */
function findCommand(commands: readonly SlashCommand[], name: string): SlashCommand | undefined {
  return commands.find((c) => !c.send && calls(c, name));
}

function calls(command: SlashCommand, name: string): boolean {
  return command.name === name || !!command.aliases?.includes(name);
}

/** The command of the chat's CLI that a draft sends as a message, by its first word. */
export function sentCommand(
  text: string,
  commands: readonly SlashCommand[],
): SlashCommand | undefined {
  const name = CALL.exec(text.trim())?.[1];
  if (!name) return undefined;
  const sent = commands.filter((c) => c.send);
  // As the backend: the exact name first, then the same letters in another case.
  return (
    sent.find((c) => calls(c, name)) ??
    sent.find((c) =>
      [c.name, ...(c.aliases ?? [])].some((n) => n.toLowerCase() === name.toLowerCase()),
    )
  );
}

/**
 * The commands while the chat is rewound to a message: a command that went to the CLI goes there
 * again, not to this app's command of the same name.
 */
export function againCommands(commands: readonly SlashCommand[], sentText: string): SlashCommand[] {
  const command = sentCommand(sentText, commands);
  const names = command ? [command.name, ...(command.aliases ?? [])] : [];
  return commands.filter(
    (c) => c.send || !names.some((name) => name === c.name || c.aliases?.includes(name)),
  );
}

/** The names that the menu finds a CLI's command by. Its aliases count, as they have no other row. */
function menuNames(command: SlashCommand): string[] {
  // An agent can list a skill as "$name".
  return [command.name, ...(command.aliases ?? [])].map((n) => n.replace(/^\$/, "").toLowerCase());
}

/** Whether the menu lists a command for the typed start of a name. */
function startsWith(command: SlashCommand, typed: string): boolean {
  if (!command.cli) return command.name.startsWith(typed);
  return menuNames(command).some((name) => name.startsWith(typed));
}

/**
 * How many characters at the start of a draft the composer marks as a
 * command: "/name" when the draft runs as an offered command, else 0. Text
 * before the slash (a space, say) gets no mark, so the mark always lines up
 * with the typed text.
 */
export function slashTokenLength(text: string, commands: readonly SlashCommand[]): number {
  // A hidden command still matches, but it only shows an error, so it gets no mark.
  const parsed = text.startsWith("/") ? parseSlashCommand(text, commands) : null;
  if (!(parsed && !parsed.command.hidden) && !(text.startsWith("/") && sentCommand(text, commands)))
    return 0;
  return /^\/\S+/.exec(text)![0].length;
}

/**
 * The menu for a one-line draft that starts with a slash: the commands whose
 * name starts with what was typed, or, after a command with options and a
 * space, the options that contain the typed argument. The option the
 * argument names exactly comes first, so Enter picks what resolveSlashOption
 * would. `null` hides the menu.
 */
export function slashMenu(text: string, commands: readonly SlashCommand[]): SlashMenu | null {
  if (!text.startsWith("/") || text.includes("\n")) return null;
  const space = text.search(/\s/);
  if (space < 0) {
    const typed = text.slice(1).toLowerCase();
    const items = commands.filter((c) => !c.hidden && startsWith(c, typed));
    return items.length ? { kind: "commands", items } : null;
  }
  const command = findCommand(commands, text.slice(1, space).toLowerCase());
  if (!command?.options?.length || command.hidden) return null;
  const menu = optionsMenu(command, text.slice(space));
  // An empty labelsOnly menu stays open, so its no-match line shows that the
  // typed text names no row, and Enter does not send it.
  return menu.items.length || command.labelsOnly ? menu : null;
}

/**
 * The options of `command` that contain `typed`, for the menu after
 * "/name " or for the picker a menu pick opens. The option that `typed`
 * names exactly comes first, so Enter picks what resolveSlashOption would.
 * With `labelsOnly` the values stay hidden, so only labels match and rank.
 * The list can be empty.
 */
export function optionsMenu(command: SlashCommand, typed: string): SlashMenu {
  const query = squash(typed);
  const items = (command.options ?? []).filter((o) => optionMatches(o, query, command.labelsOnly));
  const exact = command.labelsOnly
    ? items.find((o) => o.label.toLowerCase() === query)?.value
    : resolveSlashOption(query, items);
  const first = items.findIndex((o) => o.value === exact);
  if (first > 0) items.unshift(...items.splice(first, 1));
  return { kind: "options", command, items };
}

/** Typed text as labels hold it: lower case, with runs of whitespace as one space (fork labels collapse them). */
function squash(text: string): string {
  return text.trim().replace(/\s+/g, " ").toLowerCase();
}

function optionMatches(option: SlashOption, typed: string, labelsOnly = false): boolean {
  return (
    (!labelsOnly && option.value.toLowerCase().includes(typed)) ||
    option.label.toLowerCase().includes(typed)
  );
}

/**
 * The option an argument names: an exact value, else an exact label, else
 * the only option that contains it. Case does not matter. `null` when it
 * names none or more than one. With `labelsOnly`, only labels match: the user
 * never sees the values, so a typed digit must not pick a hidden one.
 */
export function resolveSlashOption(
  arg: string,
  options: readonly SlashOption[],
  labelsOnly = false,
): string | null {
  const typed = squash(arg);
  if (!typed) return null;
  const exact =
    (labelsOnly ? undefined : options.find((o) => o.value.toLowerCase() === typed)) ??
    options.find((o) => o.label.toLowerCase() === typed);
  if (exact) return exact.value;
  const partial = options.filter((o) => optionMatches(o, typed, labelsOnly));
  return partial.length === 1 ? partial[0]!.value : null;
}

/**
 * The value a labelsOnly command runs with, or null when typed text names no
 * row. A menu pick sends its row's value, because two rows can share a label
 * (two "hi" messages). Typed text matches labels only: the values are hidden.
 */
export function labelsOnlyValue(
  command: SlashCommand,
  arg: string,
  fromMenu: boolean,
): string | null {
  return fromMenu ? arg : resolveSlashOption(arg, command.options ?? [], true);
}

/**
 * What Enter or a click on a menu row does: run the command (or the picked
 * option), open the command's options in the menu, or fill the draft for a
 * command that needs typed text.
 */
export function slashPickAction(menu: SlashMenu, index: number): "run" | "options" | "fill" {
  if (menu.kind === "options") return "run";
  const command = menu.items[index];
  if (command?.options?.length && !command.picker) return "options";
  return command?.needsText || command?.send ? "fill" : "run";
}

/** A menu row as the highlight sees it. */
export interface HighlightRow {
  /** Names the item, not its place, so new rows do not change it. */
  key: string;
  /** The typed text is the whole name of the item. */
  exact: boolean;
}

/** The highlighted item of an open menu. */
export interface Highlight {
  menu: string;
  query: string;
  key: string;
  /** The user chose the item with an arrow key or the pointer. */
  moved: boolean;
}

/**
 * The highlight for the rows that show now. New rows keep it on its item, unless the text names
 * another item in full and the user did not move it. Typed text keeps it only when the user moved it
 * and the text does not name another item in full. In all other cases (another menu, an item that is
 * gone) it goes to the item that the text names, else the first row.
 */
export function nextHighlight(
  prev: Highlight | null,
  menu: string,
  query: string,
  rows: readonly HighlightRow[],
): Highlight | null {
  if (!rows.length) return null;
  const held = prev?.menu === menu ? rows.find((row) => row.key === prev.key) : undefined;
  const named = rows.find((row) => row.exact);
  const stays = held?.exact || !named;
  if (prev && held && prev.query === query && (prev.moved || stays)) return prev;
  if (prev?.moved && held && stays) return { ...prev, query };
  return { menu, query, key: (named ?? rows[0]!).key, moved: false };
}

/** The key of a command row. A command of this app and one of the CLI can share a name. */
export const commandKey = (command: SlashCommand) =>
  command.cli ? `${command.cli}/${command.name}` : command.name;

/** The rows of a menu for the highlight; `typed` is the "/name" or the text that filters the options. */
export function slashRows(menu: SlashMenu, typed: string): HighlightRow[] {
  const query = squash(typed);
  if (menu.kind === "commands") {
    const isNamed = (c: SlashCommand) => `/${c.name.toLowerCase()}` === query;
    const named = menu.items.some(isNamed);
    return menu.items.map((c) => ({
      key: commandKey(c),
      // As the menu: an alias counts only for a CLI's command, and an exact name wins over it.
      exact: named ? isNamed(c) : !!c.cli && menuNames(c).some((name) => `/${name}` === query),
    }));
  }
  return menu.items.map((o) => ({
    key: o.value,
    exact:
      o.label.toLowerCase() === query ||
      (!menu.command.labelsOnly && o.value.toLowerCase() === query),
  }));
}

/** The menu row a key moves the highlight to, wrapping at both ends; `undefined` for other keys. */
export function stepSlashMenu(index: number, count: number, key: string): number | undefined {
  if (count < 1) return undefined;
  if (key === "ArrowDown") return (index + 1) % count;
  if (key === "ArrowUp") return (index - 1 + count) % count;
  return undefined;
}

/**
 * The draft after the user picks a menu row: a command's name with a space
 * when it takes an argument, or the command with the picked option.
 */
export function completeSlash(menu: SlashMenu, index: number): string {
  if (menu.kind === "options") return `/${menu.command.name} ${menu.items[index]!.value}`;
  const command = menu.items[index]!;
  // The space closes the menu, so the next Enter sends a CLI's command.
  return command.argHint || command.send ? `/${command.name} ` : `/${command.name}`;
}

/** The models /model and /thinking read, by the model menu's rule: every available model. */
export function slashModels(models: readonly CatalogModel[]): CatalogModel[] {
  return models.filter((m) => m.available !== false);
}

/** The levels /thinking offers for a model: the model menu's slider levels, without "none". */
export function slashEfforts(model: string | null, models: readonly CatalogModel[]): string[] {
  if (!models.find((m) => m.value === model)?.supports_thinking) return [];
  return effortsFor(model, models).filter((level) => level !== "none");
}

/**
 * Whether fast mode stays on after /model picks a model, by the model menu's
 * rule: a local CLI model keeps it when it supports fast mode, and an
 * OpenRouter model keeps it until the menu's fast-mode check refuses it.
 */
export function slashKeepsFast(
  model: string,
  row: CatalogModel | undefined,
  cliRow: boolean,
): boolean {
  return row && cliRow ? !!row.supports_fast : model.startsWith("openrouter/");
}
