/** Read what the user wrote: the address of a dev server or the full path of a folder. */
export function readSource(written: string): { source: string; plainHttp: boolean } | null {
  const source = written.trim();
  if (/^(\/|[A-Za-z]:[\\/])/.test(source)) return { source, plainHttp: false };
  if (!/^https?:\/\//i.test(source) || !URL.canParse(source)) return null;
  const { protocol, hostname, username, password } = new URL(source);
  // A name or password in the address would be saved and shown.
  if (username || password) return null;
  const thisComputer = ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
  return { source, plainHttp: protocol === "http:" && !thisComputer };
}
