import { useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link, useRouter } from "../../router";
import { AdminApiError, TemplateIssuesError, type TemplateIssue } from "../api";
import { useLoad, useVerifiedSource, type VerifiedView } from "../source";
import { current, EditError } from "../store";
import type { VerifiedStatus } from "../types";
import { EditButton, PageIntro, Panel, Status, Time } from "../ui";

const FILTERS: { value: VerifiedStatus | "all"; label: string }[] = [
  { value: "active", label: "Active" },
  { value: "retired", label: "Retired" },
  { value: "all", label: "All versions" },
];

function Failed({ error, retry }: { error: string; retry: () => void }) {
  return (
    <p className="form-error" role="alert">
      {error}{" "}
      <button type="button" className="link-button" onClick={retry}>
        Try again
      </button>
    </p>
  );
}

export function VerifiedList() {
  usePageTitle("Approved answers · Admin");
  const source = useVerifiedSource();
  const [status, setStatus] = useState<VerifiedStatus | "all">("active");
  const rows = useLoad(() => source.list(status), [source, status]);

  return (
    <>
      <PageIntro id="approved" />
      <p className="muted small">
        Prices and dates in an answer are placeholders like <code>{"{trek_prices.price_usd:abc|usd}"}</code>,
        filled from live data each time the answer is shown, so they never go out of date.
      </p>
      <div className="tabs" role="group" aria-label="Show">
        {FILTERS.map((f) => (
          <button
            key={f.value}
            type="button"
            className="tabs__tab tabs__tab--button"
            aria-pressed={status === f.value}
            onClick={() => setStatus(f.value)}
          >
            {f.label}
          </button>
        ))}
      </div>
      {rows.error ? (
        <Failed error={rows.error} retry={rows.reload} />
      ) : !rows.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : rows.data.length === 0 ? (
        <p className="empty">No verified answers here yet. Approve one from the review queue.</p>
      ) : (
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
              {rows.data.map((r) => (
                <tr key={r.id}>
                  <td>
                    <Link to={`/admin/verified/${r.id}`}>{r.question}</Link>
                  </td>
                  <td>
                    <Status value={r.status} />
                    {r.recheck && <span className="pill pill--warn">Re-check</span>}
                  </td>
                  <td>v{r.version}</td>
                  <td>{r.review_by ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

export function VerifiedDetail({ id }: { id: string }) {
  const source = useVerifiedSource();
  const loaded = useLoad(() => source.detail(id), [source, id]);
  const view = loaded.data;
  usePageTitle(`${view ? current(view.answer).question : "Verified answer"} · Admin`);
  if (loaded.error) return <Failed error={loaded.error} retry={loaded.reload} />;
  if (loaded.loading && !view) {
    return (
      <p className="muted" role="status">
        Loading…
      </p>
    );
  }
  if (!view) {
    return (
      <>
        <h1 className="admin__title">Verified answer not found</h1>
        <Link to="/admin/verified">All verified answers</Link>
      </>
    );
  }
  const { answer, preview, recheck } = view;
  const v = current(answer);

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
          <blockquote className="draft">{preview.text}</blockquote>
          {preview.unresolved.length > 0 && (
            <p className="form-error">Can't be filled from live data: {preview.unresolved.join(", ")}</p>
          )}
        </Panel>
        {v.status === "active" && (
          <EditForm key={`${answer.id}-${v.version}`} view={view} onChange={loaded.reload} />
        )}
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

function EditForm({ view, onChange }: { view: VerifiedView; onChange: () => void }) {
  const source = useVerifiedSource();
  const { navigate } = useRouter();
  const { answer, recheck } = view;
  const v = current(answer);
  const [template, setTemplate] = useState(v.answer_template);
  const [reviewBy, setReviewBy] = useState(v.review_by ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [issues, setIssues] = useState<TemplateIssue[]>([]);

  const act = async (f: () => Promise<string | void>, message: string) => {
    setBusy(true);
    setError(null);
    setDone(null);
    setIssues([]);
    try {
      const next = await f();
      setDone(message);
      if (typeof next === "string" && next !== answer.id) navigate(`/admin/verified/${next}`);
      else onChange();
    } catch (e) {
      if (e instanceof TemplateIssuesError) setIssues(e.issues);
      else if (e instanceof EditError || e instanceof AdminApiError) setError(e.message);
      else throw e;
    } finally {
      setBusy(false);
    }
  };

  const applySuggestion = (issue: TemplateIssue) => {
    const at = template.indexOf(issue.text);
    if (at < 0 || issue.suggestion === null) return;
    setTemplate(template.slice(0, at) + issue.suggestion + template.slice(at + issue.text.length));
    setIssues(issues.filter((i) => i !== issue));
  };

  const unchanged = template === v.answer_template && reviewBy === (v.review_by ?? "");

  return (
    <Panel title="Edit">
      <label className="field">
        <span className="field__label">Answer template</span>
        <textarea rows={6} value={template} onChange={(e) => setTemplate(e.target.value)} />
      </label>
      <label className="field field--inline">
        <span className="field__label">Review by</span>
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
        <EditButton
          disabled={busy || unchanged}
          onClick={() =>
            act(
              () => source.edit(answer.id, template, reviewBy || null),
              `Saved as version ${v.version + 1}; version ${v.version} is kept as superseded.`,
            )
          }
        >
          Save new version
        </EditButton>
        {recheck && (
          <EditButton
            className="button button--ghost"
            disabled={busy}
            onClick={() => act(() => source.rechecked(answer.id), "Marked as re-checked.")}
          >
            Mark re-checked
          </EditButton>
        )}
        <EditButton
          className="button button--ghost"
          disabled={busy}
          onClick={() => act(() => source.retire(answer.id), "Retired. Its question is back in the review queue.")}
        >
          Retire
        </EditButton>
      </div>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      {done && (
        <p className="form-done" role="status">
          {done}
        </p>
      )}
    </Panel>
  );
}
