/**
 * All questions (#80): every question visitors asked, newest first, with what they saw and
 * the draft the bot kept back. Visitors have no account, so each browser gets a random guest
 * id (the chat's session id); filtering by it shows one visitor's conversation.
 */
import { useEffect, useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { type Outcome, type QuestionQuery, type QuestionRow, useLoad, useQuestionsSource } from "../source";
import { Confidence, Time } from "../ui";

export const OUTCOME_LABEL: Record<Outcome, string> = {
  answered: "Answered",
  verified: "Verified answer",
  clarified: "Asked to clarify",
  fallback: "Fallback",
  error: "Error",
  rate_limited: "Daily limit reached",
};

const REASON: Record<string, string> = {
  no_relevant_context: "nothing relevant in the documents",
  low_confidence: "confidence under 100",
  invalid_llm_output: "invalid model output",
  empty_answer: "the model gave no answer",
  clarification_not_grounded: "clarifying question not grounded",
};

/** A short, readable form of a guest id. */
export function guestLabel(guest: string | null): string {
  if (!guest) return "Unknown";
  return `Guest ${guest.replace(/^demo-guest-/, "").replace(/-/g, "").slice(0, 6)}`;
}

const SHOWN: Outcome[] = ["answered", "verified", "clarified"];

export function Questions() {
  usePageTitle("All questions · Admin");
  const source = useQuestionsSource();
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [guest, setGuest] = useState<string | null>(null);
  const [typed, setTyped] = useState("");
  const [text, setText] = useState("");
  const [page, setPage] = useState(1);

  // Search as you type, after a short pause.
  useEffect(() => {
    const timer = setTimeout(() => setText(typed), 300);
    return () => clearTimeout(timer);
  }, [typed]);
  useEffect(() => setPage(1), [outcome, guest, text]);

  const query: QuestionQuery = { outcome, guest, text, page };
  const data = useLoad(() => source.list(query), [source, outcome, guest, text, page]);
  const pages = data.data ? Math.max(1, Math.ceil(data.data.total / data.data.page_size)) : 1;

  return (
    <>
      <h1 className="admin__title">All questions</h1>
      <p className="muted">
        Every question asked in the chat, newest first: what the visitor saw, and the draft the bot kept back
        when it wasn't 100% sure. Visitors don't sign in, so each browser gets a random guest id; pick one to
        see that visitor's whole conversation. Emails and phone numbers are masked before anything is saved.
      </p>

      <form className="report-form" aria-label="Filter questions" onSubmit={(e) => e.preventDefault()}>
        <div className="field field--inline">
          <label className="field__label" htmlFor="q-outcome">
            Result
          </label>
          <select
            id="q-outcome"
            value={outcome ?? ""}
            onChange={(e) => setOutcome((e.target.value || null) as Outcome | null)}
          >
            <option value="">All</option>
            {(Object.keys(OUTCOME_LABEL) as Outcome[]).map((o) => (
              <option key={o} value={o}>
                {OUTCOME_LABEL[o]}
              </option>
            ))}
          </select>
        </div>
        <div className="field field--inline">
          <label className="field__label" htmlFor="q-text">
            Search
          </label>
          <input id="q-text" type="search" value={typed} onChange={(e) => setTyped(e.target.value)} maxLength={200} />
        </div>
        {guest && (
          <p className="guest-filter">
            Conversation of <strong>{guestLabel(guest)}</strong>{" "}
            <button type="button" className="link-button" onClick={() => setGuest(null)}>
              Show everyone
            </button>
          </p>
        )}
      </form>

      {data.error ? (
        <p className="form-error" role="alert">
          {data.error}{" "}
          <button type="button" className="link-button" onClick={data.reload}>
            Try again
          </button>
        </p>
      ) : !data.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : data.data.total === 0 ? (
        <p className="empty">
          {outcome || guest || text ? "No questions match." : "No questions yet. Ask one in the chat on the website."}
        </p>
      ) : (
        <>
          <p className="muted small" role="status">
            {data.data.total} question{data.data.total === 1 ? "" : "s"}
          </p>
          <ol className="question-list" aria-label="Questions">
            {data.data.items.map((row) => (
              <QuestionItem key={row.id} row={row} onGuest={guest ? undefined : setGuest} />
            ))}
          </ol>
        </>
      )}

      {pages > 1 && (
        <nav aria-label="Pages" className="pager">
          <button type="button" className="link-button" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            ← Previous
          </button>
          <span>
            Page {page} of {pages}
          </span>
          <button type="button" className="link-button" disabled={page >= pages} onClick={() => setPage(page + 1)}>
            Next →
          </button>
        </nav>
      )}
    </>
  );
}

function QuestionItem({ row, onGuest }: { row: QuestionRow; onGuest?: (guest: string) => void }) {
  const shown = SHOWN.includes(row.outcome);
  return (
    <li className="question-item">
      <div className="question-item__head">
        <p className="question-item__question">{row.question}</p>
        <span className={`pill pill--outcome-${row.outcome}`}>{OUTCOME_LABEL[row.outcome]}</span>
      </div>
      <p className="question-item__meta small muted">
        <Time iso={row.asked_at} /> ·{" "}
        {onGuest && row.guest ? (
          <button type="button" className="link-button" onClick={() => onGuest(row.guest!)}>
            {guestLabel(row.guest)}
          </button>
        ) : (
          guestLabel(row.guest)
        )}{" "}
        · confidence <Confidence value={row.confidence} />
        {row.llm_confidence !== null && row.llm_confidence !== row.confidence && (
          <> (the model said {row.llm_confidence}; the safety checks lowered it)</>
        )}
        {row.feedback === 1 && " · 👍"}
        {row.feedback === -1 && " · 👎"}
      </p>
      {shown && row.answer && (
        <p className="question-item__answer">
          <span className="question-item__label">Visitor saw:</span> {row.answer}
        </p>
      )}
      {!shown && (
        <p className="question-item__answer">
          <span className="question-item__label">Visitor saw:</span> the fallback message
          {row.fallback_reason && ` (${REASON[row.fallback_reason] ?? row.fallback_reason})`}.
        </p>
      )}
      {!shown && row.draft && (
        <p className="question-item__draft">
          <span className="question-item__label">Draft kept for you (not shown):</span> {row.draft}
        </p>
      )}
      {row.group_id && (
        <p className="small">
          <Link to={`/admin/groups/${row.group_id}`}>
            {shown ? "Open its question group" : "Review it: approve or edit an answer"} →
          </Link>
        </p>
      )}
    </li>
  );
}
