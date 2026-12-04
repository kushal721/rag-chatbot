import { useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { fillTemplate } from "../liveData";
import { AdminApiError, TemplateIssuesError, type TemplateIssue } from "../api";
import { useLoad, useReviewSource } from "../source";
import { EditError, useAdminStore } from "../store";
import type { QuestionGroup } from "../types";
import { Confidence, EditButton, Panel, Status, Time } from "../ui";

export function GroupDetail({ id }: { id: string }) {
  const source = useReviewSource();
  const loaded = useLoad(() => source.group(id), [source, id]);
  const group = loaded.data;
  usePageTitle(`${group?.canonical_question ?? "Question"} · Admin`);
  if (loaded.error) {
    return (
      <p className="form-error" role="alert">
        {loaded.error}{" "}
        <button type="button" className="link-button" onClick={loaded.reload}>
          Try again
        </button>
      </p>
    );
  }
  if (loaded.loading && !group) {
    return (
      <p className="muted" role="status">
        Loading…
      </p>
    );
  }
  if (!group) {
    return (
      <>
        <h1 className="admin__title">Question not found</h1>
        <Link to="/admin/review">Back to the review queue</Link>
      </>
    );
  }

  return (
    <>
      <p className="breadcrumb">
        <Link to="/admin/review">Review queue</Link> /
      </p>
      <h1 className="admin__title">{group.canonical_question}</h1>
      <dl className="meta">
        <div>
          <dt>Status</dt>
          <dd>
            <Status value={group.review_status} />
            {group.flags.map((f) => (
              <span key={f} className="pill pill--bad">
                {f === "thumbs_down" ? "👎 rated" : f.replace("_", " ")}
              </span>
            ))}
          </dd>
        </div>
        <div>
          <dt>Asked</dt>
          <dd>{group.ask_count} times</dd>
        </div>
        <div>
          <dt>First asked</dt>
          <dd>
            <Time iso={group.first_asked} />
          </dd>
        </div>
        <div>
          <dt>Last asked</dt>
          <dd>
            <Time iso={group.last_asked} />
          </dd>
        </div>
        <div>
          <dt>Topic</dt>
          <dd>
            <TopicEditor key={group.topic ?? ""} group={group} onChange={loaded.reload} />
          </dd>
        </div>
      </dl>
      {group.admin_note && <p className="note">Note: {group.admin_note}</p>}

      <div className="detail-grid">
        <LatestAnswer group={group} />
        <Actions key={group.review_status + group.flags.join()} group={group} onChange={loaded.reload} />
      </div>

      <Panel title="Recent questions in this group">
        <p className="muted small">Emails and phone numbers are masked before anything is stored.</p>
        {group.recent_questions.length === 0 ? (
          <p className="empty">None in the last 30 days.</p>
        ) : (
          <table className="admin-table">
            <thead>
              <tr>
                <th scope="col">Asked</th>
                <th scope="col">Question (as typed)</th>
                <th scope="col">Outcome</th>
                <th scope="col">Confidence</th>
              </tr>
            </thead>
            <tbody>
              {group.recent_questions.map((q) => (
                <tr key={q.asked_at}>
                  <td>
                    <Time iso={q.asked_at} />
                  </td>
                  <td>{q.question}</td>
                  <td>{q.outcome}</td>
                  <td>
                    <Confidence value={q.confidence} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Panel>
    </>
  );
}

function LatestAnswer({ group }: { group: QuestionGroup }) {
  return (
    <Panel title="Latest answer">
      {group.latest_answer ? (
        <blockquote className="draft">{group.latest_answer}</blockquote>
      ) : (
        <p className="empty">No draft: nothing relevant was found in the documents, so the model wasn't asked.</p>
      )}
      <dl className="meta meta--stack">
        <div>
          <dt>Outcome</dt>
          <dd>{group.latest_outcome}</dd>
        </div>
        <div>
          <dt>Confidence</dt>
          <dd>
            <Confidence value={group.latest_confidence} />
          </dd>
        </div>
        {group.reason && (
          <div>
            <dt>Model's reason</dt>
            <dd>{group.reason}</dd>
          </div>
        )}
      </dl>
      {group.checks.length > 0 && (
        <>
          <h3 className="panel__subtitle">Safety checks</h3>
          <ul className="checks">
            {group.checks.map((c) => (
              <li key={c.name} className={c.passed ? "check check--ok" : "check check--bad"}>
                <span aria-hidden="true">{c.passed ? "✓" : "✗"}</span> {c.name}
                {!c.passed && c.cap !== null && <> · confidence capped at {c.cap}</>}
                {c.detail && <span className="check__detail">{c.detail}</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      {group.sources.length > 0 && (
        <>
          <h3 className="panel__subtitle">Sources</h3>
          <ul className="source-list">
            {group.sources.map((s, i) => (
              <li key={i}>
                <strong>[D{i + 1}]</strong> {s.label}
                {s.page !== undefined && <span className="muted"> · page {s.page}</span>}
                {s.snippet && <q className="snippet">{s.snippet}</q>}
              </li>
            ))}
          </ul>
        </>
      )}
    </Panel>
  );
}

const draftTemplate = (answer: string | null) => (answer ?? "").replace(/\s*\[[DVL]\d+\]/g, "");

function Actions({ group, onChange }: { group: QuestionGroup; onChange: () => void }) {
  const { state } = useAdminStore();
  const source = useReviewSource();
  const draft = draftTemplate(group.latest_answer);
  const [template, setTemplate] = useState(draft);
  const [reviewBy, setReviewBy] = useState("");
  const [note, setNote] = useState(group.admin_note ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [issues, setIssues] = useState<TemplateIssue[]>([]);
  const preview = fillTemplate(template, state.datasets);

  const act = async (f: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    setIssues([]);
    try {
      await f();
      onChange();
    } catch (e) {
      if (e instanceof TemplateIssuesError) setIssues(e.issues);
      else if (e instanceof EditError || e instanceof AdminApiError) setError(e.message);
      else throw e;
    } finally {
      setBusy(false);
    }
  };

  // Unchanged draft: the API converts its live values to placeholders itself.
  const approve = () =>
    act(() => source.approve(group.id, template.trim() === draft.trim() && draft ? null : template, reviewBy || null));

  const applySuggestion = (issue: TemplateIssue) => {
    const at = template.indexOf(issue.text);
    if (at < 0 || issue.suggestion === null) return;
    setTemplate(template.slice(0, at) + issue.suggestion + template.slice(at + issue.text.length));
    setIssues(issues.filter((i) => i !== issue));
  };

  if (group.review_status === "approved" && group.verified_answer_id) {
    return (
      <Panel title="Approved">
        <p>This question now gets a verified answer, word for word.</p>
        <Link to={`/admin/verified/${group.verified_answer_id}`}>Open the verified answer</Link>
      </Panel>
    );
  }

  return (
    <Panel title="Review">
      <label className="field">
        <span className="field__label">Answer to approve</span>
        <textarea
          rows={6}
          value={template}
          onChange={(e) => setTemplate(e.target.value)}
          placeholder="Write the answer. Live values as placeholders, e.g. {trek_prices.price_usd:abc|usd}"
        />
      </label>
      {!source.live && template.trim() && (
        <div className="preview">
          <span className="preview__label">Visitors will see</span>
          <p>{preview.text}</p>
          {preview.missing.length > 0 && (
            <p className="form-error">Not in live data: {preview.missing.join(", ")}</p>
          )}
        </div>
      )}
      {source.live && template.trim() === draft.trim() && draft && (
        <p className="muted small">Prices, dates and other live values in the draft become placeholders when you approve.</p>
      )}
      <label className="field field--inline">
        <span className="field__label">Review by (optional)</span>
        <input type="date" value={reviewBy} onChange={(e) => setReviewBy(e.target.value)} />
      </label>
      {issues.length > 0 && (
        <div className="issues" role="alert">
          <p className="form-error">Live values must be placeholders, so they stay current:</p>
          <ul>
            {issues.map((issue, i) => (
              <li key={i}>
                <q>{issue.text}</q> {issue.message}.{" "}
                {issue.suggestion ? (
                  <button type="button" className="link-button" onClick={() => applySuggestion(issue)}>
                    Use {issue.suggestion}
                  </button>
                ) : (
                  <span className="muted">Remove it, or write a placeholder.</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="actions">
        <EditButton disabled={busy} onClick={approve}>
          Approve answer
        </EditButton>
      </div>
      <label className="field">
        <span className="field__label">Note (needed for "Docs missing info")</span>
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. No drone policy in the documents" />
      </label>
      <div className="actions">
        <EditButton
          className="button button--ghost"
          disabled={busy}
          onClick={() => act(() => source.outOfScope(group.id, note.trim() || null))}
        >
          Out of scope
        </EditButton>
        <EditButton
          className="button button--ghost"
          disabled={busy}
          onClick={() =>
            note.trim()
              ? act(() => source.docsMissing(group.id, note.trim()))
              : setError("Say what the documents are missing.")
          }
        >
          Docs missing info
        </EditButton>
      </div>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
    </Panel>
  );
}

/** The group's topic, for Insights: shown, and editable when signed in. */
function TopicEditor({ group, onChange }: { group: QuestionGroup; onChange: () => void }) {
  const source = useReviewSource();
  const [editing, setEditing] = useState(false);
  const [topic, setTopic] = useState(group.topic ?? "");
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    try {
      await source.setTopic(group.id, topic);
      setEditing(false);
      setError(null);
      onChange();
    } catch (e) {
      if (e instanceof EditError || e instanceof AdminApiError) setError(e.message);
      else throw e;
    }
  };
  if (!editing) {
    return (
      <>
        {group.topic ?? <span className="muted">none</span>}{" "}
        <EditButton className="link-button" onClick={() => setEditing(true)}>
          {group.topic ? "Change" : "Add a topic"}
        </EditButton>
      </>
    );
  }
  return (
    <form
      className="inline-form"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <label className="visually-hidden" htmlFor={`topic-${group.id}`}>
        Topic
      </label>
      <input
        id={`topic-${group.id}`}
        value={topic}
        maxLength={40}
        placeholder="e.g. prices"
        onChange={(e) => setTopic(e.target.value)}
      />
      <button type="submit" className="button button--primary button--small">
        Save topic
      </button>
      <button type="button" className="button button--ghost button--small" onClick={() => setEditing(false)}>
        Cancel
      </button>
      {error && (
        <span className="form-error" role="alert">
          {error}
        </span>
      )}
    </form>
  );
}
