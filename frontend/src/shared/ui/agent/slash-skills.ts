import { msg } from "@/shared/lib/messages";
import type { SkillMention } from "./file-mentions";
import type { SlashCommand } from "./slash-commands";

const PREFIX = "skill:";

/** The skill of a menu row that `withSkills` added; null for a command. */
export const skillOfRow = (row: SlashCommand | undefined): string | null =>
  row?.name.startsWith(PREFIX) ? row.name.slice(PREFIX.length) : null;

/**
 * The rows of the "/" menu: the commands, then the installed skills. Only the menu reads the skill
 * rows; a pick puts "$name" in the draft. A CLI can list a skill as its own command: that row
 * replaces the skill's while skills show, and hides with them.
 */
export function withSkills(
  commands: readonly SlashCommand[],
  skills: readonly SkillMention[],
  show: boolean,
): readonly SlashCommand[] {
  const key = (name: string) => name.replace(/^\$/, "").toLowerCase();
  if (!show) {
    const names = new Set(skills.map((skill) => key(skill.name)));
    return commands.filter((command) => !command.cli || !names.has(key(command.name)));
  }
  const taken = new Set(commands.filter((command) => command.cli).map(({ name }) => key(name)));
  const rows = skills.flatMap(({ name, description }): SlashCommand[] => {
    if (/\s/.test(name) || taken.has(key(name))) return [];
    taken.add(key(name));
    return [{ name: PREFIX + name, aliases: [name], description, cli: msg("agent.mention.skills") }];
  });
  return rows.length ? [...commands, ...rows] : commands;
}
