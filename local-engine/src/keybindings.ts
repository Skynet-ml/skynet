/** The keyboard shortcuts of the app. T3 merges the user's rules with its defaults and saves them. */
import type { Context } from "./context.ts";
import { DEFAULT_RESOLVED_KEYBINDINGS, parseKeybindingShortcut, parseKeybindingWhenExpression, WS_METHODS, type RpcInput, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type KeyBinding, type KeybindingsApi, type KeyCondition, type KeyRule } from "./types.ts";

type Resolved = RpcSuccess<typeof WS_METHODS.serverUpsertKeybinding>["keybindings"][number];
type Rule = RpcInput<typeof WS_METHODS.serverRemoveKeybinding>;

const same = (left: KeyRule, right: KeyRule) => left.command === right.command && left.key === right.key && left.when === right.when;
const DEFAULTS: readonly KeyRule[] = DEFAULT_RESOLVED_KEYBINDINGS.map(toRule);

export function createKeybindings({ connection }: Context): KeybindingsApi {
  const answer = ({ keybindings, issues }: { readonly keybindings: readonly Resolved[]; readonly issues: readonly unknown[] }) => ({
    bindings: toBindings(keybindings),
    broken: issues.length > 0,
  });
  return {
    async list() {
      return answer(await connection.call(WS_METHODS.serverGetConfig, {}));
    },
    async set(rule, replace) {
      const input = { ...checked(rule), ...(replace ? { replace: checked(replace) } : {}) };
      return answer(await connection.call(WS_METHODS.serverUpsertKeybinding, input));
    },
    async remove(rule) {
      return answer(await connection.call(WS_METHODS.serverRemoveKeybinding, checked(rule)));
    },
    watch(onChange, onError) {
      return connection.subscribe(
        WS_METHODS.subscribeServerConfig,
        () => ({}),
        (event) => {
          if (event.type === "snapshot") onChange(answer(event.config));
          else if (event.type === "keybindingsUpdated") onChange(answer(event.payload));
        },
        onError,
      );
    },
  };
}

/** A changed binding gets the default that it took the place of: the one with its condition, or the first that is gone. */
function toBindings(resolved: readonly Resolved[]): KeyBinding[] {
  const rules = resolved.map(toRule);
  const gone = DEFAULTS.filter((rule) => !rules.some((other) => same(rule, other)));
  return resolved.map((entry, index) => {
    const rule = rules[index]!;
    const condition = entry.whenAst as KeyCondition | undefined;
    const base = { ...rule, ...(condition ? { condition } : {}) };
    if (DEFAULTS.some((other) => same(rule, other))) return { ...base, custom: false };
    const candidates = gone.filter(({ command }) => command === rule.command);
    // An unassigned binding keeps the key of its default.
    const original = candidates.find(({ key, when }) => (rule.when === "false" ? key === rule.key : when === rule.when)) ?? candidates[0];
    if (original) gone.splice(gone.indexOf(original), 1);
    return { ...base, custom: true, ...(original ? { original } : {}) };
  });
}

function toRule({ command, shortcut, whenAst }: Resolved): KeyRule {
  const key = shortcut.key === " " ? "space" : shortcut.key === "escape" ? "esc" : shortcut.key;
  const parts = [shortcut.modKey && "mod", shortcut.metaKey && "meta", shortcut.ctrlKey && "ctrl", shortcut.altKey && "alt", shortcut.shiftKey && "shift", key];
  return { command, key: parts.filter(Boolean).join("+"), when: whenAst ? toExpression(whenAst as KeyCondition) : "" };
}

function toExpression(node: KeyCondition): string {
  const inner = (child: KeyCondition) => (child.type === "and" || child.type === "or" ? `(${toExpression(child)})` : toExpression(child));
  if (node.type === "identifier") return node.name;
  if (node.type === "not") return `!${inner(node.node)}`;
  return `${inner(node.left)} ${node.type === "and" ? "&&" : "||"} ${inner(node.right)}`;
}

function checked(rule: KeyRule): Rule {
  const { command, key, when } = rule ?? {};
  if (typeof command !== "string" || !command) throw new LocalChatError("invalid", "The shortcut needs a command.");
  if (typeof key !== "string" || key.length > 64 || !parseKeybindingShortcut(key)) throw new LocalChatError("invalid", "These keys are not a shortcut.");
  if (typeof when !== "string" || when.length > 256 || (when && !parseKeybindingWhenExpression(when))) throw new LocalChatError("invalid", "The condition of the shortcut is not valid.");
  return { command: command as Rule["command"], key, ...(when ? { when } : {}) };
}
