import { useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { fillTemplate } from "../liveData";
import { current, recheckReason, useAdminStore } from "../store";
import type { VerifiedAnswer } from "../types";
import { EditButton, Feedback, Panel, Status, Time, useEdit } from "../ui";

export function VerifiedList() {
  usePageTitle("Verified answers · Admin");
  const { state } = useAdminStore();
  return (
    <>
      <h1 className="admin__title">Verified answers</h1>
      <p className="muted">
        Approved answers the bot gives word for word. Live values are placeholders filled from
        live data when the answer is shown. Editing adds a version; nothing is overwritten.
      </p>
      <div className="table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              <th scope="col">Question</th>
              <th scope="col">Status</th>
              <th scope="col">Version</th>
              <th scope="col">Review by</th>
            </tr>
          </thead>
          <tbody>
            {state.verified.map((a) => {
              const v = current(a);
              const recheck = recheckReason(a, state);
              return (
                <tr key={a.id}>
                  <td>
                    <Link to={`/admin/verified/${a.id}`}>{v.question}</Link>
                  </td>
                  <td>
                    <Status value={v.status} />
                    {recheck && <span className="pill pill--warn">Re-check</span>}
                  </td>
                  <td>v{v.version}</td>
                  <td>{v.review_by ?? "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function VerifiedDetail({ id }: { id: string }) {
  const { state } = useAdminStore();
  const answer = state.verified.find((a) => a.id === id);
  usePageTitle(`${answer ? current(answer).question : "Not found"} · Admin`);
  if (!answer) {
    return (
      <>
        <h1 className="admin__title">Verified answer not found</h1>
        <Link to="/admin/verified">All verified answers</Link>
      </>
    );
  }
  const v = current(answer);
  const filled = fillTemplate(v.answer_template, state.datasets);
  const recheck = recheckReason(answer, state);

  return (
    <>
      <p className="breadcrumb">
        <Link to="/admin/verified">Verified answers</Link> /
      </p>
      <h1 className="admin__title">{v.question}</h1>
      <p>
        <Status value={v.status} /> <span className="muted">version {v.version}</span>
        {answer.group_id && (
          <>
            {" · "}
            <Link to={`/admin/groups/${answer.group_id}`}>Question group</Link>
          </>
        )}
      </p>
      {recheck && <p className="note note--warn">Needs a re-check: {recheck}</p>}

      <div className="detail-grid">
        <Panel title="Current answer">
          <span className="preview__label">Template</span>
          <pre className="template">{v.answer_template}</pre>
          <span className="preview__label">Visitors see</span>
          <blockquote className="draft">{filled.text}</blockquote>
        </Panel>
        {v.status === "active" && <EditForm key={v.version} answer={answer} recheck={recheck !== null} />}
      </div>

      <Panel title="History">
        <ol className="history" reversed>
          {[...answer.versions].reverse().map((version) => (
            <li key={version.version}>
              <p>
                <strong>v{version.version}</strong> <Status value={version.status} />{" "}
                <span className="muted">
                  <Time iso={version.created_at} />
                </span>
              </p>
              <pre className="template">{version.answer_template}</pre>
            </li>
          ))}
        </ol>
      </Panel>
    </>
  );
}

function EditForm({ answer, recheck }: { answer: VerifiedAnswer; recheck: boolean }) {
  const { state, edits } = useAdminStore();
  const v = current(answer);
  const [template, setTemplate] = useState(v.answer_template);
  const [reviewBy, setReviewBy] = useState(v.review_by ?? "");
  const { error, done, run } = useEdit();
  const preview = fillTemplate(template, state.datasets);

  return (
    <Panel title="Edit">
      <label className="field">
        <span className="field__label">Answer template</span>
        <textarea rows={6} value={template} onChange={(e) => setTemplate(e.target.value)} />
      </label>
      {template !== v.answer_template && (
        <div className="preview">
          <span className="preview__label">Visitors will see</span>
          <p>{preview.text}</p>
        </div>
      )}
      <label className="field field--inline">
        <span className="field__label">Review by</span>
        <input type="date" value={reviewBy} onChange={(e) => setReviewBy(e.target.value)} />
      </label>
      <div className="actions">
        <EditButton
          disabled={template === v.answer_template && reviewBy === (v.review_by ?? "")}
          onClick={() =>
            run(
              () => edits.editVerified(answer.id, template, reviewBy || null),
              `Saved as version ${v.version + 1}; version ${v.version} superseded.`,
            )
          }
        >
          Save new version
        </EditButton>
        {recheck && (
          <EditButton className="button button--ghost" onClick={() => run(() => edits.rechecked(answer.id), "Marked as re-checked.")}>
            Mark re-checked
          </EditButton>
        )}
        <EditButton className="button button--ghost" onClick={() => run(() => edits.retire(answer.id), "Retired.")}>
          Retire
        </EditButton>
      </div>
      <Feedback error={error} done={done} />
    </Panel>
  );
}
