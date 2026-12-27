/** One `$name` of an installed skill in a text. */
export interface FoundMention {
  name: string;
  /** Where its `$` is. */
  index: number;
}

const patterns = new WeakMap<readonly string[], RegExp>();

function patternOf(names: readonly string[]): RegExp {
  let pattern = patterns.get(names);
  if (!pattern) {
    const choices = [...names]
      .sort((a, b) => b.length - a.length)
      .map(
        (name) =>
          name.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&") +
          (name.charCodeAt(name.length - 1) < 128
            ? "(?![.:]*[A-Za-z0-9_\\-])"
            : "(?![\\p{L}\\p{N}_\\-]|[.:]+[\\p{L}\\p{N}_])"),
      );
    pattern = new RegExp(
      `(?:[Hh][Tt]{2}[Pp][Ss]?://|[Ww]{3}\\.)[^\\s<]*|(?<![A-Za-z0-9_$])\\$(${choices.join("|") || "(?!)"})`,
      "gu",
    );
    patterns.set(names, pattern);
  }
  return pattern;
}

/**
 * Find the installed skills that a text names as `$name`, outside web addresses.
 *
 * This is the rule of the backend's `mentioned_skills` (skills.py), which loads the skills. The
 * caller leaves out code and links, as the backend does. Both sides read the cases in
 * `skill_mention_cases.json`.
 */
export function findSkillMentions(text: string, names: readonly string[]): FoundMention[] {
  if (!text.includes("$")) return [];
  return [...text.matchAll(patternOf(names))].flatMap((m) =>
    m[1] === undefined ? [] : [{ name: m[1], index: m.index }],
  );
}
