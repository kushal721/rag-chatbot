import { useRef, useState, type FormEvent } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { AdminApiError } from "../api";
import { rowProblems, STALE_DAYS } from "../liveData";
import {
  RowFieldError,
  useLiveSource,
  useLoad,
  type DatasetView,
  type ImportResult,
  type SheetPreview,
  type SyncResult,
} from "../source";
import { EditError, useAdminStore } from "../store";
import type { LiveDataset, LiveRow } from "../types";
import { daysAgo, EditButton, Panel, Time } from "../ui";

function message(e: unknown): string {
  if (e instanceof EditError || e instanceof AdminApiError || e instanceof RowFieldError) return e.message;
  throw e;
}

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

export function LiveDataList() {
  usePageTitle("Live data · Admin");
  const { state } = useAdminStore();
  const source = useLiveSource();
  const sets = useLoad(() => source.list(), [source]);
  return (
    <>
      <h1 className="admin__title">Live data</h1>
      <p className="muted">
        Prices, departures, offers and fees change often, so the bot reads them only from here,
        never from documents. Each data set is edited here or linked to a Google Sheet.
      </p>
      {sets.error ? (
        <Failed error={sets.error} retry={sets.reload} />
      ) : !sets.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : sets.data.length === 0 ? (
        <p className="empty">No live data sets yet.</p>
      ) : (
        <ul className="dataset-grid">
          {sets.data.map((d) => (
            <li key={d.name} className="dataset-card">
              <h2 className="dataset-card__title">
                <Link to={`/admin/live/${d.name}`}>{d.title}</Link>
              </h2>
              <p className="muted small">{d.description}</p>
              <p className="dataset-card__meta">
                {d.rows} rows · {d.source === "sheet" ? "Google Sheet" : "Edited here"} · updated{" "}
                {daysAgo(d.updated_at, source.live ? new Date().toISOString() : state.now)}
                {d.stale && <span className="pill pill--warn">Stale</span>}
              </p>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function download(filename: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export function LiveDatasetPage({ name }: { name: string }) {
  const { state } = useAdminStore();
  const source = useLiveSource();
  const loaded = useLoad(() => source.dataset(name), [source, name]);
  const dataset = loaded.data?.dataset;
  usePageTitle(`${dataset?.title ?? "Live data"} · Live data · Admin`);
  const [editing, setEditing] = useState<string | null>(null); // a row key, or "" for a new row
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const now = source.live ? new Date().toISOString() : state.now;

  if (loaded.error) return <Failed error={loaded.error} retry={loaded.reload} />;
  if (loaded.loading && !loaded.data) {
    return (
      <p className="muted" role="status">
        Loading…
      </p>
    );
  }
  if (!dataset) {
    return (
      <>
        <h1 className="admin__title">Data set not found</h1>
        <Link to="/admin/live">All data sets</Link>
      </>
    );
  }
  const linked = dataset.source === "sheet";
  const columns = [dataset.key_field, ...dataset.fields.map((f) => f.name)];

  const act = async (f: () => Promise<void>, ok: string) => {
    setError(null);
    setDone(null);
    try {
      await f();
      setDone(ok);
      loaded.reload();
    } catch (e) {
      setError(message(e));
    }
  };

  const exportCsv = () =>
    act(async () => download(`${dataset.name}.csv`, await source.exportCsv(dataset.name)), "Exported.");

  return (
    <>
      <p className="breadcrumb">
        <Link to="/admin/live">Live data</Link> /
      </p>
      <h1 className="admin__title">{dataset.title}</h1>
      <p className="muted">{dataset.description}</p>
      <p>
        Updated <Time iso={dataset.updated_at} /> ({daysAgo(dataset.updated_at, now)})
        {loaded.data?.stale && <span className="pill pill--warn">Stale: older than {STALE_DAYS} days</span>}
      </p>
      {linked && (
        <p className="note">
          Linked to a Google Sheet, synced every 15 minutes. Rows are read-only here: edit the
          sheet.
        </p>
      )}

      <Panel
        title="Rows"
        actions={
          <div className="actions">
            <button type="button" className="button button--ghost" onClick={() => void exportCsv()}>
              Export CSV
            </button>
            {!linked && (
              <EditButton className="button button--ghost" onClick={() => setEditing("")} disabled={editing !== null}>
                Add row
              </EditButton>
            )}
          </div>
        }
      >
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                {columns.map((c) => {
                  const unit = dataset.fields.find((f) => f.name === c)?.unit;
                  return (
                    <th key={c} scope="col">
                      {c}
                      {unit && <span className="muted"> ({unit})</span>}
                    </th>
                  );
                })}
                {!linked && (
                  <th scope="col">
                    <span className="visually-hidden">Actions</span>
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {dataset.rows.map((row) => {
                const key = row[dataset.key_field] ?? "";
                return editing === key ? (
                  <RowForm
                    key={key}
                    dataset={dataset}
                    row={row}
                    onCancel={() => setEditing(null)}
                    onSaved={() => {
                      setEditing(null);
                      setError(null);
                      setDone(`Saved ${key}.`);
                      loaded.reload();
                    }}
                  />
                ) : (
                  <tr key={key}>
                    {columns.map((c) => (
                      <td key={c}>{row[c]}</td>
                    ))}
                    {!linked && (
                      <td className="row-actions">
                        <EditButton className="link-button" onClick={() => setEditing(key)} aria-label={`Edit ${key}`}>
                          Edit
                        </EditButton>
                        <EditButton
                          className="link-button link-button--danger"
                          aria-label={`Delete ${key}`}
                          onClick={() => void act(() => source.deleteRow(dataset.name, key), `Deleted ${key}.`)}
                        >
                          Delete
                        </EditButton>
                      </td>
                    )}
                  </tr>
                );
              })}
              {editing === "" && (
                <RowForm
                  dataset={dataset}
                  row={null}
                  onCancel={() => setEditing(null)}
                  onSaved={(key) => {
                    setEditing(null);
                    setError(null);
                    setDone(`Added ${key}.`);
                    loaded.reload();
                  }}
                />
              )}
            </tbody>
          </table>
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

      {!linked && <ImportPanel dataset={dataset} onApplied={loaded.reload} />}
      <SheetPanel view={loaded.data!} onChange={loaded.reload} />

      <Panel title="Change history">
        {dataset.history.length === 0 ? (
          <p className="empty">No changes since the data was loaded.</p>
        ) : (
          <ul className="history">
            {dataset.history.map((h, i) => (
              <li key={i}>
                <Time iso={h.at} /> · {h.action === "delete" ? "deleted" : h.before ? "changed" : "added"}{" "}
                <strong>{h.key}</strong>
                {h.before && h.after && <ChangedFields before={h.before} after={h.after} />}
              </li>
            ))}
          </ul>
        )}
      </Panel>
    </>
  );
}

function ChangedFields({ before, after }: { before: LiveRow; after: LiveRow }) {
  const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])];
  const changed = keys.filter((k) => before[k] !== after[k]);
  return (
    <ul className="plain-list small">
      {changed.map((k) => (
        <li key={k}>
          {k}: <del>{before[k] || "(empty)"}</del> → <ins>{after[k] || "(empty)"}</ins>
        </li>
      ))}
    </ul>
  );
}

function RowForm({
  dataset,
  row,
  onCancel,
  onSaved,
}: {
  dataset: LiveDataset;
  row: LiveRow | null;
  onCancel: () => void;
  onSaved: (key: string) => void;
}) {
  const source = useLiveSource();
  const columns = [dataset.key_field, ...dataset.fields.map((f) => f.name)];
  const [values, setValues] = useState<LiveRow>(() => Object.fromEntries(columns.map((c) => [c, row?.[c] ?? ""])));
  const [touched, setTouched] = useState(false);
  const [error, setError] = useState<{ column: string | null; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  // The demo checks types in the browser; the API parses them itself ("USD 1,350" is fine there).
  const problems: Record<string, string> = touched && !source.live ? rowProblems(dataset.fields, dataset.key_field, values) : {};
  if (error?.column) problems[error.column] = error.message;
  const formId = `row-${dataset.name}-${row?.[dataset.key_field] ?? "new"}`;

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setTouched(true);
    setError(null);
    const trimmed = Object.fromEntries(Object.entries(values).map(([k, v]) => [k, v.trim()]));
    setBusy(true);
    try {
      await source.putRow(dataset, trimmed, row?.[dataset.key_field] ?? null);
      onSaved(trimmed[dataset.key_field] ?? "");
    } catch (e) {
      setError({ column: e instanceof RowFieldError ? e.column : null, message: message(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <tr className="row-form">
      {columns.map((c) => (
        <td key={c}>
          <input
            form={formId}
            aria-label={c}
            value={values[c]}
            onChange={(e) => setValues({ ...values, [c]: e.target.value })}
            aria-invalid={problems[c] ? true : undefined}
            title={problems[c]}
            readOnly={row !== null && c === dataset.key_field}
          />
          {problems[c] && <span className="form-error small">{problems[c]}</span>}
        </td>
      ))}
      <td className="row-actions">
        <form id={formId} onSubmit={(e) => void save(e)}>
          <button type="submit" className="link-button" disabled={busy}>
            Save
          </button>
          <button type="button" className="link-button" onClick={onCancel}>
            Cancel
          </button>
        </form>
        {error && !error.column && <span className="form-error small">{error.message}</span>}
      </td>
    </tr>
  );
}

function ImportPanel({ dataset, onApplied }: { dataset: LiveDataset; onApplied: () => void }) {
  const { canEdit } = useAdminStore();
  const source = useLiveSource();
  const fileRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (dryRun: boolean) => {
    if (!file) return;
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const result = await source.importCsv(dataset.name, file, dryRun);
      if (dryRun || !result.applied) {
        setPreview(result);
      } else {
        const { added, changed, unchanged } = result.counts;
        setDone(`Imported: ${added} added, ${changed} changed, ${unchanged} unchanged.`);
        setPreview(null);
        setFile(null);
        if (fileRef.current) fileRef.current.value = "";
        onApplied();
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const changes = preview ? preview.counts.added + preview.counts.changed : 0;
  const columns = [dataset.key_field, ...dataset.fields.map((f) => f.name)].join(", ");

  return (
    <Panel title="Import CSV">
      <p className="muted small">
        Columns: {columns}. Rows are added or updated by {dataset.key_field}; rows not in the file
        are kept. Nothing is written until every row is valid.
      </p>
      {canEdit ? (
        <>
          <label className="field">
            <span className="field__label">CSV file</span>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                setPreview(null);
              }}
            />
          </label>
          <div className="actions">
            <button type="button" className="button button--ghost" disabled={!file || busy} onClick={() => void run(true)}>
              Check file
            </button>
            {preview && preview.problems.length === 0 && changes > 0 && (
              <button type="button" className="button button--primary" disabled={busy} onClick={() => void run(false)}>
                Apply {changes} change{changes === 1 ? "" : "s"}
              </button>
            )}
          </div>
        </>
      ) : (
        <p className="muted small">Signed in, admins check a CSV file and then apply it.</p>
      )}
      {preview && (
        <div role="status">
          <p>
            {preview.counts.added} to add, {preview.counts.changed} to change, {preview.counts.unchanged} unchanged.
            {preview.problems.length === 0 && changes === 0 && " Nothing to import."}
          </p>
          {preview.problems.length > 0 && (
            <div className="issues">
              <p className="form-error">Fix these rows and check the file again:</p>
              <ul>
                {preview.problems.map((p, i) => (
                  <li key={i}>
                    Line {p.line}
                    {p.column && `, ${p.column}`}: {p.message}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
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

function syncSummary(r: SyncResult): string {
  if (r.status === "failed") return `Sync failed: ${r.problems[0]?.message ?? "unknown error"} Nothing was changed.`;
  const skipped = r.problems.length ? `, ${r.problems.length} row${r.problems.length === 1 ? "" : "s"} skipped` : "";
  return `Synced: ${r.added} added, ${r.changed} changed, ${r.removed} removed${skipped}.`;
}

function Problems({ items }: { items: { row: number | null; column: string | null; message: string }[] }) {
  if (items.length === 0) return null;
  return (
    <ul className="plain-list small">
      {items.map((p, i) => (
        <li key={i}>
          {p.row !== null && `Row ${p.row}`}
          {p.column && `, ${p.column}`}
          {p.row !== null && ": "}
          {p.message}
        </li>
      ))}
    </ul>
  );
}

function SheetPanel({ view, onChange }: { view: DatasetView; onChange: () => void }) {
  const { canEdit } = useAdminStore();
  const source = useLiveSource();
  const { dataset, sheet } = view;
  const log = useLoad(() => source.syncLog(dataset.name), [source, dataset.name, view]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  const act = async (f: () => Promise<string>) => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      setDone(await f());
      onChange();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const feedback = (
    <>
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
    </>
  );

  if (!sheet) {
    return (
      <Panel title="Google Sheet">
        <p className="muted small">
          Keep this data in a Google Sheet instead: it syncs one way into the bot every 15 minutes,
          and the rows become read-only here.
        </p>
        {canEdit && source.live ? (
          <LinkForm view={view} onLinked={(m) => void act(async () => m)} />
        ) : (
          <p className="muted small">Signed in, admins link a sheet after a test sync.</p>
        )}
        {feedback}
      </Panel>
    );
  }

  const statusPill = view.lastSync.status && (
    <span className={`pill ${view.lastSync.status === "ok" ? "pill--ok" : "pill--warn"}`}>{view.lastSync.status}</span>
  );
  return (
    <Panel
      title="Google Sheet"
      actions={
        <div className="actions">
          <EditButton
            className="button button--ghost"
            disabled={busy}
            onClick={() => void act(async () => syncSummary(await source.syncNow(dataset.name)))}
          >
            Sync now
          </EditButton>
          <EditButton
            className="button button--ghost"
            disabled={busy}
            onClick={() => {
              if (!window.confirm(`Unlink the sheet? The rows stay and become editable here.`)) return;
              void act(async () => {
                await source.unlinkSheet(dataset.name);
                return "Unlinked. The rows are editable here now.";
              });
            }}
          >
            Unlink
          </EditButton>
        </div>
      }
    >
      <p>
        <a href={sheet.sheet_url} target="_blank" rel="noreferrer">
          Open the sheet
        </a>{" "}
        · range <code>{sheet.sheet_range}</code> · synced every 15 minutes, one way. Last sync{" "}
        {view.lastSync.at ? <Time iso={view.lastSync.at} /> : "never"} {statusPill}
      </p>
      <p className="muted small">
        Columns:{" "}
        {Object.entries(sheet.column_map)
          .map(([from, to]) => (from === to ? to : `${from} → ${to}`))
          .join(", ")}
      </p>
      {feedback}
      <h3 className="panel__subtitle">Sync log</h3>
      {log.error ? (
        <p className="form-error">{log.error}</p>
      ) : !log.data ? (
        <p className="muted">Loading…</p>
      ) : log.data.length === 0 ? (
        <p className="empty">No sync runs yet.</p>
      ) : (
        <ul className="history">
          {log.data.map((r) => (
            <li key={r.id}>
              <Time iso={r.started_at} /> · <strong>{r.status ?? "running"}</strong>
              {r.status && r.status !== "failed" && ` · ${r.added} added, ${r.changed} changed, ${r.removed} removed`}
              <Problems items={r.errors} />
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function LinkForm({ view, onLinked }: { view: DatasetView; onLinked: (message: string) => void }) {
  const source = useLiveSource();
  const { dataset } = view;
  const columns = [dataset.key_field, ...dataset.fields.map((f) => f.name)];
  const [url, setUrl] = useState("");
  const [range, setRange] = useState("");
  const [preview, setPreview] = useState<SheetPreview | null>(null);
  const [columnMap, setColumnMap] = useState<Record<string, string> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (f: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await f();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const test = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const result = await source.testSheet(dataset.name, url, range, columnMap);
      setPreview(result);
      setColumnMap(result.column_map);
    });
  };

  // The map is sheet column -> data set column; the form picks a sheet column per data set column.
  const sheetColumnFor = (target: string) =>
    Object.entries(columnMap ?? {}).find(([, t]) => t === target)?.[0] ?? "";
  const choose = (target: string, sheetColumn: string) => {
    const next = Object.fromEntries(Object.entries(columnMap ?? {}).filter(([, t]) => t !== target));
    if (sheetColumn) next[sheetColumn] = target;
    setColumnMap(next);
    setPreview((p) => p && { ...p, column_map: {} }); // test again before linking
  };
  const tested = preview !== null && JSON.stringify(preview.column_map) === JSON.stringify(columnMap);

  return (
    <form onSubmit={test}>
      {view.serviceAccount && (
        <p className="small">
          First share the sheet with <code>{view.serviceAccount}</code> (Viewer is enough).
        </p>
      )}
      <label className="field">
        <span className="field__label">Sheet link</span>
        <input
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://docs.google.com/spreadsheets/d/…"
          required
        />
      </label>
      <label className="field field--inline">
        <span className="field__label">Range</span>
        <input value={range} onChange={(e) => setRange(e.target.value)} placeholder="Prices!A1:F100" required />
      </label>
      {preview && (
        <fieldset className="field">
          <legend className="field__label">Columns (first row of the range)</legend>
          {columns.map((c) => (
            <label key={c} className="field field--inline">
              <span>{c}</span>
              <select aria-label={`Sheet column for ${c}`} value={sheetColumnFor(c)} onChange={(e) => choose(c, e.target.value)}>
                <option value="">(none)</option>
                {preview.header.map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </select>
            </label>
          ))}
        </fieldset>
      )}
      {preview && tested && preview.error && (
        <p className="form-error" role="alert">
          {preview.error}
        </p>
      )}
      {preview && tested && !preview.error && (
        <div role="status">
          <p>
            Test sync: {preview.counts.added} to add, {preview.counts.changed} to change, {preview.counts.unchanged}{" "}
            unchanged, {preview.counts.removed} to remove
            {preview.problems.length > 0 && `; ${preview.problems.length} row${preview.problems.length === 1 ? "" : "s"} would be skipped`}.
          </p>
          <Problems items={preview.problems} />
        </div>
      )}
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <div className="actions">
        <button type="submit" className="button button--ghost" disabled={busy || !url.trim() || !range.trim()}>
          Test sync
        </button>
        {tested && !preview?.error && (
          <button
            type="button"
            className="button button--primary"
            disabled={busy}
            onClick={() =>
              void run(async () => onLinked(syncSummary(await source.linkSheet(dataset.name, url, range, columnMap ?? {}))))
            }
          >
            Link and sync
          </button>
        )}
      </div>
    </form>
  );
}
