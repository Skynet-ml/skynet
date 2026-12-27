import { formatMsg, msg } from "@/shared/lib/messages";

import { commandAccess } from "../lib/command-access";

/** What a command asked for beyond the command sandbox's defaults; nothing for a plain command. */
export function CommandAccess({ args }: { args: Record<string, unknown> | undefined }) {
  const { unsandboxed, hosts } = commandAccess(args);
  if (!unsandboxed && !hosts) return null;
  return (
    <p dir="auto" className="px-2 py-1 text-[0.75rem] text-muted-foreground" data-testid="command-access">
      {unsandboxed
        ? msg("agent.tool.command.unsandboxed")
        : formatMsg("agent.tool.command.hosts", { hosts })}
    </p>
  );
}
