// One lock for the whole machine: one iOS build and one simulator at a time.
//
// The lock is a TCP port of this computer. macOS has no flock command, and a lock
// file stays after its process dies. The system frees a port when the process ends,
// also after a crash, so no stale lock is possible.
import net from "node:net";
import { setTimeout as sleep } from "node:timers/promises";

const HOST = "127.0.0.1";
const NAME = "skynet-ios";

function listen(port) {
  return new Promise((resolve, reject) => {
    const server = net.createServer((socket) => {
      socket.on("error", () => {});
      socket.end(`${NAME} ${process.pid}\n`);
    });
    server.once("error", (error) => (error.code === "EADDRINUSE" ? resolve(null) : reject(error)));
    server.listen({ port, host: HOST }, () => resolve(server));
  });
}

/** Asks the holder of the port for its process id. Another program gives no such answer. */
function holder(port) {
  return new Promise((resolve) => {
    let text = "";
    const socket = net.connect({ port, host: HOST });
    socket.setTimeout(2000, () => socket.destroy());
    socket.on("data", (data) => (text += data));
    socket.on("error", () => {});
    socket.on("close", () => resolve(new RegExp(`^${NAME} (\\d+)\\n`).exec(text)?.[1] ?? null));
  });
}

/** Waits for the lock and returns the function that frees it. */
export async function machineLock(log, signal) {
  // Only the tests set the variable: two ports are two locks.
  const port = Number(process.env.SKYNET_IOS_LOCK_PORT ?? 27722);
  for (let told = false; ; told = true) {
    signal?.throwIfAborted();
    const server = await listen(port);
    if (server) return () => new Promise((resolve) => server.close(resolve));
    if (!told) {
      const pid = await holder(port);
      log(
        pid
          ? `another iOS build runs (process ${pid}); waiting for its end`
          : `port ${port} is in use; waiting. If no iOS build runs, find the program with: lsof -i :${port}`,
      );
    }
    await sleep(500, undefined, { signal });
  }
}
