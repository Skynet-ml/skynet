/** Loaded into T3 with `--import`. T3 has the addresses of the companies in its code, so each goes to the fake server here. */
const real = globalThis.fetch;
const fake = process.env.FAKE_VOICES;

globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
  const url = new URL(input instanceof Request ? input.url : input);
  if (!fake || url.protocol !== "https:") return real(input, init);
  const to = new URL(`/${url.host}${url.pathname}${url.search}`, fake);
  return real(input instanceof Request ? new Request(to, input) : to, init);
}) as typeof fetch;
