/**
 * Read a command call's sandbox arguments.
 *
 * The model writes them, and the backend also takes a text such as "true" as
 * true. So any value that is not clearly off counts as unsandboxed here, and
 * the card never hides such a run.
 */
export function commandAccess(args: Record<string, unknown> | undefined): {
  unsandboxed: boolean;
  hosts: string;
} {
  const domains = args?.allowed_domains;
  return {
    unsandboxed: args?.unsandboxed != null && args.unsandboxed !== false,
    hosts: (Array.isArray(domains) ? domains : [domains]).filter(Boolean).map(String).join(", "),
  };
}
