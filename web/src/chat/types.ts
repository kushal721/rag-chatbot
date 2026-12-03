/** The public API shapes (docs/api.md). Nothing internal ever reaches the browser. */

export type ReplyType = "answer" | "verified" | "clarification" | "fallback" | "limit" | "error";

export interface Source {
  kind: "document" | "verified" | "live";
  label: string;
  page?: number;
  snippet?: string;
  as_of?: string; // YYYY-MM-DD
}

export interface ChatReply {
  log_id: string;
  type: ReplyType;
  message: string;
  sources: Source[];
  related_questions: string[];
}

export interface UserMessage {
  id: string;
  role: "user";
  text: string;
}

export interface BotMessage {
  id: string;
  role: "bot";
  type: ReplyType;
  text: string;
  logId: string | null; // null for replies made in the browser (network error)
  sources: Source[];
  related: string[];
  vote: 1 | -1 | null;
}

export type ChatMessage = UserMessage | BotMessage;

/** Only answers the user actually saw can be rated (POST /feedback). */
export function canRate(message: BotMessage): boolean {
  return message.logId !== null && (message.type === "answer" || message.type === "verified");
}
