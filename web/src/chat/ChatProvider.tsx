/**
 * Chat state for the whole site: the conversation survives page changes, and any page can
 * open the widget or ask a question in it (`useChat().ask(...)`).
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { business } from "../content/business";
import { fetchSuggestions, MAX_QUESTION_CHARS, sendFeedback, sendQuestion } from "./api";
import { ChatWidget } from "./ChatWidget";
import { loadMessages, newId, saveMessages, sessionId } from "./storage";
import type { BotMessage, ChatMessage } from "./types";

export const MAX_SUGGESTIONS = 4;

export interface ChatControls {
  isOpen: boolean;
  open: () => void;
  /** Open the widget and ask `question` (or put it in the box if a reply is pending). */
  ask: (question: string) => void;
}

const ChatContext = createContext<ChatControls | null>(null);

export function useChat(): ChatControls {
  const controls = useContext(ChatContext);
  if (!controls) throw new Error("useChat outside ChatProvider");
  return controls;
}

export function networkErrorText(): string {
  const { whatsapp, email } = business.contact;
  return (
    "Sorry, we couldn't reach our assistant just now. Please try again in a minute, " +
    `or contact our team on WhatsApp (${whatsapp}) or by email (${email}).`
  );
}

export function ChatProvider({ children }: { children: ReactNode }) {
  const [isOpen, setOpen] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>(loadMessages);
  const [pending, setPending] = useState(false);
  const [draft, setDraft] = useState("");
  const [suggestions, setSuggestions] = useState<string[]>(
    business.starter_questions.slice(0, MAX_SUGGESTIONS),
  );
  const pendingRef = useRef(false);
  const session = useRef<string | null>(null);
  const suggestionsLoaded = useRef(false);

  useEffect(() => saveMessages(messages), [messages]);

  // Most-asked approved questions from the API; the configured starters until then.
  useEffect(() => {
    if (!isOpen || suggestionsLoaded.current) return;
    suggestionsLoaded.current = true;
    fetchSuggestions()
      .then((questions) => {
        if (questions.length) setSuggestions(questions.slice(0, MAX_SUGGESTIONS));
      })
      .catch(() => {});
  }, [isOpen]);

  const send = useCallback(async (text: string): Promise<boolean> => {
    const question = text.trim();
    if (!question || question.length > MAX_QUESTION_CHARS || pendingRef.current) return false;
    pendingRef.current = true;
    setPending(true);
    setMessages((m) => [...m, { id: newId(), role: "user", text: question }]);
    session.current ??= sessionId();
    let reply: BotMessage;
    try {
      const r = await sendQuestion(session.current, question);
      reply = {
        id: newId(),
        role: "bot",
        type: r.type,
        text: r.message,
        logId: r.log_id,
        sources: r.sources ?? [],
        related: r.related_questions ?? [],
        vote: null,
      };
    } catch {
      reply = {
        id: newId(),
        role: "bot",
        type: "error",
        text: networkErrorText(),
        logId: null,
        sources: [],
        related: [],
        vote: null,
      };
    }
    setMessages((m) => [...m, reply]);
    pendingRef.current = false;
    setPending(false);
    return true;
  }, []);

  const vote = useCallback(async (message: BotMessage, value: 1 | -1) => {
    if (!message.logId || message.vote === value) return;
    const previous = message.vote;
    const update = (v: 1 | -1 | null) =>
      setMessages((m) => m.map((x) => (x.id === message.id ? { ...x, vote: v } : x)));
    update(value);
    try {
      await sendFeedback(message.logId, value);
    } catch {
      update(previous); // show the buttons again so the user can retry
    }
  }, []);

  const ask = useCallback(
    (question: string) => {
      setOpen(true);
      if (pendingRef.current) setDraft(question);
      else void send(question);
    },
    [send],
  );

  const controls = useMemo<ChatControls>(
    () => ({ isOpen, open: () => setOpen(true), ask }),
    [isOpen, ask],
  );

  return (
    <ChatContext.Provider value={controls}>
      {children}
      <ChatWidget
        isOpen={isOpen}
        onOpen={() => setOpen(true)}
        onClose={() => setOpen(false)}
        messages={messages}
        pending={pending}
        suggestions={suggestions}
        draft={draft}
        onDraftChange={setDraft}
        onSend={send}
        onVote={vote}
        onReset={() => setMessages([])}
      />
    </ChatContext.Provider>
  );
}
