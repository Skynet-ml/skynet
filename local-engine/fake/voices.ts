/** The companies for speech, as one server on this computer. It keeps what T3 asked and never leaves the computer. */
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

export async function startVoices(key: string) {
  const asked: { readonly path: string; readonly body: string }[] = [];
  let status = 200;
  const server = createServer(async (request, response) => {
    const parts: Buffer[] = [];
    for await (const part of request) parts.push(part as Buffer);
    const path = request.url ?? "";
    asked.push({ path, body: Buffer.concat(parts).toString("latin1") });
    const answer = (code: number, value: unknown) => response.writeHead(code, { "content-type": "application/json" }).end(JSON.stringify(value));
    if (path.startsWith("/openrouter.ai/api/v1/auth/keys")) return answer(200, { key });
    if (path.includes("output_modalities=transcription")) return answer(200, { data: [{ id: "maker/listen-1", name: "Listen 1" }] });
    if (path.includes("output_modalities=speech")) return answer(200, { data: [{ id: "maker/say-1", name: "Say 1", supported_voices: ["ann"] }] });
    if (path.startsWith("/huggingface.co/") || path.startsWith("/github.com/")) return answer(404, {});
    if (request.headers.authorization !== `Bearer ${key}` && request.headers["xi-api-key"] !== key) return answer(401, { error: `wrong key ${request.headers.authorization}` });
    if (status !== 200) return answer(status, { error: `secret detail ${key}` });
    if (path.endsWith("/tts/voices")) return answer(200, { voices: [{ voice_id: "eve" }] });
    if (path.endsWith("/tts")) {
      response.writeHead(200, { "content-type": "audio/pcm" });
      // One second at 24 kHz.
      return void response.end(Buffer.from(Int16Array.from({ length: 24_000 }, (_, at) => Math.sin(at / 20) * 9000).buffer));
    }
    return answer(200, { text: "hello from the cloud" });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${(server.address() as AddressInfo).port}`,
    asked,
    refuseWith: (code: number) => void (status = code),
    stop: () => new Promise<void>((resolve) => (server.closeAllConnections(), server.close(() => resolve()))),
  };
}
