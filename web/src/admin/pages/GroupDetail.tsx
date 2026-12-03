import { useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { fillTemplate } from "../liveData";
import { useAdminStore } from "../store";
import type { QuestionGroup } from "../types";
import { Confidence, EditButton, Feedback, Panel, Status, Time, useEdit } from "../ui";

export function GroupDetail({ id }: { id: string }) {
  const { state } = useAdminStore();
  const group = state.groups.find((g) => g.id === id);
  usePageTitle(`${group?.canonical_question ?? "Not found"} · Admin`);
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
        {group.topic && (
          <div>
            <dt>Topic</dt>
            <dd>{group.topic}</dd>
          </div>
        )}
      </dl>
      {group.admin_note && <p className="note">Note: {group.admin_note}</p>}

      <div className="detail-grid">
        <LatestAnswer group={group} />
        <Actions key={group.review_status + group.flags.join()} group={group} />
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

function Actions({ group }: { group: QuestionGroup }) {
  const { state, edits } = useAdminStore();
  const [template, setTemplate] = useState(draftTemplate(group.latest_answer));
  const [reviewBy, setReviewBy] = useState("");
  const [note, setNote] = useState(group.admin_note ?? "");
  const { error, done, run } = useEdit();
  const preview = fillTemplate(template, state.datasets);

  if (group.review_status === "approved" && group.verified_answer_id) {
    return (
      <Panel title="Approved">
        <p>
          This question is answered by a verified answer.{" "}
          <Link to={`/admin/verified/${group.verified_answer_id}`}>Open the verified answer</Link>
        </p>
        <Feedback error={error} done={done} />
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
      {template.trim() && (
        <div className="preview">
          <span className="preview__label">Visitors will see</span>
          <p>{preview.text}</p>
          {preview.missing.length > 0 && (
            <p className="form-error">Not in live data: {preview.missing.join(", ")}</p>
          )}
        </div>
      )}
      <label className="field field--inline">
        <span className="field__label">Review by (optional)</span>
        <input type="date" value={reviewBy} onChange={(e) => setReviewBy(e.target.value)} />
      </label>
      <div className="actions">
        <EditButton
          onClick={() =>
            run(() => edits.approve(group.id, template, reviewBy || null), "Approved: verified answer v1 created.")
          }
        >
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
          onClick={() => run(() => edits.outOfScope(group.id, note || null), "Marked out of scope.")}
        >
          Out of scope
        </EditButton>
        <EditButton
          className="button button--ghost"
          onClick={() => run(() => edits.docsMissing(group.id, note), "Marked: documents are missing this.")}
        >
          Docs missing info
        </EditButton>
        {group.flags.includes("thumbs_down") && (
          <EditButton
            className="button button--ghost"
            onClick={() => run(() => edits.clearFlag(group.id), "👎 flag cleared.")}
          >
            Answer is fine: clear 👎
          </EditButton>
        )}
      </div>
      <Feedback error={error} done={done} />
    </Panel>
  );
}
