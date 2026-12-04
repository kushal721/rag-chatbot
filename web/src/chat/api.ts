/** Calls to the public API. The base URL comes from VITE_API_URL at build time. */
import type { ChatReply } from "./types";

export const API_URL = (import.meta.env.VITE_API_URL ?? "http://localhost:8000").replace(/\/$/, "");
export const MAX_QUESTION_CHARS = 500; // MAX_QUESTION_CHARS default on the API

export class ApiError extends Error {
  constructor(readonly status: number) {
    super(`API error ${status}`);
  }
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(response.status);
  return (await response.json()) as T;
}

export function sendQuestion(sessionId: string, message: string): Promise<ChatReply> {
  return post<ChatReply>("/chat", { session_id: sessionId, message });
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * The question is logged just after the reply is sent, so a very quick vote can arrive
 * before its row exists (404). One retry covers that.
 */
export async function sendFeedback(logId: string, value: 1 | -1, retryDelayMs = 800): Promise<void> {
  try {
    await post("/feedback", { log_id: logId, value });
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 404) throw error;
    await wait(retryDelayMs);
    await post("/feedback", { log_id: logId, value });
  }
}

export async function fetchSuggestions(): Promise<string[]> {
  const response = await fetch(`${API_URL}/suggestions`);
  if (!response.ok) throw new ApiError(response.status);
  const data = (await response.json()) as { questions?: unknown };
  return Array.isArray(data.questions) ? data.questions.filter((q) => typeof q === "string") : [];
}
