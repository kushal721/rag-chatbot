import { useRef, useState, type FormEvent } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { AdminApiError } from "../api";
import { useDocumentsSource, useLoad, type DocumentRow, type Uploaded } from "../source";
import { EditError, useAdminStore } from "../store";
import { EditButton, Panel, Status } from "../ui";

const ACCEPT = ".pdf,.md,.markdown,.txt,application/pdf,text/markdown,text/plain";

function uploadMessage(u: Uploaded): string {
  if (u.outcome === "unchanged") return `"${u.title}" is unchanged (v${u.version}); nothing was re-indexed.`;
  const flagged = u.rechecked
    ? ` ${u.rechecked} verified answer${u.rechecked === 1 ? "" : "s"} based on it now need a re-check.`
    : "";
  const what = u.outcome === "created" ? "Added" : "Updated";
  return `${what} "${u.title}" as v${u.version} (${u.chunks} chunks).${flagged}`;
}

function errorMessage(e: unknown): string {
  if (e instanceof EditError || e instanceof AdminApiError) return e.message;
  throw e;
}

function StatusCell({ row }: { row: DocumentRow }) {
  if (row.status !== "active") return <Status value={row.status} />;
  return <span className={`pill ${row.expired ? "pill--muted" : "pill--ok"}`}>{row.expired ? "Expired" : "In use"}</span>;
}

function UploadForm({ onDone }: { onDone: (message: string) => void }) {
  const source = useDocumentsSource();
  const fileRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [fields, setFields] = useState({ slug: "", title: "", effective_date: "", valid_until: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) =>
    setFields({ ...fields, [name]: e.target.value });

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      const uploaded = await source.upload({ file, ...fields });
      setFile(null);
      setFields({ slug: "", title: "", effective_date: "", valid_until: "" });
      if (fileRef.current) fileRef.current.value = "";
      onDone(uploadMessage(uploaded));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="Upload a document or a new version">
      <form onSubmit={submit}>
        <p className="muted small">
          PDF, Markdown or plain text. The same slug replaces the current version and flags the
          verified answers based on it for a re-check. Markdown front matter can give the
          details; anything filled in here wins.
        </p>
        <label className="field">
          <span className="field__label">File</span>
          <input
            ref={fileRef}
            type="file"
            accept={ACCEPT}
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </label>
        <label className="field field--inline">
          <span className="field__label">Slug</span>
          <input value={fields.slug} onChange={set("slug")} placeholder="e.g. drone-policy" />
        </label>
        <label className="field field--inline">
          <span className="field__label">Title</span>
          <input value={fields.title} onChange={set("title")} />
        </label>
        <label className="field field--inline">
          <span className="field__label">Effective from</span>
          <input type="date" value={fields.effective_date} onChange={set("effective_date")} />
        </label>
        <label className="field field--inline">
          <span className="field__label">Valid until</span>
          <input type="date" value={fields.valid_until} onChange={set("valid_until")} />
        </label>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
        <div className="actions">
          <button type="submit" className="button button--primary" disabled={busy || !file}>
            {busy ? "Uploading…" : "Upload"}
          </button>
        </div>
      </form>
    </Panel>
  );
}

export function Documents() {
  usePageTitle("Documents · Admin");
  const { canEdit } = useAdminStore();
  const source = useDocumentsSource();
  const rows = useLoad(() => source.list(), [source]);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const retire = async (row: DocumentRow) => {
    if (!window.confirm(`Retire "${row.title}"? The bot stops answering from it.`)) return;
    setBusy(row.id);
    setError(null);
    setDone(null);
    try {
      const flagged = await source.retire(row.id);
      setDone(
        `Retired "${row.title}".` +
          (flagged ? ` ${flagged} verified answer${flagged === 1 ? "" : "s"} now need a re-check.` : ""),
      );
      rows.reload();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };

  const onUploaded = (message: string) => {
    setError(null);
    setDone(message);
    rows.reload();
  };

  return (
    <>
      <h1 className="admin__title">Documents</h1>
      <p className="muted">
        The bot answers only from these documents (and live data). An expired document is
        excluded from search, so an old policy can't answer for a new one.
      </p>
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
      {rows.error ? (
        <p className="form-error" role="alert">
          {rows.error}{" "}
          <button type="button" className="link-button" onClick={rows.reload}>
            Try again
          </button>
        </p>
      ) : !rows.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : (
        <Panel title={`${rows.data.length} documents`}>
          {rows.data.length === 0 ? (
            <p className="empty">No documents yet. Upload the first one below.</p>
          ) : (
            <div className="table-wrap">
              <table className="admin-table">
                <thead>
                  <tr>
                    <th scope="col">Title</th>
                    <th scope="col">Version</th>
                    <th scope="col">Effective</th>
                    <th scope="col">Valid until</th>
                    <th scope="col">Status</th>
                    <th scope="col" className="num">
                      {source.live ? "Chunks" : "Sections"}
                    </th>
                    <th scope="col">
                      <span className="visually-hidden">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.data.map((d) => (
                    <tr key={d.id}>
                      <td>
                        {d.title}
                        <span className="muted small"> · {d.slug}</span>
                      </td>
                      <td>v{d.version}</td>
                      <td>{d.effective_date}</td>
                      <td>{d.valid_until ?? "—"}</td>
                      <td>
                        <StatusCell row={d} />
                      </td>
                      <td className="num">{d.parts}</td>
                      <td>
                        {d.status === "active" && (
                          <EditButton
                            className="button button--ghost button--small"
                            disabled={busy !== null}
                            onClick={() => void retire(d)}
                            aria-label={`Retire ${d.title}`}
                          >
                            Retire
                          </EditButton>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {!canEdit && (
            <p className="muted small">
              Signed in, admins upload new documents or versions (PDF, Markdown, text) and retire
              old ones.
            </p>
          )}
        </Panel>
      )}
      {canEdit && source.live && <UploadForm onDone={onUploaded} />}
    </>
  );
}
