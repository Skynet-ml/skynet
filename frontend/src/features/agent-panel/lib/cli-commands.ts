// Joins this app's slash commands with the commands of the chat's CLI.

import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
import {
  CHAT_CONTROLS,
  CLI_COMMAND_TABLES,
  CLI_CONTROLS,
  type CliControl,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./cli-command-tables.ts";

/** A command that the CLI itself listed. The texts come from the CLI and from the project's files. */
export interface CliCommandRow {
  name: string;
  description: string;
  hint: string;
  aliases: readonly string[];
}

/** What the user must do another way, so a command only shows a notice. */
type Instead = "permissions" | "attach" | "rewind";

/** The controls that no command of this app has. */
type Screen =
  | "fast"
  | "usage"
  | "mcp"
  | "plan"
  | "changes"
  | "background"
  | "terminal"
  | "theme"
  | "sound"
  | "providers"
  | "voice"
  | "folder"
  | "hooks"
  | "stop_terminals"
  | "delete";

/** The words that `cliCommands` puts beside the commands; the caller translates them. */
export interface CliCommandTexts {
  /** Descriptions of the commands that a CLI runs but does not describe, by name. */
  described: Readonly<Record<string, string>>;
  /** Descriptions of the screens that no command of this app opens. */
  screens: Readonly<Record<Screen, string>>;
  /** What the user can do in place of the command. */
  instead: Readonly<Record<Instead, string>>;
  /** Says that a command works only in the CLI's own terminal. */
  terminalOnly: (command: string) => string;
  /** Says that this app has no control for a command, which is not a command of the terminal alone. */
  noControl: (command: string) => string;
}

/** The commands that open a screen of the app or another chat, so they do not touch the chat on view. */
const NO_CHAT_COMMANDS: ReadonlySet<string> = new Set([
  "settings",
  "theme",
  "sound",
  "providers",
  "usage",
  "mcp",
  "login",
  "logout",
  "new",
  "resume",
  "reload",
  "quit",
  "voice",
]);

/**
 * The commands while a picked chat loads. The chat before it is still the one that they would act on,
 * so each command that needs a chat only shows `notice`. Send stops a command that goes as a message.
 *
 * Args:
 *   commands: The commands of the chat.
 *   notice: Says that the chat still loads.
 */
export function commandsWhileOpening(
  commands: readonly SlashCommand[],
  notice: string,
): SlashCommand[] {
  return commands.map((c) =>
    c.send || NO_CHAT_COMMANDS.has(c.as ?? c.name)
      ? c
      : { ...c, notice: c.notice ?? notice, options: undefined, current: undefined },
  );
}

const groups = (names = "") =>
  names
    .split(" ")
    .filter(Boolean)
    .map((group) => group.split("/"));

/**
 * The commands of a chat with a CLI: this app's own, then the CLI's. A name that the CLI listed is
 * the CLI's, so this app's command of that name goes and the table adds only what the list leaves
 * out. The chat's own settings stay with this app.
 */
export function cliCommands(
  own: readonly SlashCommand[],
  provider: string,
  cli: string,
  rows: readonly CliCommandRow[],
  texts: CliCommandTexts,
): SlashCommand[] {
  const table = Object.hasOwn(CLI_COMMAND_TABLES, provider)
    ? CLI_COMMAND_TABLES[provider]!
    : undefined;
  const mapped = groups(table?.mapped);
  const controlOf = (name: string): CliControl => table?.controls?.[name] ?? CLI_CONTROLS[name]!;
  const taken = new Set(own.flatMap((c) => [c.name, ...(c.aliases ?? [])]));
  const chatNames = new Set(
    mapped
      .filter(([name]) => CHAT_CONTROLS.has(controlOf(name!)))
      .concat(
        own
          .filter((c) => CHAT_CONTROLS.has(c.name as CliControl))
          .map((c) => [c.name, ...(c.aliases ?? [])]),
      )
      .flat(),
  );

  const sent = rows
    .concat(
      groups(table?.unlisted).map(([name]) => ({
        name: name!,
        description: "",
        hint: "",
        aliases: [],
      })),
    )
    .filter(
      (row, index, all) =>
        !chatNames.has(row.name) && all.findIndex((r) => r.name === row.name) === index,
    )
    .map(
      (row): SlashCommand => ({
        name: row.name,
        aliases: row.aliases.filter((name) => !chatNames.has(name)),
        description:
          row.description ||
          (Object.hasOwn(texts.described, row.name) ? texts.described[row.name]! : ""),
        argHint: row.hint || undefined,
        cli,
        send: true,
      }),
    );
  const sentNames = new Set(sent.flatMap((c) => [c.name, ...(c.aliases ?? [])]));
  // `new` in every chat with a CLI: as a message it would clear only the CLI's session.
  const claimedNames = new Set(
    ["new"]
      .concat([mapped, groups(table?.terminal), groups(table?.noControl)].flat(2))
      .filter((name) => !sentNames.has(name)),
  );
  const kept = own
    // Only the CLI can compact its session: the server refuses this app's summary of a CLI chat.
    .filter((c) => c.name !== "compact" && !sentNames.has(c.name))
    .map((c) => ({
      ...c,
      aliases: c.aliases?.filter((name) => !sentNames.has(name)),
      claimed: claimedNames.has(c.name) || undefined,
    }));
  for (const name of sentNames) taken.add(name);

  const rest = (group: string[]) => {
    const [name, ...aliases] = group.filter((n) => !taken.has(n));
    return name ? { name, aliases, cli } : null;
  };
  const controls = mapped.flatMap((group): SlashCommand[] => {
    const names = rest(group);
    const control = controlOf(group[0]!);
    if (!names) return [];
    if (Object.hasOwn(texts.instead, control))
      return [
        { ...names, description: "", hidden: true, notice: texts.instead[control as Instead] },
      ];
    if (control === "plan")
      return [
        {
          ...names,
          description: texts.screens.plan,
          argHint: "<message>",
          as: control,
          prefix: true,
        },
      ];
    if (Object.hasOwn(texts.screens, control))
      return [{ ...names, description: texts.screens[control as Screen], as: control }];
    const target = own.find((c) => c.name === control);
    return target ? [{ ...target, ...names, as: control }] : [];
  });
  // Not in the menu, as they do nothing here; a typed one says why.
  const refused = (list: string | undefined, notice: (command: string) => string) =>
    groups(list).flatMap((group): SlashCommand[] => {
      const names = rest(group);
      return names ? [{ ...names, description: "", hidden: true, notice: notice(names.name) }] : [];
    });
  return [
    ...kept,
    ...sent,
    ...controls,
    ...refused(table?.terminal, texts.terminalOnly),
    ...refused(table?.noControl, texts.noControl),
  ];
}
