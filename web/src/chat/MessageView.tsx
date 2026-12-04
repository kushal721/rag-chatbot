import type { BotMessage, ChatMessage, Source } from "./types";
import { canRate } from "./types";
import { formatDate } from "./format";

function SourceItem({ source }: { source: Source }) {
  if (source.kind === "verified") {
    return (
      <li className="source source--verified">
        <span className="source__label">✓ {source.label}</span>
        <span className="source__meta">checked by our team</span>
      </li>
    );
  }
  if (source.kind === "live") {
    return (
      <li className="source source--live">
        <span className="source__label">{source.label}</span>
        {source.as_of && <span className="source__meta">as of {formatDate(source.as_of)}</span>}
      </li>
    );
  }
  return (
    <li className="source source--document">
      <span className="source__label">
        {source.label}
        {source.page != null && <span className="source__meta"> · page {source.page}</span>}
      </span>
      {source.snippet && <q className="source__snippet">{source.snippet}</q>}
    </li>
  );
}

function Sources({ sources }: { sources: Source[] }) {
  if (!sources.length) return null;
  return (
    <details className="sources">
      <summary>
        {sources.length === 1 ? "1 source" : `${sources.length} sources`}
      </summary>
      <ul>
        {sources.map((s, i) => (
          <SourceItem key={i} source={s} />
        ))}
      </ul>
    </details>
  );
}

function Feedback({ message, onVote }: { message: BotMessage; onVote: Props["onVote"] }) {
  if (!canRate(message)) return null;
  if (message.vote !== null) {
    return (
      <p className="feedback feedback--done" role="status">
        Thanks for the feedback{message.vote === -1 ? ", our team will review this answer." : "!"}
      </p>
    );
  }
  return (
    <div className="feedback" role="group" aria-label="Was this answer helpful?">
      <span className="feedback__prompt" aria-hidden="true">
        Helpful?
      </span>
      <button type="button" className="icon-button" aria-label="Helpful" onClick={() => onVote(message, 1)}>
        👍
      </button>
      <button
        type="button"
        className="icon-button"
        aria-label="Not helpful"
        onClick={() => onVote(message, -1)}
      >
        👎
      </button>
    </div>
  );
}

interface Props {
  message: ChatMessage;
  onVote: (message: BotMessage, value: 1 | -1) => void;
  onAsk: (question: string) => void;
  disabled: boolean;
}

export function MessageView({ message, onVote, onAsk, disabled }: Props) {
  if (message.role === "user") {
    return (
      <li className="message message--user">
        <span className="visually-hidden">You: </span>
        <p className="bubble">{message.text}</p>
      </li>
    );
  }
  const notice = message.type === "limit" || message.type === "error";
  return (
    <li className={`message message--bot message--${message.type}`}>
      <span className="visually-hidden">Assistant: </span>
      <div className={`bubble${notice ? " bubble--notice" : ""}`}>
        {message.type === "verified" && <span className="badge">Verified answer</span>}
        <p>{message.text}</p>
        <Sources sources={message.sources} />
      </div>
      {message.related.length > 0 && (
        <ul className="chips" aria-label="Questions I can answer">
          {message.related.map((q) => (
            <li key={q}>
              <button type="button" className="chip" disabled={disabled} onClick={() => onAsk(q)}>
                {q}
              </button>
            </li>
          ))}
        </ul>
      )}
      <Feedback message={message} onVote={onVote} />
    </li>
  );
}
