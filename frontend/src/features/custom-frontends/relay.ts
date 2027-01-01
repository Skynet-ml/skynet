import {
  EngineError,
  engineCall,
  engineWatch,
  forkEngineChat,
  openEngineSession,
  startEngineTurn,
  type EngineForkInput,
  type EngineSession,
  type EngineTurnInput,
} from "@/features/local-engine";

/** One request of the custom page. `act` and `stop` use the id of an open session or stream. */
export interface InterfaceAsk {
  id: number;
  op: string;
  args: unknown[];
}

export interface InterfaceAnswer {
  id: number;
  type: "result" | "error" | "value" | "end";
  value: unknown;
}

/** An `Error` loses its fields between the processes, so it goes as a plain object. */
function plain(error: unknown) {
  const known = error instanceof EngineError ? error : null;
  return {
    code: known?.code ?? "internal",
    message: error instanceof Error ? error.message : String(error),
    reason: known?.reason ?? null,
  };
}

/**
 * Answers the requests of the user's own interface with this page's engine client.
 *
 * @returns `ask` for each request, and `end` that stops all streams.
 */
export function createInterfaceRelay(answer: (answer: InterfaceAnswer) => void) {
  const stops = new Map<number, () => void>();
  const sessions = new Map<number, EngineSession>();

  const settle = (id: number, work: Promise<unknown>) =>
    void work.then(
      (value) => answer({ id, type: "result", value }),
      (error: unknown) => answer({ id, type: "error", value: plain(error) }),
    );

  const act = async (session: EngineSession | undefined, action: unknown, values: unknown[]) => {
    if (!session) throw new EngineError("not_found", "The session ended.");
    switch (action) {
      case "reply":
        return session.reply(values[0]);
      case "cancel":
        return session.cancel();
      case "write":
        return session.write(String(values[0]));
      case "resize":
        return session.resize(Number(values[0]), Number(values[1]));
      case "close":
        return session.close();
      default:
        throw new EngineError("invalid", "This session action does not exist.");
    }
  };

  const ask = ({ id, op, args }: InterfaceAsk): void => {
    const [group, method] = args as [string, string];
    const list = Array.isArray(args[2]) ? (args[2] as unknown[]) : [];
    switch (op) {
      case "call":
        return settle(id, engineCall(group, method, ...args.slice(2)));
      case "turn":
        return settle(id, startEngineTurn(args[0] as EngineTurnInput));
      case "fork":
        return settle(id, forkEngineChat(args[0] as EngineForkInput));
      case "act":
        return settle(id, act(sessions.get(args[0] as number), args[1], args.slice(2)));
      case "watch":
        // After the app's page loads again the same watch comes again.
        stops.get(id)?.();
        stops.set(
          id,
          engineWatch(
            group,
            method,
            list,
            (value) => answer({ id, type: "value", value }),
            (error) => answer({ id, type: "error", value: plain(error) }),
          ),
        );
        return;
      case "session": {
        const session = openEngineSession(group, method, list, (event) => {
          if (event.type === "value") return answer({ id, type: "value", value: event.value });
          stops.delete(id);
          sessions.delete(id);
          answer({ id, type: "end", value: event.error && plain(event.error) });
        });
        sessions.set(id, session);
        stops.set(id, session.detach);
        return;
      }
      case "stop":
        stops.get(id)?.();
        stops.delete(id);
        sessions.delete(id);
    }
  };

  const end = () => {
    for (const stop of stops.values()) stop();
    stops.clear();
    sessions.clear();
  };
  return { ask, end };
}
