/** Requests to a service outside this computer. An error never holds the request or the answer: both can hold a key. */
import { LocalChatError } from "./types.ts";

export const REQUEST_MS = 10_000;

export const refuse = (reason: string, message: string) => new LocalChatError("refused", message, { reason });
export const serviceFailed = (status?: number) => refuse("service", status === undefined ? "The service did not answer." : `The service refused the request (${status}).`);

export interface Answer {
  readonly status: number;
  readonly body: Record<string, unknown>;
  readonly headers: Headers;
}

export async function send(url: string, init: RequestInit, limit = REQUEST_MS, signal?: AbortSignal): Promise<Answer> {
  try {
    const timeout = AbortSignal.timeout(limit);
    const response = await fetch(url, { ...init, redirect: "error", signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
    const text = await response.text();
    let body: unknown;
    try {
      body = JSON.parse(text);
    } catch {
      if (response.ok) throw serviceFailed(response.status);
    }
    return { status: response.status, body: typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {}, headers: response.headers };
  } catch (error) {
    throw error instanceof LocalChatError ? error : serviceFailed();
  }
}

export const form = (values: Record<string, string>): RequestInit => ({ method: "POST", body: new URLSearchParams(values) });
export const isOk = ({ status }: Answer) => status >= 200 && status < 300;
export const isTemporary = (status: number) => status >= 500 || status === 408 || status === 429;
