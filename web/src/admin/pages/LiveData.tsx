import { useState, type FormEvent } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { isStale, rowProblems, STALE_DAYS } from "../liveData";
import { useAdminStore } from "../store";
import type { LiveDataset, LiveRow } from "../types";
import { daysAgo, EditButton, Feedback, Panel, Time, useEdit } from "../ui";

export function LiveDataList() {
  usePageTitle("Live data · Admin");
  const { state } = useAdminStore();
  return (
    <>
      <h1 className="admin__title">Live data</h1>
      <p className="muted">
        Prices, departures, offers and fees change often, so the bot reads them only from here,
        never from documents. Each data set is edited here or linked to a Google Sheet.
      </p>
      <ul className="dataset-grid">
        {state.datasets.map((d) => (
          <li key={d.name} className="dataset-card">
            <h2 className="dataset-card__title">
              <Link to={`/admin/live/${d.name}`}>{d.title}</Link>
            </h2>
            <p className="muted small">{d.description}</p>
            <p className="dataset-card__meta">
              {d.rows.length} rows · {d.source === "sheet" ? "Google Sheet" : "Edited here"} ·
              updated {daysAgo(d.updated_at, state.now)}
              {isStale(d, state.now) && <span className="pill pill--warn">Stale</span>}
            </p>
          </li>
        ))}
      </ul>
    </>
  );
}

export function LiveDatasetPage({ name }: { name: string }) {
  const { state, edits } = useAdminStore();
  const dataset = state.datasets.find((d) => d.name === name);
  usePageTitle(`${dataset?.title ?? "Not found"} · Live data · Admin`);
  const [editing, setEditing] = useState<string | null>(null); // a row key, or "" for a new row
  const { error, done, run } = useEdit();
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

  return (
    <>
      <p className="breadcrumb">
        <Link to="/admin/live">Live data</Link> /
      </p>
      <h1 className="admin__title">{dataset.title}</h1>
      <p className="muted">{dataset.description}</p>
      <p>
        Updated <Time iso={dataset.updated_at} /> ({daysAgo(dataset.updated_at, state.now)})
        {isStale(dataset, state.now) && (
          <span className="pill pill--warn">Stale: older than {STALE_DAYS} days</span>
        )}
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
          !linked && (
            <EditButton className="button button--ghost" onClick={() => setEditing("")} disabled={editing !== null}>
              Add row
            </EditButton>
          )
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
                  <RowForm key={key} dataset={dataset} row={row} onDone={() => setEditing(null)} />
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
                          onClick={() => run(() => edits.deleteRow(dataset.name, key), `Deleted ${key}.`)}
                        >
                          Delete
                        </EditButton>
                      </td>
                    )}
                  </tr>
                );
              })}
              {editing === "" && <RowForm dataset={dataset} row={null} onDone={() => setEditing(null)} />}
            </tbody>
          </table>
        </div>
        <Feedback error={error} done={done} />
      </Panel>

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
  const changed = Object.keys(after).filter((k) => before[k] !== after[k]);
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

function RowForm({ dataset, row, onDone }: { dataset: LiveDataset; row: LiveRow | null; onDone: () => void }) {
  const { edits } = useAdminStore();
  const columns = [dataset.key_field, ...dataset.fields.map((f) => f.name)];
  const [values, setValues] = useState<LiveRow>(() => Object.fromEntries(columns.map((c) => [c, row?.[c] ?? ""])));
  const [touched, setTouched] = useState(false);
  const { error, run } = useEdit();
  const problems = touched ? rowProblems(dataset.fields, dataset.key_field, values) : {};
  const formId = `row-${dataset.name}-${row?.[dataset.key_field] ?? "new"}`;

  const save = (event: FormEvent) => {
    event.preventDefault();
    setTouched(true);
    const trimmed = Object.fromEntries(Object.entries(values).map(([k, v]) => [k, v.trim()]));
    if (run(() => edits.upsertRow(dataset.name, trimmed, row?.[dataset.key_field] ?? null))) onDone();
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
        <form id={formId} onSubmit={save}>
          <button type="submit" className="link-button">
            Save
          </button>
          <button type="button" className="link-button" onClick={onDone}>
            Cancel
          </button>
        </form>
        {error && <span className="form-error small">{error}</span>}
      </td>
    </tr>
  );
}
