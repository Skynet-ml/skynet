/**
 * The relay code of the pinned T3 source, in this process. T3's own test kit gives it a database in memory and fakes for
 * the sign-in server, the tunnel service and the phone services, so it needs no account and no internet.
 * Two things stay fake here: the sign-in page (`fake-connect.ts`), and the public name of a tunnel, which has no DNS entry and becomes a loopback address.
 */
import { createRequire } from "node:module";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import type { FakeRequest, startFakeConnect } from "./fake-connect.ts";
import { t3Dir } from "./harness.ts";

const TUNNEL_NAME = /([a-z0-9-]+\.tunnels\.example\.test)/;

export async function startRealRelay(fake: Awaited<ReturnType<typeof startFakeConnect>>) {
  const from = join(t3Dir, "infra/relay/");
  // The relay has its own copy of this package, so its effects run with that copy. The types of T3's test kit are not part of this check.
  const load = (path: string): Promise<any> => import(pathToFileURL(path).href);
  const { resolve } = createRequire(join(from, "src/worker.ts"));
  const [{ makeRelayTestContext }, Effect, Exit, Scope] = await Promise.all([load(join(from, "testkit/story/Boundaries.ts")), ...["Effect", "Exit", "Scope"].map((name) => load(resolve(`effect/${name}`)))]);

  const scope = Effect.runSync(Scope.make());
  const context = await Effect.runPromise(Scope.provide(scope)(makeRelayTestContext({ config: { relayIssuer: fake.origin } })));
  /** The public names that the relay gave out, and where each one leads. */
  const tunnels = new Map<string, string>();
  let target: { readonly address: string } | undefined;

  const publicName = (name: string) => {
    if (!target || tunnels.has(name)) return;
    const { address } = target;
    tunnels.set(name, address);
    context.http.hostResponders.set(name, (sent: { url: string; method: string; headers: Record<string, string>; bodyText: string }) =>
      Effect.promise(async () => {
        const { pathname, search } = new URL(sent.url);
        const headers = new Headers(sent.headers);
        for (const own of ["host", "content-length", "connection"]) headers.delete(own);
        return fetch(`${address}${pathname}${search}`, { method: sent.method, headers, ...(sent.method === "GET" ? {} : { body: sent.bodyText }) }).catch(
          // What the tunnel service answers for a tunnel with nobody at its end.
          () => new Response("", { status: 530 }),
        );
      }),
    );
  };

  fake.useRelay(async ({ method, path, query, headers, text }: FakeRequest) => {
    const answer = await Effect.runPromise(context.fetch(`${fake.origin}${path}${query}`, { method, headers, ...(text ? { body: text } : {}) }));
    const shown = String(answer.text).replaceAll(new RegExp(`(https|wss)://${TUNNEL_NAME.source}`, "g"), (all, scheme, name) => {
      publicName(name);
      const address = tunnels.get(name);
      return address ? `${scheme}://${new URL(address).host}` : all;
    });
    return { status: answer.status, body: shown ? JSON.parse(shown) : {} };
  });

  return {
    context,
    run: (effect: unknown): Promise<any> => Effect.runPromise(effect),
    /** The next computer that gets a public name is reached here. */
    leadTo: (address: string) => void (target = { address }),
    close: (): Promise<void> => Effect.runPromise(Scope.close(scope, Exit.void)),
  };
}
