/**
 * The session id (per browser, for the daily question limit) and the conversation (per tab,
 * so a reload keeps it). Storage can be unavailable (private mode); then nothing persists.
 */
import type { ChatMessage } from "./types";

const SESSION_KEY = "yrt.chat.session";
const MESSAGES_KEY = "yrt.chat.messages";

function uuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const bytes = Array.from({ length: 16 }, () => Math.floor(Math.random() * 256));
  bytes[6] = (bytes[6]! & 0x0f) | 0x40;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = bytes.map((b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function sessionId(): string {
  try {
    const existing = localStorage.getItem(SESSION_KEY);
    if (existing) return existing;
    const created = uuid();
    localStorage.setItem(SESSION_KEY, created);
    return created;
  } catch {
    return uuid();
  }
}

export function loadMessages(): ChatMessage[] {
  try {
    const raw = sessionStorage.getItem(MESSAGES_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? (parsed as ChatMessage[]) : [];
  } catch {
    return [];
  }
}

export function saveMessages(messages: ChatMessage[]): void {
  try {
    sessionStorage.setItem(MESSAGES_KEY, JSON.stringify(messages));
  } catch {
    // Storage full or unavailable: the conversation just won't survive a reload.
  }
}

export function newId(): string {
  return uuid();
}
