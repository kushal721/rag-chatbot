/**
 * The chat widget: a launcher in the bottom-right corner and a panel (full screen on phones).
 *
 * Keyboard: the launcher and every control are buttons; Enter sends, Shift+Enter adds a line,
 * Escape closes and returns focus to the launcher. New messages are announced (role="log").
 */
import { useEffect, useId, useRef, type FormEvent, type KeyboardEvent } from "react";
import { business } from "../content/business";
import { MAX_QUESTION_CHARS } from "./api";
import { MessageView } from "./MessageView";
import type { BotMessage, ChatMessage } from "./types";

const COUNTER_FROM = MAX_QUESTION_CHARS - 100;

interface Props {
  isOpen: boolean;
  onOpen: () => void;
  onClose: () => void;
  messages: ChatMessage[];
  pending: boolean;
  suggestions: string[];
  draft: string;
  onDraftChange: (text: string) => void;
  onSend: (text: string) => Promise<boolean>;
  onVote: (message: BotMessage, value: 1 | -1) => void;
  onReset: () => void;
}

function ChatIcon() {
  return (
    <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true" focusable="false">
      <path
        d="M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.2 3.6c-.5.4-1.3.1-1.3-.6V16A2.5 2.5 0 0 1 4 13.5z"
        fill="currentColor"
      />
      <circle cx="8.5" cy="9.5" r="1.2" fill="var(--launcher-bg, #1f3a5f)" />
      <circle cx="12" cy="9.5" r="1.2" fill="var(--launcher-bg, #1f3a5f)" />
      <circle cx="15.5" cy="9.5" r="1.2" fill="var(--launcher-bg, #1f3a5f)" />
    </svg>
  );
}

export function ChatWidget(props: Props) {
  const { isOpen, messages, pending, draft } = props;
  const panelId = useId();
  const titleId = useId();
  const launcherRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const wasOpen = useRef(isOpen);

  // Focus the box on open; give focus back to the launcher on close.
  useEffect(() => {
    if (isOpen) inputRef.current?.focus();
    else if (wasOpen.current) launcherRef.current?.focus();
    wasOpen.current = isOpen;
  }, [isOpen]);

  // Keep the newest message in view.
  useEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [messages.length, pending, isOpen]);

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    const text = draft;
    if (await props.onSend(text)) {
      props.onDraftChange("");
      inputRef.current?.focus();
    }
  };

  const ask = (question: string) => {
    void props.onSend(question);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void submit();
    }
  };

  const trimmed = draft.trim();
  const tooLong = draft.length > MAX_QUESTION_CHARS;

  return (
    <div className="chat" data-open={isOpen}>
      {isOpen && (
        <section
          id={panelId}
          className="chat__panel"
          role="dialog"
          aria-labelledby={titleId}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              props.onClose();
            }
          }}
        >
          <header className="chat__header">
            <div className="chat__avatar" aria-hidden="true">
              <svg viewBox="0 0 32 32" width="22" height="22">
                <path d="M2 27 L12 9 L17 17 L21 11 L30 27 Z" fill="currentColor" />
                <path d="M12 9 L15 14.5 L13 13.5 L10.5 14.5 Z" fill="#f7f5f0" />
              </svg>
            </div>
            <div className="chat__titles">
              <h2 id={titleId} className="chat__title">
                {business.name}
              </h2>
              <p className="chat__subtitle">Answers from our own trek information</p>
            </div>
            {messages.length > 0 && (
              <button
                type="button"
                className="chat__header-button"
                onClick={props.onReset}
                disabled={pending}
              >
                Start over
              </button>
            )}
            <button
              type="button"
              className="chat__header-button chat__close"
              aria-label="Close chat"
              onClick={props.onClose}
            >
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
                <path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
              </svg>
            </button>
          </header>

          <div className="chat__body" ref={logRef}>
            <div className="chat__welcome">
              <p className="chat__greeting">
                Namaste! Ask me about our treks, permits, altitude safety, packing or booking.
                If I'm not sure of an answer, I'll tell you how to reach our team.
              </p>
              <p className="chat__privacy">
                <strong>Privacy:</strong> {business.privacy_notice}
              </p>
              {messages.length === 0 && (
                <ul className="chips" aria-label="Suggested questions">
                  {props.suggestions.map((q) => (
                    <li key={q}>
                      <button type="button" className="chip" disabled={pending} onClick={() => ask(q)}>
                        {q}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <ol className="chat__log" role="log" aria-live="polite" aria-label="Conversation">
              {messages.map((m) => (
                <MessageView key={m.id} message={m} onVote={props.onVote} onAsk={ask} disabled={pending} />
              ))}
            </ol>
            {pending && (
              <div className="typing" role="status">
                <span className="typing__dots" aria-hidden="true">
                  <span />
                  <span />
                  <span />
                </span>
                <span className="visually-hidden">The assistant is writing a reply…</span>
              </div>
            )}
          </div>

          <form className="chat__form" onSubmit={submit}>
            <label htmlFor={`${panelId}-input`} className="visually-hidden">
              Your question
            </label>
            <textarea
              id={`${panelId}-input`}
              ref={inputRef}
              className="chat__input"
              rows={1}
              placeholder="Ask about treks, permits, prices…"
              value={draft}
              maxLength={MAX_QUESTION_CHARS}
              aria-describedby={`${panelId}-hint`}
              onChange={(e) => props.onDraftChange(e.target.value)}
              onKeyDown={onKeyDown}
            />
            <button
              type="submit"
              className="chat__send"
              aria-label="Send"
              disabled={pending || !trimmed || tooLong}
            >
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
                <path d="M4 12l16-8-6 16-2.5-6.5z" fill="currentColor" />
              </svg>
            </button>
            <p id={`${panelId}-hint`} className="chat__hint">
              {draft.length >= COUNTER_FROM
                ? `${draft.length}/${MAX_QUESTION_CHARS} characters`
                : "Enter to send · Shift+Enter for a new line"}
            </p>
          </form>
        </section>
      )}

      <button
        ref={launcherRef}
        type="button"
        className="chat__launcher"
        aria-expanded={isOpen}
        aria-controls={isOpen ? panelId : undefined}
        aria-label={isOpen ? "Close chat" : "Chat with us"}
        onClick={isOpen ? props.onClose : props.onOpen}
      >
        {isOpen ? (
          <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
            <path d="M6 9l6 6 6-6" stroke="currentColor" strokeWidth="2.4" fill="none" strokeLinecap="round" />
          </svg>
        ) : (
          <ChatIcon />
        )}
        {!isOpen && (
          <span className="chat__launcher-label" aria-hidden="true">
            Ask us anything
          </span>
        )}
      </button>
    </div>
  );
}
